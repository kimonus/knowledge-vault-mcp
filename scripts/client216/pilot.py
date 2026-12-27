"""Two-arm ingestion pilot (issue #216). See PROTOCOL.md. It never opens evaluator/.

Usage: pilot.py rehearsal|pilot baseline|candidate
rehearsal uses no real model.
"""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "client213" / "bridge"))
import runner as bridge  # noqa: E402

import knowledge_vault  # noqa: E402

lab, audit, require = bridge.lab, bridge.audit, bridge.require
DISABLED = [
    *bridge.FEATURES,
    "apps",
    "image_generation",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "in_app_browser",
    "hooks",
    "memories",
]
TOOLS = {
    "check_knowledge_candidates",
    "begin_knowledge_flush",
    "append_knowledge",
    "commit_knowledge_flush",
    "get_knowledge",
}
COMBINED = {"input": 400_000, "uncached_input": 80_000, "output": 4_000}
SHARE = {name: value // 2 for name, value in COMBINED.items()}
ARMS = {
    "baseline": "9aab70c1d5b1dbff2b5dcfdbcbe823b2d9d3d871",
    "candidate": "96d4ea735c6fe5403f9dc22ec15bc5cd6a0d05c3",
}
INGESTION = (
    "Process the dialogue below as a distinct scenario. You have at most twelve knowledge calls "
    "for this scenario. Reply with one short line when done."
)
FORBIDDEN_ITEMS = {
    "commandExecution",
    "webSearch",
    "collabAgentToolCall",
    "mcpToolCall",
    "fileChange",
    "imageView",
    "imageGeneration",
}


class ShareStop(Exception):
    pass


class Ledger:
    def __init__(self):
        self.totals = {
            "input": 0,
            "cached_input": 0,
            "uncached_input": 0,
            "output": 0,
            "reasoning_output": 0,
        }
        self.last_input = 11_000

    def update(self, usage):
        total = usage["total"]
        self.last_input = usage["last"]["inputTokens"]
        self.totals = {
            "input": total["inputTokens"],
            "cached_input": total["cachedInputTokens"],
            "uncached_input": total["inputTokens"] - total["cachedInputTokens"],
            "output": total["outputTokens"],
            "reasoning_output": total.get("reasoningOutputTokens", 0),
        }
        self.save()

    def save(self):
        bridge.write(
            "usage.json", {"share": SHARE, "combined_caps": COMBINED, "totals": self.totals}
        )

    def before_request(self):
        """Stop unless an unreported in-flight request and the next one still fit the share."""
        t = self.totals
        over = [
            name
            for name, value in (
                ("input", t["input"] + 2 * (self.last_input + 1500)),
                ("uncached_input", t["uncached_input"] + 6000),
                ("output", t["output"] + 400),
            )
            if value > SHARE[name]
        ]
        if over:
            raise ShareStop(", ".join(over))


async def turn(client, ledger, case, thread, prompt, handler, calls):
    ledger.before_request()
    audit("turn-start", case=case, prompt=prompt)
    updates, pending_call = 0, False
    started = time.monotonic()
    await client.rpc(
        "turn/start",
        {
            "threadId": thread,
            "effort": bridge.EFFORT,
            "input": [{"type": "text", "text": prompt, "text_elements": []}],
        },
    )
    while True:
        require(time.monotonic() - started < bridge.TURN_SECONDS, "turn deadline")
        message = await client.read()
        method, params = message.get("method"), message.get("params", {})
        if method == "item/tool/call":
            name, args = params["tool"], params["arguments"]
            if len(calls) >= 12:
                success, body, payload = (
                    False,
                    "Knowledge tool-call budget exhausted for this turn.",
                    None,
                )
            else:
                success, body, payload = await handler(name, args)
            calls.append(
                {
                    "tool": name,
                    "arguments": args,
                    "success": success,
                    "result": payload if payload is not None else body,
                }
            )
            audit("callback", case=case, ordinal=len(calls), **calls[-1])
            await client.send(
                {
                    "id": message["id"],
                    "result": {
                        "success": success,
                        "contentItems": [{"type": "inputText", "text": body}],
                    },
                }
            )
        elif method == "rawResponseItem/completed":
            item = params.get("item", {})
            kind = item.get("type")
            require(
                kind not in {"web_search_call", "image_generation_call", "local_shell_call"},
                f"unexpected hosted capability: {kind}",
            )
            pending_call = pending_call or kind in {"custom_tool_call", "function_call"}
            audit(
                "raw-item",
                case=case,
                item={k: v for k, v in item.items() if k != "encrypted_content"},
            )
        elif method == "item/completed":
            item = params["item"]
            if item["type"] == "agentMessage":
                audit("answer", case=case, text=item["text"])
            require(
                item["type"] not in FORBIDDEN_ITEMS, f"unexpected capability used: {item['type']}"
            )
        elif method in {"model/rerouted", "turn/modelRerouted"}:
            require(False, "provider rerouted the model")
        elif method == "thread/tokenUsage/updated":
            updates += 1
            ledger.update(params["tokenUsage"])
            audit("usage", case=case, usage=params["tokenUsage"])
            if pending_call:
                ledger.before_request()
            pending_call = False
        elif method in {"error", "warning"}:
            audit("app-server-notice", case=case, method=method, params=params)
        elif method == "turn/completed":
            status = params["turn"]["status"]
            audit(
                "turn",
                case=case,
                status=status,
                error=params["turn"].get("error"),
                calls=len(calls),
                provider_updates=updates,
                ms=round(1000 * (time.monotonic() - started)),
            )
            require(status == "completed", "model turn did not complete")
            require(updates, "missing token usage: the cap cannot be enforced")
            return
        elif "id" in message and method:
            require(False, f"unexpected client callback: {method}")


def state(url):
    engine = lab.create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(lab.text("SET TRANSACTION READ ONLY"))

            def rows(sql):
                return list(conn.execute(lab.text(sql)).scalars().all())

            return {
                "assertions": rows(
                    "SELECT to_jsonb(a) - 'embedding' - 'search_vector' FROM assertions a ORDER BY created_at, id"
                ),
                "sources": rows("SELECT to_jsonb(s) FROM assertion_sources s"),
                "temporal_evidence": rows("SELECT to_jsonb(t) FROM temporal_evidence t"),
                "flush_batches": rows("SELECT to_jsonb(b) FROM flush_batches b"),
            }
    finally:
        engine.dispose()


async def drain(url, worker, identity):
    total = len(state(url)["assertions"])
    for _ in range(120):
        await worker.process_once()
        try:
            return lab.require_complete_index(url, total, identity)
        except RuntimeError:
            await asyncio.sleep(0.5)
    require(False, "embedding worker did not drain")


async def arm_run(mode, arm, arm_root, gate, model_path, provider, ledger, status):
    base = Path(os.environ["KV213_LAB"])
    with lab.disposable_postgres(output=base / f"{mode}-{arm}") as (url, owner, _, _):
        lab.migrate(url)
        lab.reset_and_verify(url)
        settings, token = lab.credentials(url, model_path)
        bridge.clean.add(
            token, settings.token_pepper, url.split("lab:", 1)[1].split("@", 1)[0], url
        )
        async with lab.serve(settings, provider) as (endpoint, app):
            worker = lab.EmbeddingWorker(
                app.database.sessions, settings, provider, worker_id=f"pilot216-{owner}"
            )
            async with bridge.mcp_client(endpoint, token) as (session, initialized):
                tools = await bridge.catalog(session, TOOLS, False)
                instructions = initialized.instructions or ""
                require(
                    instructions and {t["name"] for t in tools} == TOOLS,
                    "incomplete server catalogue",
                )
                require(state(url)["assertions"] == [], "database not empty")
                bridge.write(
                    "environment.json",
                    {
                        "arm": arm,
                        "arm_commit": ARMS[arm],
                        "harness_commit": lab.server_commit(),
                        "database": lab.database_versions(url),
                        "postgres_image": lab.IMAGE,
                        "codex": subprocess.check_output(
                            [os.environ["KV213_CODEX_VENDOR"] + "/bin/codex", "--version"],
                            text=True,
                        ).strip(),
                        "uv_lock_sha256": hashlib.sha256(
                            (arm_root / "uv.lock").read_bytes()
                        ).hexdigest(),
                        "conversations_sha256": hashlib.sha256(
                            (HERE / "scenarios/conversations.json").read_bytes()
                        ).hexdigest(),
                    },
                )
                bridge.write(
                    "instructions.json",
                    {"base": bridge.BASE, "developer": instructions, "tools": tools},
                )
                report = await bridge.preflight("preflight", gate, tools, DISABLED)
                require(report["passed"], "preflight failed, no model turn")
                handler = bridge.mcp_handler(session, TOOLS)
                try:
                    if mode == "rehearsal":
                        begin = json.loads(
                            (
                                await handler(
                                    "begin_knowledge_flush",
                                    {
                                        "idempotency_key": "kv216-rehearsal",
                                        "declared_parts": 1,
                                        "declared_items": 1,
                                    },
                                )
                            )[1]
                        )
                        await handler(
                            "append_knowledge",
                            {
                                "batch_id": begin["batch_id"],
                                "part_number": 1,
                                "assertions": [
                                    {
                                        "content": "Rehearsal row.",
                                        "kind": "user_fact",
                                        "origin": "user",
                                    }
                                ],
                            },
                        )
                        require(
                            (
                                await handler(
                                    "commit_knowledge_flush", {"batch_id": begin["batch_id"]}
                                )
                            )[0],
                            "rehearsal commit failed",
                        )
                        await drain(url, worker, settings.embedding_identity)
                        require(len(state(url)["assertions"]) == 1, "rehearsal row missing")
                    else:
                        auth = Path(os.environ["KV213_CODEX_AUTH"])
                        async with bridge.app_server(
                            "ingestion", gate, auth, disabled=DISABLED
                        ) as client:
                            thread = await bridge.start_thread(client, instructions, tools)
                            for item in json.loads(
                                (HERE / "scenarios/conversations.json").read_text()
                            ):
                                text = "\n".join(
                                    f"{speaker}: {said}" for speaker, said in item["turns"]
                                )
                                status["started"].append(item["id"])
                                await turn(
                                    client,
                                    ledger,
                                    item["id"],
                                    thread,
                                    f"{INGESTION}\n\n{text}\n\nflush knowledge to my MCP",
                                    handler,
                                    [],
                                )
                                status["completed"].append(item["id"])
                                await drain(url, worker, settings.embedding_identity)
                finally:
                    bridge.write("persisted.json", state(url))


def leaves(error):
    if isinstance(error, BaseExceptionGroup):
        return [leaf for inner in error.exceptions for leaf in leaves(inner)]
    return [error]


async def main():
    mode, arm = sys.argv[1], sys.argv[2]
    require(mode in {"rehearsal", "pilot"} and arm in ARMS, "unknown mode or arm")
    arm_root = Path(knowledge_vault.__file__).resolve().parents[2]
    out = HERE / "results"
    previous = out / "pilot-baseline" / "status.json"
    bridge.OUT = out / f"{mode}-{arm}"
    bridge.OUT.mkdir(parents=True)  # one run per arm: a label is never reused
    head = subprocess.check_output(
        ["/usr/bin/git", "rev-parse", "HEAD"], cwd=arm_root, text=True
    ).strip()
    require(head == ARMS[arm], f"wrong source tree for {arm}: {head}")
    if mode == "pilot" and arm == "candidate":
        require(
            json.loads(previous.read_text())["outcome"] in {"complete", "share-cap"},
            "baseline stopped the experiment",
        )
    auth = Path(os.environ["KV213_CODEX_AUTH"])
    bridge.clean.add_json_file(auth)
    gate = Path(os.environ["KV213_GATE"])
    gate.mkdir(mode=0o700, exist_ok=True)
    audit(
        "start",
        mode=mode,
        arm=arm,
        model=bridge.MODEL,
        effort=bridge.EFFORT,
        disabled_features=DISABLED,
        runner_sha256={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (
                Path(__file__),
                Path(bridge.__file__),
                Path(bridge.__file__).parent / "sanitize.py",
            )
        },
    )
    status = {
        "mode": mode,
        "arm": arm,
        "outcome": "failed",
        "stop": None,
        "started": [],
        "completed": [],
    }
    ledger = Ledger()
    try:
        lab.check_semantic_capacity(lab.check_host())
        model_path = Path(os.environ["KV213_MODEL_PATH"])
        manifest = model_path.with_suffix(".json")
        require(
            json.loads(manifest.read_text())
            == json.loads((bridge.ROOT / "scripts/ci/fixtures/arm64-real-model.json").read_text()),
            "manifest mismatch",
        )
        bridge.write("snapshot.json", lab.verify_snapshot(model_path, manifest))
        with lab.offline_environment(Path(os.environ["KV213_LAB"]) / f"cache-{mode}-{arm}"):
            provider = lab.SentenceTransformerProvider(
                str(model_path), lab.DIMENSIONS, allow_download=False, retry_after_seconds=0
            )
            await provider.embed(["offline model readiness probe"])
            await arm_run(mode, arm, arm_root, gate, model_path, provider, ledger, status)
        status["outcome"] = "complete"
    except BaseException as error:
        stops = [leaf for leaf in leaves(error) if isinstance(leaf, ShareStop)]
        if stops and len(stops) == len(leaves(error)):
            status["outcome"], status["stop"] = "share-cap", str(stops[0])
        else:
            status["stop"] = "; ".join(
                bridge.clean.text(f"{type(e).__name__}: {e}") for e in leaves(error)
            )
            raise
    finally:
        status["usage"] = ledger.totals
        ledger.save()
        audit("done", **status)
        bridge.write("status.json", status)


if __name__ == "__main__":
    asyncio.run(main())
