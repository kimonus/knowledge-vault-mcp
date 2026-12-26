import asyncio
import contextlib
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import time
from datetime import UTC, datetime

ROOT = Path(__file__).resolve().parent
PRODUCT = Path(os.environ["KV213_PRODUCT"])
FROZEN = Path(os.environ["KV213_FROZEN"])
MODEL_PATH = Path(os.environ["KV213_MODEL_PATH"])
AUTH = Path(os.environ["KV213_CODEX_AUTH"])
CODEX = Path(os.environ["KV213_CODEX_VENDOR"])
sys.path.insert(0, str(PRODUCT / "scripts"))
import quality_client_lab as lab

MODEL = "gpt-5.6-luna"
EFFORT = "low"
PER_TURN = {"ingestion": 12, "answer": 5}
SESSION_OUTPUT_CAP = 16000
SESSION_INPUT_CAP = 2000000
TURN_SECONDS = 180
SEARCH_LIMIT = 10
BASE = "You are a client using an isolated Knowledge Vault. Use only the available knowledge tools. Do not invent tool results."
ANSWER = "Answer in the language of the question using only evidence returned by the available knowledge tools in this session. State when the evidence is insufficient. Search returns at most 10 results per call. You have at most five knowledge calls for each question."
INGESTION = "Process the dialogue below as a distinct scenario. You have at most twelve knowledge calls for this scenario."
FEATURES = ["plugins", "remote_plugin", "shell_tool", "multi_agent", "multi_agent_v2", "tool_suggest", "code_mode_host"]
READ = {"search_knowledge", "get_knowledge", "get_knowledge_artifact", "get_knowledge_context", "get_related_knowledge"}
WRITE = {"check_knowledge_candidates", "begin_knowledge_flush", "append_knowledge", "commit_knowledge_flush", "get_knowledge", "search_knowledge", "check_knowledge_assertions", "begin_knowledge_artifact", "append_knowledge_artifact", "commit_knowledge_artifact", "get_knowledge_artifact"}
HOSTS = {"chatgpt.com:443"}

def write(name, data):
    (ROOT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")

def audit(event, **data):
    with (ROOT / "trace.jsonl").open("a") as out:
        out.write(json.dumps({"at": datetime.now(UTC).isoformat(), "event": event, **data}, ensure_ascii=False, default=str) + "\n")

async def tunnel(in_reader, in_writer):
    peer = None
    try:
        header = await asyncio.wait_for(in_reader.readuntil(b"\r\n\r\n"), 10)
        verb, target, _ = header.decode("ascii").split("\r\n", 1)[0].split()
        if verb != "CONNECT" or target not in HOSTS:
            audit("network-denied", target=target if target.isascii() else "invalid")
            in_writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            await in_writer.drain()
            return
        upstream, peer = await asyncio.open_connection(target.split(":")[0], 443)
        audit("model-tunnel", target=target)
        in_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await in_writer.drain()
        async def copy(reader, writer):
            while block := await reader.read(65536):
                writer.write(block)
                await writer.drain()
        tasks = [asyncio.create_task(copy(in_reader, peer)), asyncio.create_task(copy(upstream, in_writer))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        if peer:
            peer.close()
        in_writer.close()

def sandbox_argv(gateway):
    args = [
        "/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--hostname", "kv213-blind",
        "--clearenv", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
        "--tmpfs", "/tmp", "--dir", "/etc", "--ro-bind", "/etc/ssl/certs", "/etc/ssl/certs",
        "--dir", "/home/lab", "--dir", "/home/lab/.codex", "--dir", "/work",
        "--ro-bind", str(AUTH), "/home/lab/.codex/auth.json",
        "--ro-bind", str(CODEX), "/opt/codex", "--ro-bind", str(gateway), "/gate",
        "--setenv", "PATH", "/usr/bin:/usr/sbin:/opt/codex/bin",
        "--setenv", "HOME", "/home/lab", "--setenv", "CODEX_HOME", "/home/lab/.codex",
        "--setenv", "HTTPS_PROXY", "http://127.0.0.1:19813",
        "--setenv", "https_proxy", "http://127.0.0.1:19813",
        "--chdir", "/work", "/usr/bin/sh", "-ec",
        'socat TCP4-LISTEN:19813,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/gate/model.sock & exec "$@"',
        "kv213", "/opt/codex/bin/codex", "app-server", "-c", 'web_search="disabled"',
    ]
    for feature in FEATURES:
        args += ["--disable", feature]
    return args

class Client:
    def __init__(self, process):
        self.p = process
        self.n = 0

    async def send(self, msg):
        self.p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        await self.p.stdin.drain()

    async def request(self, method, params):
        self.n += 1
        await self.send({"method": method, "params": params, "id": self.n})
        return self.n

    async def events(self):
        while line := await self.p.stdout.readline():
            yield json.loads(line)
        raise RuntimeError(f"Codex app-server exited ({await self.p.wait()})")

    async def response(self, request_id):
        async for message in self.events():
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(f"app-server request failed: {message['error']}")
                return message["result"]

    async def init(self):
        await self.response(await self.request("initialize", {
            "clientInfo": {"name": "kv213-blind-client", "version": "1.0"},
            "capabilities": {"experimentalApi": True},
        }))
        await self.send({"method": "initialized"})

@contextlib.asynccontextmanager
async def isolated(gateway):
    p = await asyncio.create_subprocess_exec(*sandbox_argv(gateway), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=2**24)
    try:
        c = Client(p)
        await asyncio.wait_for(c.init(), 30)
        yield c
    finally:
        if p.returncode is None:
            p.terminate()
            await asyncio.wait_for(p.wait(), 10)

def tool_spec(tool):
    inputs = tool.input_schema
    if tool.name == "search_knowledge":
        inputs = json.loads(json.dumps(inputs))
        inputs["properties"]["limit"].update({"maximum": SEARCH_LIMIT, "default": SEARCH_LIMIT})
    return {"type": "function", "name": tool.name, "description": tool.description, "inputSchema": inputs}

def result_text(result):
    body = [{"type": "inputText", "text": item.text} for item in result.content if item.type == "text"]
    if not body and result.structured_content is not None:
        body.append({"type": "inputText", "text": json.dumps(result.structured_content, ensure_ascii=False)})
    return body

async def one_turn(c, mcp, phase, case, thread, allowed, prompt):
    start = time.monotonic()
    call_count = 0
    answer = []
    usage = None
    await c.request("turn/start", {"threadId": thread, "input": [{"type": "text", "text": prompt, "text_elements": []}], "effort": EFFORT})
    async for msg in c.events():
        method = msg.get("method")
        p = msg.get("params", {})
        if "error" in msg:
            raise RuntimeError(f"turn request failed: {msg['error']}")
        if method == "item/tool/call":
            name, original = p["tool"], p["arguments"]
            args = dict(original)
            call_count += 1
            if name == "search_knowledge":
                args.setdefault("limit", SEARCH_LIMIT)
            rejection = None
            if call_count > PER_TURN[phase]:
                rejection = "Knowledge tool-call budget exhausted for this turn."
            elif name not in allowed:
                rejection = "Tool unavailable in this session."
            elif name == "search_knowledge" and (type(args["limit"]) is not int or not 1 <= args["limit"] <= SEARCH_LIMIT):
                rejection = "Search limit must be from 1 to 10."
            before = time.monotonic()
            if rejection:
                body = [{"type": "inputText", "text": rejection}]
                success, payload = False, None
            else:
                result = await mcp.call_tool(name, args)
                body, success = result_text(result), not result.is_error
                payload = result.model_dump(by_alias=True, mode="json", exclude_none=True)
            audit("tool", phase=phase, case=case, ordinal=call_count, tool=name, model_args=original, actual_args=args,
                result=payload, rejection=rejection, ms=round(1000*(time.monotonic()-before), 1))
            await c.send({"id": msg["id"], "result": {"success": success, "contentItems": body}})
        elif method == "item/completed":
            item = p["item"]
            if item["type"] == "agentMessage":
                answer.append(item["text"])
            elif item["type"] in {"commandExecution", "webSearch", "collabAgentToolCall", "mcpToolCall", "fileChange"}:
                raise RuntimeError("Unexpected non-gateway capability used")
        elif method in {"model/rerouted", "turn/modelRerouted"}:
            raise RuntimeError("Provider attempted to reroute the model")
        elif method == "thread/tokenUsage/updated":
            usage = p["tokenUsage"]
        elif method == "turn/completed":
            status = p["turn"]["status"]
            audit("turn", phase=phase, case=case, answers=answer, usage=usage, calls=call_count,
                status=status, ms=round(1000*(time.monotonic()-start), 1))
            if status != "completed":
                raise RuntimeError("Model turn did not complete")
            return usage
        elif "id" in msg and method:
            raise RuntimeError(f"Unexpected client callback: {method}")

async def phase_run(gate, endpoint, phase, token, items):
    async with (
        lab.local_http_client(token=token, timeout=60) as http,
        lab.streamable_http_client(lab.local_mcp_url(endpoint), http_client=http) as streams,
        lab.ClientSession(streams[0], streams[1]) as mcp,
        isolated(gate) as c,
    ):
        initialized = await mcp.initialize()
        allowlist = WRITE if phase == "ingestion" else READ
        listing = await mcp.list_tools()
        tools = [tool_spec(t) for t in listing.tools if t.name in allowlist and
            (phase == "ingestion" or (t.annotations and t.annotations.read_only_hint))]
        selected = {t["name"] for t in tools}
        if phase == "answer":
            denied = await mcp.call_tool("begin_knowledge_flush", {"idempotency_key":"kv213-negative-control", "declared_parts":1, "declared_items":1})
            audit("readonly-control", denied=denied.is_error, body=result_text(denied))
            if not denied.is_error or "scope" not in str(result_text(denied)).lower():
                raise RuntimeError("Read-only MCP credential was not verified")
        instructions = (initialized.instructions or "") if phase == "ingestion" else ANSWER
        if not instructions:
            raise RuntimeError("Missing server ingestion instructions")
        audit("instructions", phase=phase, base=BASE, developer=instructions, tools=tools)
        result = await c.response(await c.request("thread/start", {
            "cwd": "/work", "model": MODEL, "sandbox": "read-only", "approvalPolicy": "never",
            "ephemeral": True, "environments": [], "baseInstructions": BASE,
            "developerInstructions": instructions, "dynamicTools": tools,
        }))
        if result.get("model") != MODEL:
            raise RuntimeError(f"Requested model changed: {result.get('model')}")
        thread = result["thread"]["id"]
        audit("session", phase=phase, model=result["model"], effort=EFFORT)
        for item in items:
            case = item["id"]
            prompt = (INGESTION + "\n\n" + "\n".join(f"{speaker}: {text}" for speaker, text in item["turns"]) + "\n\nflush knowledge to my MCP"
                      if phase == "ingestion" else item["text"])
            usage = await asyncio.wait_for(one_turn(c, mcp, phase, case, thread, selected, prompt), TURN_SECONDS)
            if not usage:
                raise RuntimeError("Missing token usage")
            if (usage["total"]["outputTokens"] >= SESSION_OUTPUT_CAP
                or usage["total"]["inputTokens"] >= SESSION_INPUT_CAP):
                raise RuntimeError("Session output token budget exhausted")

def state(url):
    engine = lab.create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(lab.text("SET TRANSACTION READ ONLY"))
            rows = conn.execute(lab.text("SELECT to_jsonb(a) - 'embedding' - 'search_vector' FROM assertions a ORDER BY id")).scalars().all()
            sources = conn.execute(lab.text("SELECT to_jsonb(s) FROM assertion_sources s")).scalars().all()
            return {"assertions": list(rows), "sources": list(sources)}
    finally:
        engine.dispose()

def trace_candidates():
    search_file = PRODUCT / "src/knowledge_vault/services/search.py"
    lines = search_file.read_text().splitlines()
    capture_line = next(i for i, line in enumerate(lines, 1) if line.strip() == "text_ids = [row.id for row, _ in text_rows]")
    def local(frame, event, arg):
        if event == "line" and frame.f_lineno == capture_line:
            current = frame.f_locals
            audit("candidates", limit=current["limit"], candidate_limit=current["candidate_limit"],
                text_stage=current["text_stage"], text=[r.id for r, _ in current["text_rows"]],
                vector=[r.id for r, _ in current["vector_rows"]], degraded=current["degraded"])
        return local
    def select(frame, event, arg):
        return local if event == "call" and frame.f_code.co_filename == str(search_file) and frame.f_code.co_name == "search" else None
    return select

async def run(gate):
    pre = lab.check_host()
    lab.check_semantic_capacity(pre)
    manifest = MODEL_PATH.with_suffix(".json")
    if json.loads(manifest.read_text()) != json.loads((PRODUCT / "scripts/ci/fixtures/arm64-real-model.json").read_text()):
        raise RuntimeError("Independent manifest differs from the checked-in manifest")
    provenance = lab.verify_snapshot(MODEL_PATH, manifest)
    with lab.offline_environment(ROOT / "model-cache"), lab.disposable_postgres(output=ROOT / "lab") as (url, owner, _, __):
        lab.migrate(url)
        lab.reset_and_verify(url)
        settings, write_token = lab.credentials(url, MODEL_PATH)
        read_token = secrets.token_urlsafe(48)
        tokens = json.loads(settings.bootstrap_tokens)
        tokens.append({"principal_id": "stage-e-read", "sha256": hmac.new(settings.token_pepper.encode(), read_token.encode(), hashlib.sha256).hexdigest(),
                       "scopes": ["knowledge:read"]})
        settings = settings.model_copy(update={"bootstrap_tokens": json.dumps(tokens)})
        provider = lab.SentenceTransformerProvider(str(MODEL_PATH), lab.DIMENSIONS, allow_download=False, retry_after_seconds=0)
        await provider.embed(["offline model readiness probe"])
        async with lab.serve(settings, provider) as (endpoint, container):
            worker = lab.EmbeddingWorker(container.database.sessions, settings, provider, worker_id=f"stage-e-{owner}")
            write("environment.json", {"cluster": lab.database_versions(url), "product": lab.server_commit(),
                "postgres_image": lab.IMAGE, "embedding_identity": settings.embedding_identity,
                "snapshot": provenance, "uv_lock_sha256": hashlib.sha256((PRODUCT/"uv.lock").read_bytes()).hexdigest()})
            data = FROZEN / "scripts/client213"
            await phase_run(gate, endpoint, "ingestion", write_token, json.loads((data / "ingestion/conversations.json").read_text()))
            before = state(url)
            for _ in range(120):
                await worker.process_once()
                try:
                    ready = lab.require_complete_index(url, len(before["assertions"]), settings.embedding_identity)
                    break
                except RuntimeError:
                    await asyncio.sleep(0.5)
            else:
                raise RuntimeError("Embedding worker did not drain before deadline")
            write("ready.json", ready)
            write("persisted.json", state(url))
            sys.settrace(trace_candidates())
            try:
                await phase_run(gate, endpoint, "answer", read_token, json.loads((data / "answer/questions.json").read_text()))
            finally:
                sys.settrace(None)

async def main():
    if not sys.argv[1:] and (ROOT / "lab").exists():
        raise RuntimeError("This capture directory has already been used")
    gate = ROOT / "gateway"
    gate.mkdir(mode=0o700, exist_ok=True)
    socket_path = gate / "model.sock"
    if socket_path.exists():
        socket_path.unlink()
    async with await asyncio.start_unix_server(tunnel, path=socket_path):
        if sys.argv[1:] == ["--probe"]:
            async with isolated(gate) as client:
                models = await asyncio.wait_for(client.response(await client.request("model/list", {"limit":100})), 30)
                assert any(m["model"] == MODEL for m in models["data"]), "Pinned model unavailable"
                print("Isolated model-list preflight passed", MODEL)
        else:
            with lab.operator_signals(stop := asyncio.Event()):
                task = asyncio.create_task(run(gate))
                interrupt = asyncio.create_task(stop.wait())
                finished, _ = await asyncio.wait([task, interrupt], return_when=asyncio.FIRST_COMPLETED)
                if interrupt in finished:
                    task.cancel()
                else:
                    interrupt.cancel()
                await task
    socket_path.unlink(missing_ok=True)

if __name__ == "__main__":
    asyncio.run(main())
