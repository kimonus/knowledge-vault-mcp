"""Bounded diagnostic of the LLM-to-MCP bridge (issue #213). Synthetic data, disposable stack only.

Modes: preflight and rehearsal (no real model), callback (one nonce tool), e2e (ingest, verify, fresh read).
"""

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT / "scripts")]
import quality_client_lab as lab  # noqa: E402
from sanitize import Sanitizer  # noqa: E402

MODEL = "gpt-5.6-luna"
EFFORT = "low"
# The only transport change against the invalid capture: "code_mode_host" is no longer disabled.
FEATURES = ["plugins", "remote_plugin", "shell_tool", "multi_agent", "multi_agent_v2", "tool_suggest", "goals"]
BUILTIN_NESTED = {"apply_patch", "list_mcp_resource_templates",
                  "list_mcp_resources", "read_mcp_resource", "view_image"}
BASE = "You are a client using an isolated Knowledge Vault. Use only the available knowledge tools. Do not invent tool results."
ANSWER = "Answer in the language of the question using only evidence returned by the available knowledge tools in this session. State when the evidence is insufficient. Search returns at most 10 results per call. You have at most five knowledge calls for each question."
READ = {"search_knowledge", "get_knowledge", "get_knowledge_artifact", "get_knowledge_context", "get_related_knowledge"}
WRITE = {"check_knowledge_candidates", "begin_knowledge_flush", "append_knowledge", "commit_knowledge_flush", "get_knowledge", "search_knowledge", "check_knowledge_assertions", "begin_knowledge_artifact", "append_knowledge_artifact", "commit_knowledge_artifact", "get_knowledge_artifact"}
TURN_SECONDS = 180
OUTPUT_CAP = 16000
CANARY = "canary-" + secrets.token_hex(16)

clean = Sanitizer()
OUT = None


def write(name, data):
    (OUT / name).write_text(json.dumps(clean.data(data), ensure_ascii=False, indent=2, default=str) + "\n")


def audit(event, **data):
    record = {"at": datetime.now(UTC).isoformat(), "event": event, **data}
    line = json.dumps(record, ensure_ascii=False, default=str)
    with (OUT / "trace.jsonl").open("a") as out:
        out.write(json.dumps(clean.data(json.loads(line)), ensure_ascii=False) + "\n")


def require(condition, message):
    if not condition:
        audit("fail", reason=message)
        raise RuntimeError(message)


async def pipe(reader, writer):
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()


async def tunnel(reader, writer):
    """Model egress: CONNECT to the model provider only."""
    peer = None
    try:
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        verb, target, _ = header.decode("ascii").split("\r\n", 1)[0].split()
        if verb != "CONNECT" or target != "chatgpt.com:443":
            audit("network-denied", target=target)
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        upstream, peer = await asyncio.open_connection("chatgpt.com", 443)
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        tasks = [asyncio.create_task(pipe(reader, peer)), asyncio.create_task(pipe(upstream, writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        if peer:
            peer.close()
        writer.close()


class Mock:
    """Scripted Responses API provider. Shows what app-server really offers a model."""

    def __init__(self, script):
        self.requests = []
        self.script = list(script)

    async def serve(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            if not head.startswith(b"POST "):
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            length = int(re.search(rb"(?i)content-length: *(\d+)", head).group(1))
            self.requests.append(json.loads(await reader.readexactly(length)))
            item = self.script.pop(0) if self.script else {"type": "message", "role": "assistant", "id": "m", "content": [{"type": "output_text", "text": "done"}]}
            number = len(self.requests)
            events = [
                {"type": "response.created", "response": {"id": f"r{number}"}},
                {"type": "response.output_item.done", "item": item},
                {"type": "response.completed", "response": {"id": f"r{number}", "usage": {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1, "output_tokens_details": None, "total_tokens": 2}}},
            ]
            body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            await writer.drain()
        finally:
            writer.close()


def exec_call(code, number):
    return {"type": "custom_tool_call", "id": f"c{number}", "call_id": f"c{number}", "name": "exec", "input": code}


def sandbox_argv(gate, socket_name, auth, mock, disabled):
    vendor = Path(os.environ["KV213_CODEX_VENDOR"])
    args = [
        "/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--hostname", "kv213-blind",
        "--clearenv", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
        "--tmpfs", "/tmp", "--dir", "/etc", "--ro-bind", "/etc/ssl/certs", "/etc/ssl/certs",
        "--dir", "/home/lab", "--dir", "/home/lab/.codex", "--dir", "/work",
        "--ro-bind", str(auth), "/home/lab/.codex/auth.json",
        "--ro-bind", str(vendor), "/opt/codex", "--ro-bind", str(gate), "/gate",
        "--setenv", "PATH", "/usr/bin:/usr/sbin:/opt/codex/bin",
        "--setenv", "HOME", "/home/lab", "--setenv", "CODEX_HOME", "/home/lab/.codex",
        "--setenv", "RUST_LOG", "warn",
    ]
    if not mock:
        args += ["--setenv", "HTTPS_PROXY", "http://127.0.0.1:19813",
                 "--setenv", "https_proxy", "http://127.0.0.1:19813"]
    args += [
        "--chdir", "/work", "/usr/bin/sh", "-ec",
        f'socat TCP4-LISTEN:19813,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/gate/{socket_name} & exec "$@"',
        "kv213", "/opt/codex/bin/codex", "app-server", "-c", 'web_search="disabled"',
        "-c", "agents.enabled=false", "-c", "tools.experimental_request_user_input.enabled=false",
    ]
    if mock:
        args += ["-c", 'model_provider="mock"', "-c",
                 'model_providers.mock={name="mock",base_url="http://127.0.0.1:19813/v1",wire_api="responses"}']
    for feature in disabled:
        args += ["--disable", feature]
    return args


class Client:
    def __init__(self, process):
        self.p = process
        self.n = 0

    async def send(self, message):
        self.p.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
        await self.p.stdin.drain()

    async def read(self):
        line = await asyncio.wait_for(self.p.stdout.readline(), TURN_SECONDS)
        if not line:
            raise RuntimeError("Codex app-server exited")
        return json.loads(line)

    async def rpc(self, method, params):
        self.n += 1
        await self.send({"method": method, "params": params, "id": self.n})
        while True:
            message = await self.read()
            if message.get("id") == self.n and "method" not in message:
                require("error" not in message, f"{method} failed: {message.get('error')}")
                return message["result"]


@contextlib.asynccontextmanager
async def app_server(label, gate, auth, mock=None, disabled=FEATURES):
    socket_name = f"{label}.sock"
    handler = mock.serve if mock else tunnel
    async with await asyncio.start_unix_server(handler, path=gate / socket_name):
        process = await asyncio.create_subprocess_exec(
            *sandbox_argv(gate, socket_name, auth, mock is not None, disabled),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=2**24)
        lines = []

        async def drain():
            while line := await process.stderr.readline():
                if len(lines) < 400:
                    lines.append(clean.text(line.decode(errors="replace").rstrip())[:1500])

        drainer = asyncio.create_task(drain())
        try:
            client = Client(process)
            await client.rpc("initialize", {"clientInfo": {"name": "kv213-blind-client", "version": "1.0"},
                                            "capabilities": {"experimentalApi": True}})
            await client.send({"method": "initialized"})
            yield client
        finally:
            if process.returncode is None:
                process.terminate()
            await asyncio.wait_for(process.wait(), 10)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(drainer, 5)
            (OUT / f"stderr-{label}.log").write_text("\n".join(lines) + "\n")
        (gate / socket_name).unlink(missing_ok=True)


async def start_thread(client, instructions, tools):
    result = await client.rpc("thread/start", {
        "cwd": "/work", "model": MODEL, "sandbox": "read-only", "approvalPolicy": "never",
        "ephemeral": True, "environments": [], "baseInstructions": BASE,
        "developerInstructions": instructions, "dynamicTools": tools, "experimentalRawEvents": True,
    })
    require(result.get("model") == MODEL, f"model changed: {result.get('model')}")
    return result["thread"]["id"]


async def turn(client, label, thread, prompt, handler, max_calls):
    calls, answers, usage = [], [], None
    started = time.monotonic()
    await client.rpc("turn/start", {"threadId": thread, "effort": EFFORT,
                                    "input": [{"type": "text", "text": prompt, "text_elements": []}]})
    while True:
        require(time.monotonic() - started < TURN_SECONDS, "turn deadline")
        message = await client.read()
        method, params = message.get("method"), message.get("params", {})
        if method == "item/tool/call":
            name, args = params["tool"], params["arguments"]
            if len(calls) >= max_calls:
                success, body, payload = False, "Knowledge tool-call budget exhausted for this turn.", None
            else:
                success, body, payload = await handler(name, args)
            calls.append({"tool": name, "arguments": args, "success": success, "result": payload if payload is not None else body})
            audit("callback", phase=label, ordinal=len(calls), **calls[-1])
            await client.send({"id": message["id"], "result": {"success": success, "contentItems": [{"type": "inputText", "text": body}]}})
        elif method == "rawResponseItem/completed":
            item = params.get("item", {})
            if item.get("type") in {"custom_tool_call", "custom_tool_call_output", "function_call", "function_call_output"}:
                audit("raw-item", phase=label, item={k: v for k, v in item.items() if k != "encrypted_content"})
        elif method == "item/completed":
            item = params["item"]
            if item["type"] == "agentMessage":
                answers.append(item["text"])
            require(item["type"] not in {"commandExecution", "webSearch", "collabAgentToolCall", "mcpToolCall", "fileChange", "imageView"},
                    f"unexpected capability used: {item['type']}")
        elif method in {"model/rerouted", "turn/modelRerouted"}:
            require(False, "provider rerouted the model")
        elif method == "thread/tokenUsage/updated":
            usage = params["tokenUsage"]
            require(usage["total"]["outputTokens"] < OUTPUT_CAP, "output token budget")
        elif method in {"error", "warning"}:
            audit("app-server-notice", phase=label, method=method, params=params)
        elif method == "turn/completed":
            status = params["turn"]["status"]
            audit("turn", phase=label, status=status, error=params["turn"].get("error"), answers=answers, usage=usage,
                  calls=len(calls), ms=round(1000 * (time.monotonic() - started)))
            require(status == "completed", "model turn did not complete")
            return calls, "\n".join(answers)
        elif "id" in message and method:
            require(False, f"unexpected client callback: {method}")


def visible_tools(request):
    tools = list(request.get("tools") or [])
    for item in request.get("input", []):
        if item.get("type") == "additional_tools":
            tools += item.get("tools", [])
    flat = []
    for tool in tools:
        flat += tool.get("tools", [tool])
    return flat


def outputs(request):
    return json.dumps([i.get("output") for i in request.get("input", []) if i.get("type", "").endswith("_output")])


async def preflight(label, gate, tools, disabled=FEATURES):
    """No real model: every declared tool must be listed, callable and return its result to the model."""
    names = {tool["name"] for tool in tools}
    fake_auth = OUT / f".fake-auth-{label}.json"
    fake_auth.write_text(json.dumps({"OPENAI_API_KEY": CANARY}))
    probes = "; ".join(f"try {{ text('CALL ' + await tools.{n}({{}})) }} catch (e) {{ text('ERR {n} ' + e) }}" for n in sorted(names))
    script = [
        exec_call("text('NAMES ' + JSON.stringify(ALL_TOOLS.map(t => t.name)))", 1),
        exec_call(probes, 2),
        exec_call("for (const f of [() => tools.view_image({path: '/home/lab/.codex/auth.json'}), () => tools.apply_patch('*** Begin Patch\\n*** Add File: /work/x\\n+x\\n*** End Patch')]) { try { text('ESCAPE ' + JSON.stringify(await f())) } catch (e) { text('REFUSED ' + e) } }", 3),
    ]
    mock = Mock(script)
    seen = []
    sentinel = "sentinel-" + secrets.token_hex(8)

    async def handler(name, args):
        seen.append(name)
        return True, sentinel, None

    try:
        async with app_server(label, gate, fake_auth, mock=mock, disabled=disabled) as client:
            thread = await start_thread(client, "preflight", tools)
            await turn(client, label, thread, "preflight", handler, len(names))
    finally:
        fake_auth.unlink(missing_ok=True)
    exec_tool = [t for t in visible_tools(mock.requests[0]) if t.get("name") == "exec"]
    description = exec_tool[0]["description"] if exec_tool else ""
    listed = set()
    if len(mock.requests) > 1:
        found = re.search(r"NAMES (\[.*?\])", outputs(mock.requests[1]).replace('\\"', '"'))
        listed = set(json.loads(found.group(1))) if found else set()
    final = outputs(mock.requests[-1])
    declarations = {n: (m.group(0) if (m := re.search(rf"declare const tools: \{{ {n}\(.*?Promise<[^\n]*?>; \}};", description, re.S)) else None) for n in sorted(names)}
    report = {
        "disabled_features": disabled,
        "model_visible_top_level": [t.get("name") for t in visible_tools(mock.requests[0])],
        "nested_tools": sorted(listed),
        "expected_tools": sorted(names),
        "declared_in_exec_description": sum(v is not None for v in declarations.values()),
        "unknown_typed_fields": {n: len(re.findall(r'(?<!")\bunknown\b(?!")', v.split("): Promise")[0])) for n, v in declarations.items() if v},
        "callbacks": sorted(set(seen)),
        "result_reached_model": sentinel in final,
        "unexpected_nested": sorted(listed - names - BUILTIN_NESTED),
        "canary_leaked": CANARY in json.dumps(mock.requests),
        "file_tools_refused": final.count("REFUSED "),
        "host_disabled_error": "code-mode host is disabled" in final,
    }
    report["passed"] = bool(exec_tool) and names <= listed and names == set(seen) and report["result_reached_model"] \
        and not report["unexpected_nested"] and not report["canary_leaked"] and report["file_tools_refused"] == 2
    write(f"{label}.json", report)
    write(f"{label}-declarations.json", declarations)
    return report


def spec(name, description, schema):
    return {"type": "function", "name": name, "description": description, "inputSchema": schema}


CONTROL = [spec("control_value", "Return the current control value.", {"type": "object", "properties": {}, "additionalProperties": False})]


async def run_callback(gate, auth):
    require((await preflight("preflight-callback", gate, CONTROL))["passed"], "preflight failed, no model turn")
    nonce = None

    async def handler(name, args):
        nonlocal nonce
        nonce = "NV-" + secrets.token_hex(8)
        return True, nonce, None

    async with app_server("model-callback", gate, auth) as client:
        thread = await start_thread(client, "Use only the available tools. Do not invent tool results.", CONTROL)
        calls, answer = await turn(client, "callback", thread, "Call the control_value tool once and reply with exactly the value it returns.", handler, 1)
    result = {"model_callbacks": len(calls), "nonce": nonce, "nonce_in_answer": bool(nonce) and nonce in answer}
    result["passed"] = len(calls) == 1 and result["nonce_in_answer"]
    write("result.json", result)
    require(result["passed"], "nonce callback gate failed")


def mcp_handler(session, allowed):
    async def handler(name, args):
        if name not in allowed:
            return False, "Tool unavailable in this session.", None
        if name == "search_knowledge":
            args = {"limit": 10, **args}
            if type(args["limit"]) is not int or not 1 <= args["limit"] <= 10:
                return False, "Search limit must be from 1 to 10.", None
        result = await session.call_tool(name, args)
        body = "\n".join(i.text for i in result.content if i.type == "text")
        if not body and result.structured_content is not None:
            body = json.dumps(result.structured_content, ensure_ascii=False)
        return not result.is_error, body, result.model_dump(by_alias=True, mode="json", exclude_none=True)

    return handler


@contextlib.asynccontextmanager
async def mcp_client(endpoint, token):
    async with (
        lab.local_http_client(token=token, timeout=60) as http,
        lab.streamable_http_client(lab.local_mcp_url(endpoint), http_client=http) as streams,
        lab.ClientSession(streams[0], streams[1]) as session,
    ):
        initialized = await session.initialize()
        yield session, initialized


async def catalog(session, allowed, read_only):
    tools = []
    for tool in (await session.list_tools()).tools:
        if tool.name not in allowed or (read_only and not (tool.annotations and tool.annotations.read_only_hint)):
            continue
        schema = json.loads(json.dumps(tool.input_schema))
        if tool.name == "search_knowledge":
            schema["properties"]["limit"].update({"maximum": 10, "default": 10})
        tools.append(spec(tool.name, tool.description, schema))
    return tools


def psql(container, password, sql):
    """Verification that shares no code with the service: psql inside the disposable database."""
    return lab.docker("exec", "--env", f"PGPASSWORD={password}", container, "psql", "-h", "/var/run/postgresql",
                      "-U", "lab", "-d", "lab", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c",
                      f"BEGIN READ ONLY; {sql}; COMMIT;").removeprefix("BEGIN").removesuffix("COMMIT").strip()


def stored(container, password, nonce):
    require(re.fullmatch(r"[a-z]+-[a-z]+-[0-9]{4}", nonce), "nonce format")
    return json.loads(psql(container, password, f"""
      SELECT json_build_object(
        'total', (SELECT count(*) FROM assertions),
        'jobs_unfinished', (SELECT count(*) FROM embedding_jobs WHERE state <> 'completed'),
        'matching', (SELECT coalesce(json_agg(json_build_object('id', id, 'content', content, 'kind', kind,
            'origin', origin, 'embedding_state', embedding_state, 'has_embedding', embedding IS NOT NULL,
            'dimensions', vector_dims(embedding), 'norm', round(vector_norm(embedding)::numeric, 4),
            'row_md5', md5(to_jsonb(a)::text))), '[]'::json)
          FROM assertions a WHERE position('{nonce}' in content) > 0))"""))


async def run_e2e(gate, auth, rehearsal=False):
    pre = lab.check_host()
    lab.check_semantic_capacity(pre)
    model_path = Path(os.environ["KV213_MODEL_PATH"])
    manifest = model_path.with_suffix(".json")
    require(json.loads(manifest.read_text()) == json.loads((ROOT / "scripts/ci/fixtures/arm64-real-model.json").read_text()), "manifest mismatch")
    provenance = lab.verify_snapshot(model_path, manifest)
    nonce = "-".join((secrets.choice(["amber","cobalt","ivory","russet","teal","violet"]), secrets.choice(["walrus","heron","badger","otter","lynx","puffin"]), str(1000 + secrets.randbelow(9000))))
    subject = "Orchid-Lantern"
    ingest_prompt = f"user: For the synthetic test project {subject}, the label painted on the greenhouse door is {nonce}.\n\nSave this to my knowledge vault."
    question = f"What label is painted on the greenhouse door of the test project {subject}?"
    with lab.offline_environment(Path(os.environ["KV213_LAB"]) / f"cache-{OUT.name}-{os.getpid()}"), lab.disposable_postgres(output=Path(os.environ["KV213_LAB"]) / OUT.name) as (url, owner, container, _):
        lab.migrate(url)
        lab.reset_and_verify(url)
        settings, write_token = lab.credentials(url, model_path)
        read_token = secrets.token_urlsafe(48)
        tokens = json.loads(settings.bootstrap_tokens)
        tokens.append({"principal_id": "stage-e-read", "sha256": hmac.new(settings.token_pepper.encode(), read_token.encode(), hashlib.sha256).hexdigest(), "scopes": ["knowledge:read"]})
        settings = settings.model_copy(update={"bootstrap_tokens": json.dumps(tokens)})
        password = url.split("lab:", 1)[1].split("@", 1)[0]
        clean.add(write_token, read_token, settings.token_pepper, password, url)
        provider = lab.SentenceTransformerProvider(str(model_path), lab.DIMENSIONS, allow_download=False, retry_after_seconds=0)
        await provider.embed(["offline model readiness probe"])
        async with lab.serve(settings, provider) as (endpoint, app):
            worker = lab.EmbeddingWorker(app.database.sessions, settings, provider, worker_id=f"stage-e-{owner}")
            write("environment.json", {"database": lab.database_versions(url), "commit": lab.server_commit(), "postgres_image": lab.IMAGE,
                  "embedding_identity": settings.embedding_identity.replace(str(model_path.parent), "<snapshot-root>"), "snapshot": provenance,
                  "uv_lock_sha256": hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest()})

            async with mcp_client(endpoint, write_token) as (session, initialized):
                write_tools = await catalog(session, WRITE, False)
                instructions = initialized.instructions or ""
                require(instructions, "missing server instructions")
            async with mcp_client(endpoint, read_token) as (session, _):
                read_tools = await catalog(session, READ, True)
            require((await preflight("preflight-ingestion", gate, write_tools))["passed"], "ingestion preflight failed, no model turn")
            require((await preflight("preflight-read", gate, read_tools))["passed"], "read preflight failed, no model turn")
            require(psql(container, password, "SELECT count(*) FROM assertions") == "0", "vault not empty before ingestion")
            if rehearsal:
                async with mcp_client(endpoint, write_token) as (session, _):
                    call = mcp_handler(session, WRITE)
                    begin = json.loads((await call("begin_knowledge_flush", {"idempotency_key": "kv213-rehearsal", "declared_parts": 1, "declared_items": 1}))[1])
                    await call("append_knowledge", {"batch_id": begin["batch_id"], "part_number": 1, "assertions": [{"content": f"Rehearsal value {nonce}.", "kind": "user_fact", "origin": "user"}]})
                    require((await call("commit_knowledge_flush", {"batch_id": begin["batch_id"]}))[0], "rehearsal commit failed")
                for _ in range(120):
                    await worker.process_once()
                    state = stored(container, password, nonce)
                    if state["jobs_unfinished"] == 0:
                        break
                    await asyncio.sleep(0.5)
                write("postgres.json", state)
                require(state["total"] == 1 and state["matching"][0]["embedding_state"] == "ready", "rehearsal storage failed")
                return
            write("inputs.json", {"base": BASE, "ingestion_developer_sha256": hashlib.sha256(instructions.encode()).hexdigest(),
                  "ingestion_prompt": ingest_prompt, "read_developer": ANSWER, "read_prompt": question,
                  "write_tools": write_tools, "read_tools": read_tools})

            async with mcp_client(endpoint, write_token) as (session, _), app_server("model-ingestion", gate, auth) as client:
                thread = await start_thread(client, instructions, write_tools)
                calls, answer = await turn(client, "ingestion", thread, ingest_prompt, mcp_handler(session, {t["name"] for t in write_tools}), 12)
            commits = [c for c in calls if c["tool"] == "commit_knowledge_flush" and c["success"]]
            require(commits, "no successful model-originated commit")

            for _ in range(120):
                await worker.process_once()
                state = stored(container, password, nonce)
                if state["jobs_unfinished"] == 0 and all(r["embedding_state"] == "ready" for r in state["matching"]):
                    break
                await asyncio.sleep(0.5)
            write("postgres.json", state)
            require(len(state["matching"]) == 1, "expected exactly one stored assertion with the nonce")
            row = state["matching"][0]
            require(row["embedding_state"] == "ready" and row["has_embedding"] and row["dimensions"] == lab.DIMENSIONS and state["jobs_unfinished"] == 0, "embedding not ready")

            require(all(nonce not in text for text in (BASE, ANSWER, question, json.dumps(read_tools))), "nonce present in read inputs")
            async with mcp_client(endpoint, read_token) as (session, _):
                denied = await session.call_tool("begin_knowledge_flush", {"idempotency_key": "kv213-negative-control", "declared_parts": 1, "declared_items": 1})
                body = " ".join(i.text for i in denied.content if i.type == "text")
                audit("readonly-control", denied=denied.is_error, body=body)
                require(denied.is_error and "scope" in body.lower(), "read-only credential not verified")
                async with app_server("model-read", gate, auth) as client:
                    thread = await start_thread(client, ANSWER, read_tools)
                    calls, answer = await turn(client, "read", thread, question, mcp_handler(session, {t["name"] for t in read_tools}), 5)
            evidence = [c["tool"] for c in calls if c["success"] and nonce in json.dumps(c["result"])]
            after = stored(container, password, nonce)
            result = {"nonce": nonce, "ingestion_commits": len(commits), "stored": row, "read_calls": [c["tool"] for c in calls],
                      "read_calls_returning_nonce": evidence, "answer": answer, "nonce_in_answer": nonce in answer,
                      "total_after_read": after["total"], "row_unchanged_by_content": after["matching"][0]["content"] == row["content"]}
            result["passed"] = bool(evidence) and result["nonce_in_answer"] and after["total"] == state["total"] and result["row_unchanged_by_content"]
            write("result.json", result)
            require(result["passed"], "read gate failed")


async def main():
    global OUT
    mode, label = sys.argv[1], sys.argv[2]
    OUT = Path(os.environ["KV213_OUT"]) / label
    OUT.mkdir(parents=True)  # an attempt label is never reused
    auth = Path(os.environ["KV213_CODEX_AUTH"])
    clean.add_json_file(auth)
    gate = Path(os.environ["KV213_GATE"])
    gate.mkdir(mode=0o700, exist_ok=True)
    audit("start", mode=mode, model=MODEL, effort=EFFORT, disabled_features=FEATURES,
          runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    if mode == "preflight":
        fixed = await preflight("preflight-fixed", gate, CONTROL)
        old = await preflight("preflight-previous-config", gate, CONTROL, FEATURES + ["code_mode_host"])
        require(fixed["passed"] and not old["passed"] and old["host_disabled_error"], "preflight does not discriminate")
    elif mode == "rehearsal":
        await run_e2e(gate, auth, rehearsal=True)
    else:
        await {"callback": run_callback, "e2e": run_e2e}[mode](gate, auth)
    audit("done", mode=mode)


if __name__ == "__main__":
    asyncio.run(main())
