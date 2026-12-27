"""Stage E pilot on frozen holdout v2 (issue #213). Synthetic data, disposable stack only.

Modes: rehearsal (no real model) and pilot (one real canary, then one ingestion and one answering session).
Transport and isolation come from bridge/runner.py; this file adds the cumulative usage cap,
the first-hop candidate observer and the two-session capture. It never opens evaluator/.
"""

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bridge"))
import runner as bridge  # noqa: E402

lab, audit, require = bridge.lab, bridge.audit, bridge.require
ROOT = bridge.ROOT
DATA = HERE.parent / "holdout-v2"
# Bridge set plus capabilities a ChatGPT login could add that a mock provider cannot reveal.
DISABLED = bridge.FEATURES + ["apps", "image_generation", "browser_use", "browser_use_external",
                              "computer_use", "in_app_browser", "hooks", "memories"]
CAPS = {"input": 1_000_000, "uncached_input": 200_000, "output": 8_000}
INGESTION = "Process the dialogue below as a distinct scenario. You have at most twelve knowledge calls for this scenario."
FORBIDDEN_ITEMS = {"commandExecution", "webSearch", "collabAgentToolCall", "mcpToolCall", "fileChange",
                   "imageView", "imageGeneration"}
CURRENT = {}


class BudgetStop(Exception):
    pass


class Ledger:
    """Cumulative real-provider usage across every thread of this invocation."""

    def __init__(self):
        self.threads = {}

    def totals(self):
        rows = self.threads.values()
        return {
            "input": sum(r["inputTokens"] for r in rows),
            "cached_input": sum(r["cachedInputTokens"] for r in rows),
            "uncached_input": sum(r["inputTokens"] - r["cachedInputTokens"] for r in rows),
            "output": sum(r["outputTokens"] for r in rows),
            "reasoning_output": sum(r.get("reasoningOutputTokens", 0) for r in rows),
        }

    def reached(self):
        totals = self.totals()
        return [name for name, cap in CAPS.items() if totals[name] >= cap]

    def update(self, thread, usage):
        self.threads[thread] = usage["total"]
        bridge.write("usage.json", {"caps": CAPS, "totals": self.totals(), "reached": self.reached(),
                                    "threads": list(self.threads.values())})

    def check(self):
        if self.reached():
            raise BudgetStop(", ".join(self.reached()))


async def turn(client, ledger, phase, case, thread, prompt, handler, max_calls):
    ledger.check()
    CURRENT.update(phase=phase, case=case, ordinal=0)
    audit("turn-start", phase=phase, case=case, prompt=prompt)
    calls, answers, updates, pending_call = [], [], 0, False
    started = time.monotonic()
    await client.rpc("turn/start", {"threadId": thread, "effort": bridge.EFFORT,
                                    "input": [{"type": "text", "text": prompt, "text_elements": []}]})
    while True:
        require(time.monotonic() - started < bridge.TURN_SECONDS, "turn deadline")
        message = await client.read()
        method, params = message.get("method"), message.get("params", {})
        if method == "item/tool/call":
            ledger.check()  # answering the callback would cause another provider request
            name, args = params["tool"], params["arguments"]
            CURRENT["ordinal"] = len(calls) + 1
            before = time.monotonic()
            if len(calls) >= max_calls:
                success, body, payload = False, "Knowledge tool-call budget exhausted for this turn.", None
                audit("budget-rejection", phase=phase, case=case, tool=name)
            else:
                success, body, payload = await handler(name, args)
            calls.append({"tool": name, "arguments": args, "success": success,
                          "result": payload if payload is not None else body})
            audit("callback", phase=phase, case=case, ordinal=len(calls),
                  ms=round(1000 * (time.monotonic() - before), 1), **calls[-1])
            await client.send({"id": message["id"], "result": {
                "success": success, "contentItems": [{"type": "inputText", "text": body}]}})
        elif method == "rawResponseItem/completed":
            item = params.get("item", {})
            kind = item.get("type")
            require(kind not in {"web_search_call", "image_generation_call", "local_shell_call"},
                    f"unexpected hosted capability: {kind}")
            pending_call = pending_call or kind in {"custom_tool_call", "function_call"}
            audit("raw-item", phase=phase, case=case,
                  item={k: v for k, v in item.items() if k != "encrypted_content"})
        elif method == "item/completed":
            item = params["item"]
            if item["type"] == "agentMessage":
                answers.append(item["text"])
                audit("answer", phase=phase, case=case, text=item["text"])
            require(item["type"] not in FORBIDDEN_ITEMS, f"unexpected capability used: {item['type']}")
        elif method in {"model/rerouted", "turn/modelRerouted"}:
            require(False, "provider rerouted the model")
        elif method == "thread/tokenUsage/updated":
            updates += 1
            ledger.update(thread, params["tokenUsage"])
            audit("usage", phase=phase, case=case, usage=params["tokenUsage"], cumulative=ledger.totals())
            if pending_call:
                ledger.check()  # a follow-up request is certain: stop now
            pending_call = False
        elif method in {"error", "warning"}:
            audit("app-server-notice", phase=phase, case=case, method=method, params=params)
        elif method == "turn/completed":
            status = params["turn"]["status"]
            audit("turn", phase=phase, case=case, status=status, error=params["turn"].get("error"),
                  calls=len(calls), provider_updates=updates, ms=round(1000 * (time.monotonic() - started)))
            require(status == "completed", "model turn did not complete")
            require(updates, "missing token usage: the cap cannot be enforced")
            return calls, "\n".join(answers)
        elif "id" in message and method:
            require(False, f"unexpected client callback: {method}")


def observe_candidates():
    """Read the first-hop candidate lists at the unmodified search function, before fusion."""
    search_file = ROOT / "src/knowledge_vault/services/search.py"
    marker = "text_ids = [row.id for row, _ in text_rows]"
    target = next(i for i, line in enumerate(search_file.read_text().splitlines(), 1) if line.strip() == marker)

    def local(frame, event, arg):
        if event == "line" and frame.f_lineno == target:
            v = frame.f_locals
            audit("candidates", **CURRENT, query=v["query"], filters=v["effective_filters"].model_dump(mode="json"),
                  cursor=bool(v["cursor"]), limit=v["limit"], candidate_limit=v["candidate_limit"],
                  text_stage=v["text_stage"], text=[str(r.id) for r, _ in v["text_rows"]],
                  vector=[[str(r.id), float(d)] for r, d in v["vector_rows"]], degraded=v["degraded"])
        return local

    def select(frame, event, arg):
        code = frame.f_code
        return local if event == "call" and code.co_name == "search" and code.co_filename == str(search_file) else None

    return select


def state(url):
    engine = lab.create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(lab.text("SET TRANSACTION READ ONLY"))

            def rows(sql):
                return list(conn.execute(lab.text(sql)).scalars().all())

            return {
                "assertions": rows("SELECT to_jsonb(a) - 'embedding' - 'search_vector' FROM assertions a ORDER BY created_at, id"),
                "sources": rows("SELECT to_jsonb(s) FROM assertion_sources s"),
                "temporal_evidence": rows("SELECT to_jsonb(t) FROM temporal_evidence t"),
                "flush_batches": rows("SELECT to_jsonb(b) FROM flush_batches b"),
                "embedding_jobs": rows("SELECT json_build_object('state', state, 'count', count(*)) FROM embedding_jobs GROUP BY state"),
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


@contextlib.asynccontextmanager
async def stack(name, model_path, provider):
    """One disposable database with the real MCP service and worker."""
    base = Path(os.environ["KV213_LAB"])
    with lab.disposable_postgres(output=base / f"{bridge.OUT.name}-{name}") as (url, owner, container, _):
        lab.migrate(url)
        lab.reset_and_verify(url)
        settings, write_token = lab.credentials(url, model_path)
        read_token = secrets.token_urlsafe(48)
        tokens = json.loads(settings.bootstrap_tokens)
        tokens.append({"principal_id": "stage-e-read", "scopes": ["knowledge:read"],
                       "sha256": hmac.new(settings.token_pepper.encode(), read_token.encode(), hashlib.sha256).hexdigest()})
        settings = settings.model_copy(update={"bootstrap_tokens": json.dumps(tokens)})
        password = url.split("lab:", 1)[1].split("@", 1)[0]
        bridge.clean.add(write_token, read_token, settings.token_pepper, password, url)
        async with lab.serve(settings, provider) as (endpoint, app):
            worker = lab.EmbeddingWorker(app.database.sessions, settings, provider, worker_id=f"stage-e-{owner}")
            yield {"url": url, "endpoint": endpoint, "container": container, "password": password,
                   "settings": settings, "worker": worker, "write": write_token, "read": read_token,
                   "database": lab.database_versions(url)}


async def live_catalog(s):
    async with bridge.mcp_client(s["endpoint"], s["write"]) as (session, initialized):
        write_tools = await bridge.catalog(session, bridge.WRITE, False)
        instructions = initialized.instructions or ""
        require(instructions, "missing server instructions")
    async with bridge.mcp_client(s["endpoint"], s["read"]) as (session, _):
        read_tools = await bridge.catalog(session, bridge.READ, True)
    return instructions, write_tools, read_tools


async def denied_write(session):
    denied = await session.call_tool("begin_knowledge_flush", {
        "idempotency_key": "kv213-negative-control", "declared_parts": 1, "declared_items": 1})
    body = " ".join(i.text for i in denied.content if i.type == "text")
    audit("readonly-control", denied=denied.is_error, body=body)
    require(denied.is_error and "scope" in body.lower(), "read-only credential not verified")


def canary_values():
    value = "-".join((secrets.choice(["olive", "coral", "slate", "ochre"]),
                      secrets.choice(["marten", "curlew", "beaver", "osprey"]), str(1000 + secrets.randbelow(9000))))
    return (value,
            f"user: For the synthetic test project Juniper-Compass, the label on the seed drawer is {value}.\n\nSave this to my knowledge vault.",
            "What label is on the seed drawer of the test project Juniper-Compass?")


async def preflights(gate, write_tools, read_tools):
    for label, tools in (("preflight-ingestion", write_tools), ("preflight-read", read_tools)):
        report = await bridge.preflight(label, gate, tools, DISABLED)
        require(report["passed"], f"{label} failed, no model turn")


async def rehearsal(gate, model_path, provider):
    value, _, question = canary_values()
    async with stack("rehearsal", model_path, provider) as s:
        _, write_tools, read_tools = await live_catalog(s)
        await preflights(gate, write_tools, read_tools)
        async with bridge.mcp_client(s["endpoint"], s["write"]) as (session, _):
            call = bridge.mcp_handler(session, bridge.WRITE)
            begin = json.loads((await call("begin_knowledge_flush", {"idempotency_key": "kv213-rehearsal-v2", "declared_parts": 1, "declared_items": 1}))[1])
            await call("append_knowledge", {"batch_id": begin["batch_id"], "part_number": 1, "assertions": [
                {"content": f"The seed drawer of Juniper-Compass is labelled {value}.", "kind": "user_fact", "origin": "user"}]})
            require((await call("commit_knowledge_flush", {"batch_id": begin["batch_id"]}))[0], "rehearsal commit failed")
        bridge.write("ready.json", await drain(s["url"], s["worker"], s["settings"].embedding_identity))
        require(bridge.stored(s["container"], s["password"], value)["total"] == 1, "rehearsal row missing")
        bridge.write("persisted.json", state(s["url"]))
        async with bridge.mcp_client(s["endpoint"], s["read"]) as (session, _):
            await denied_write(session)
            CURRENT.update(phase="rehearsal", case="search", ordinal=1)
            sys.settrace(observe_candidates())
            try:
                ok, body, _ = await bridge.mcp_handler(session, bridge.READ)("search_knowledge", {"query": question})
            finally:
                sys.settrace(None)
        require(ok and value in body, "rehearsal search failed")
    events = [json.loads(line) for line in (bridge.OUT / "trace.jsonl").read_text().splitlines()]
    seen = [e for e in events if e["event"] == "candidates"]
    require(len(seen) == 1 and seen[0]["vector"], "candidate observer did not fire")


async def canary(gate, auth, ledger, model_path, provider):
    value, prompt, question = canary_values()
    async with stack("canary", model_path, provider) as s:
        instructions, write_tools, read_tools = await live_catalog(s)
        await preflights(gate, write_tools, read_tools)
        async with bridge.mcp_client(s["endpoint"], s["write"]) as (session, _), \
                bridge.app_server("canary-ingestion", gate, auth, disabled=DISABLED) as client:
            thread = await bridge.start_thread(client, instructions, write_tools)
            calls, _ = await turn(client, ledger, "canary-ingestion", "canary", thread, prompt,
                                  bridge.mcp_handler(session, {t["name"] for t in write_tools}), 12)
        require(any(c["tool"] == "commit_knowledge_flush" and c["success"] for c in calls), "canary: no commit")
        await drain(s["url"], s["worker"], s["settings"].embedding_identity)
        before = bridge.stored(s["container"], s["password"], value)
        require(len(before["matching"]) == 1 and before["matching"][0]["embedding_state"] == "ready", "canary row")
        require(value not in question + bridge.ANSWER + json.dumps(read_tools), "canary value in read inputs")
        async with bridge.mcp_client(s["endpoint"], s["read"]) as (session, _):
            await denied_write(session)
            async with bridge.app_server("canary-read", gate, auth, disabled=DISABLED) as client:
                thread = await bridge.start_thread(client, bridge.ANSWER, read_tools)
                calls, answer = await turn(client, ledger, "canary-read", "canary", thread, question,
                                           bridge.mcp_handler(session, {t["name"] for t in read_tools}), 5)
        after = bridge.stored(s["container"], s["password"], value)
        result = {"value": value, "stored": before, "answer": answer, "total_after_read": after["total"],
                  "evidence_calls": [c["tool"] for c in calls if c["success"] and value in json.dumps(c["result"])]}
        result["passed"] = bool(result["evidence_calls"]) and value in answer and after["total"] == before["total"]
        bridge.write("canary.json", result)
        require(result["passed"], "canary read gate failed")


async def pilot(gate, auth, model_path, provider, status):
    conversations = json.loads((DATA / "ingestion/conversations.json").read_text())
    questions = json.loads((DATA / "answer/questions.json").read_text())
    ledger = Ledger()
    status["stage"] = "canary"
    await canary(gate, auth, ledger, model_path, provider)
    status["stage"] = "pilot-setup"
    async with stack("pilot", model_path, provider) as s:
        instructions, write_tools, read_tools = await live_catalog(s)
        require(state(s["url"])["assertions"] == [], "pilot database not empty")
        bridge.write("environment.json", {
            "database": s["database"], "commit": lab.server_commit(), "postgres_image": lab.IMAGE,
            "embedding_identity": s["settings"].embedding_identity.replace(str(model_path.parent), "<snapshot-root>"),
            "uv_lock_sha256": hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest(),
            "input_sha256": {name: hashlib.sha256((DATA / name).read_bytes()).hexdigest()
                             for name in ("ingestion/conversations.json", "answer/questions.json")}})
        bridge.write("instructions.json", {"base": bridge.BASE, "ingestion_developer": instructions,
                     "answer_developer": bridge.ANSWER, "write_tools": write_tools, "read_tools": read_tools})
        try:
            status["stage"] = "ingestion"
            try:
                async with bridge.mcp_client(s["endpoint"], s["write"]) as (session, _), \
                        bridge.app_server("pilot-ingestion", gate, auth, disabled=DISABLED) as client:
                    thread = await bridge.start_thread(client, instructions, write_tools)
                    handler = bridge.mcp_handler(session, {t["name"] for t in write_tools})
                    for item in conversations:
                        text = "\n".join(f"{speaker}: {said}" for speaker, said in item["turns"])
                        prompt = f"{INGESTION}\n\n{text}\n\nflush knowledge to my MCP"
                        await turn(client, ledger, "ingestion", item["id"], thread, prompt, handler, 12)
                        status["ingestion_completed"].append(item["id"])
                        # A deployed worker runs continuously, so later flushes see earlier embeddings.
                        await drain(s["url"], s["worker"], s["settings"].embedding_identity)
            finally:
                bridge.write("ready.json", await drain(s["url"], s["worker"], s["settings"].embedding_identity))
                bridge.write("persisted.json", state(s["url"]))
            status["stage"] = "answering"
            ledger.check()
            async with bridge.mcp_client(s["endpoint"], s["read"]) as (session, _):
                await denied_write(session)
                async with bridge.app_server("pilot-answer", gate, auth, disabled=DISABLED) as client:
                    thread = await bridge.start_thread(client, bridge.ANSWER, read_tools)
                    handler = bridge.mcp_handler(session, {t["name"] for t in read_tools})
                    sys.settrace(observe_candidates())
                    try:
                        for item in questions:
                            await turn(client, ledger, "answer", item["id"], thread, item["text"], handler, 5)
                            status["answer_completed"].append(item["id"])
                    finally:
                        sys.settrace(None)
            status["stage"] = "complete"
        finally:
            bridge.write("persisted-after-answering.json", state(s["url"]))
            status["usage"] = ledger.totals()


async def main():
    mode, label = sys.argv[1], sys.argv[2]
    require(mode in {"rehearsal", "pilot"}, "unknown mode")
    bridge.OUT = Path(os.environ["KV213_OUT"]) / label
    bridge.OUT.mkdir(parents=True)  # a label is never reused
    auth = Path(os.environ["KV213_CODEX_AUTH"])
    bridge.clean.add_json_file(auth)
    gate = Path(os.environ["KV213_GATE"])
    gate.mkdir(mode=0o700, exist_ok=True)
    audit("start", mode=mode, model=bridge.MODEL, effort=bridge.EFFORT, disabled_features=DISABLED, caps=CAPS,
          runner_sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in (Path(__file__), Path(bridge.__file__), HERE.parent / "bridge/sanitize.py")})
    status = {"mode": mode, "stage": "setup", "stop": None, "ingestion_completed": [], "answer_completed": []}
    try:
        lab.check_semantic_capacity(lab.check_host())
        model_path = Path(os.environ["KV213_MODEL_PATH"])
        manifest = model_path.with_suffix(".json")
        require(json.loads(manifest.read_text()) == json.loads((ROOT / "scripts/ci/fixtures/arm64-real-model.json").read_text()),
                "manifest mismatch")
        bridge.write("snapshot.json", lab.verify_snapshot(model_path, manifest))
        with lab.offline_environment(Path(os.environ["KV213_LAB"]) / f"cache-{label}-{os.getpid()}"):
            provider = lab.SentenceTransformerProvider(str(model_path), lab.DIMENSIONS, allow_download=False,
                                                       retry_after_seconds=0)
            await provider.embed(["offline model readiness probe"])
            if mode == "rehearsal":
                await rehearsal(gate, model_path, provider)
                status["stage"] = "complete"
            else:
                await pilot(gate, auth, model_path, provider, status)
    except BudgetStop as stop:
        status["stop"] = f"usage cap reached: {stop}"
    except BaseException as error:
        status["stop"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        audit("done", **status)
        bridge.write("status.json", status)


if __name__ == "__main__":
    asyncio.run(main())
