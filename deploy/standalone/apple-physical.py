#!/usr/bin/env python3
"""Execute disposable physical Apple fixtures and retain sanitized failure evidence.

No images or models are downloaded. Both engines must be provisioned and enrolled
already. Physical access and VM restart require separate operator authorization.
Receipt integrity never replaces independent review of actual physical execution.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import runpy
import secrets
import shlex
import signal
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ORCH = runpy.run_path(str(PACKAGE / "apple-orchestrate.py"))
require = ORCH["require"]
COMMANDS = []


class Client:
    def __init__(self, directory, port):
        require(
            type(port) is int and 1024 <= port <= 65535, "Expected an unprivileged local TLS port"
        )
        private = ORCH["BOUNDARY"]["private_path"]
        token = private(directory / "device-token")
        require(token.stat().st_size <= 8192, "Private device token exceeds limit")
        self.token = token.read_text().strip()
        context = ssl.create_default_context(cafile=str(private(directory / "tls-cert.pem")))
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
        )
        self.url = f"https://localhost:{port}"
        self.session = None
        self.sequence = 0

    def request(self, path, body=None, headers=None, *, auth=True):
        selected = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if auth:
            selected["Authorization"] = "Bearer " + self.token
        if self.session:
            selected["Mcp-Session-Id"] = self.session
            selected["MCP-Protocol-Version"] = "2025-03-26"
        selected.update(headers or {})
        request = urllib.request.Request(  # noqa: S310 - fixed authenticated localhost HTTPS URL
            self.url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=selected,
        )
        try:
            response = self.opener.open(request, timeout=180)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            raw = response.read(8 * 1024 * 1024 + 1)
            require(len(raw) <= 8 * 1024 * 1024, "TLS response exceeds limit")
            if response.headers.get("Mcp-Session-Id"):
                self.session = response.headers["Mcp-Session-Id"]
            if "text/event-stream" in response.headers.get("Content-Type", ""):
                rows = [
                    json.loads(line[5:].strip())
                    for line in raw.decode().splitlines()
                    if line.startswith("data:")
                ]
                require(len(rows) == 1, "Unexpected MCP stream response")
                document = rows[0]
            else:
                document = (
                    json.loads(raw)
                    if raw and "application/json" in response.headers.get("Content-Type", "")
                    else None
                )
            return response.status, document

    def rpc(self, method, params):
        self.sequence += 1
        status, response = self.request(
            "/mcp", {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params}
        )
        require(
            status == 200
            and isinstance(response, dict)
            and response.get("id") == self.sequence
            and "error" not in response,
            "Authenticated MCP protocol failed",
        )
        return response["result"]

    def initialize(self):
        self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "kv-apple-physical", "version": "1"},
            },
        )
        status, _ = self.request("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        require(status in {200, 202, 204}, "MCP initialized notification failed")
        tools = self.rpc("tools/list", {})
        require(
            any(row["name"] == "search_knowledge" for row in tools["tools"]),
            "Knowledge tools unavailable",
        )

    def tool(self, name, arguments, *, denied=False):
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        require(bool(result.get("isError")) is denied, "Unexpected MCP tool outcome")
        if not denied:
            require(
                isinstance(result.get("structuredContent"), dict), "Missing MCP structured result"
            )
            return result["structuredContent"]
        return None


def client_contract(directory, port, *, assertion=None, model=False):
    client = Client(directory, port)
    for path in ("/metrics", "/health/ready"):
        status, _ = client.request(path)
        require(status == 404, "Gateway exposed an internal endpoint")
    status, _ = client.request("/api/v1/statistics", auth=False)
    require(status == 401, "Anonymous request was accepted")
    status, _ = client.request(
        "/api/v1/statistics", headers={"Authorization": "Bearer invalid-fixture"}
    )
    require(status == 401, "Invalid bearer credential was accepted")
    status, _ = client.request("/api/v1/statistics", headers={"Host": "evil.example"})
    require(status == 400, "Host boundary was bypassed")
    status, _ = client.request("/mcp", {}, headers={"Origin": "https://evil.example"})
    require(status == 403, "Origin boundary was bypassed")
    client.initialize()
    client.tool(
        "forget_knowledge",
        {"assertion_ids": ["00000000-0000-0000-0000-000000000001"], "dry_run": True},
        denied=True,
    )
    fixture = assertion if isinstance(assertion, dict) else None
    if fixture is not None:
        assertion = fixture["assertion"]
    if assertion is None:
        identifier = secrets.token_hex(16)
        artifact = client.tool(
            "begin_knowledge_artifact",
            {
                "idempotency_key": "apple-artifact-" + identifier,
                "filename": "fixture.csv",
                "media_type": "text/csv",
                "declared_chunks": 2,
            },
        )["artifact_id"]
        for number, text in enumerate(("name,value\n", "keyboard,fixture\n"), 1):
            client.tool(
                "append_knowledge_artifact",
                {"artifact_id": artifact, "chunk_number": number, "text": text},
            )
        client.tool("commit_knowledge_artifact", {"artifact_id": artifact})
        batch = client.tool(
            "begin_knowledge_flush",
            {"idempotency_key": "apple-" + identifier, "declared_parts": 1, "declared_items": 1},
        )
        client.tool(
            "append_knowledge",
            {
                "batch_id": batch["batch_id"],
                "part_number": 1,
                "assertions": [
                    {
                        "content": f"The disposable Apple fixture {identifier} uses a keyboard.",
                        "kind": "configuration",
                        "origin": "user",
                        "topics": ["keyboard"],
                        "artifact_ids": [artifact],
                        "sources": [
                            {
                                "url": "https://example.org/apple-fixture",
                                "title": "Synthetic source",
                            }
                        ],
                    }
                ],
            },
        )
        committed = client.tool("commit_knowledge_flush", {"batch_id": batch["batch_id"]})
        assertion = committed["assertion_ids"][0]
        correction = {
            "content": f"The disposable Apple fixture {identifier} uses a wireless keyboard.",
            "kind": "configuration",
            "origin": "user",
            "topics": ["keyboard"],
            "artifact_ids": [artifact],
            "supersedes_id": assertion,
        }
        key = "apple-correction-" + identifier
        corrected = client.tool(
            "correct_knowledge", {"idempotency_key": key, "correction": correction}
        )
        fixture = {
            "original": assertion,
            "assertion": corrected["assertion_ids"][0],
            "artifact": artifact,
            "correction": correction,
            "correction_key": key,
        }
        assertion = fixture["assertion"]
    if fixture is not None:
        original = client.tool("get_knowledge", {"assertion_id": fixture["original"]})
        require(
            original["status"] == "superseded"
            and original["sources"][0]["title"] == "Synthetic source",
            "Supersession/source history was not preserved",
        )
        artifact = client.tool(
            "get_knowledge_artifact", {"artifact_id": fixture["artifact"], "limit": 100}
        )
        require(
            artifact["content"] == "name,value\nkeyboard,fixture\n"
            and artifact["untrusted_data"] is True,
            "Artifact bytes were not preserved",
        )
        replay = client.tool(
            "correct_knowledge",
            {"idempotency_key": fixture["correction_key"], "correction": fixture["correction"]},
        )
        require(
            replay["assertion_ids"] == [assertion],
            "Correction receipt HMAC retry was not preserved",
        )
    fetched = client.tool("get_knowledge", {"assertion_id": assertion})
    require(fetched["id"] == assertion, "Persisted fixture is missing")
    if model:
        deadline = time.monotonic() + 300
        while fetched["embedding_state"] != "ready":
            require(time.monotonic() < deadline, "Offline embedding did not complete")
            time.sleep(2)
            fetched = client.tool("get_knowledge", {"assertion_id": assertion})

        def search(_):
            peer = Client(directory, port)
            peer.initialize()
            result = peer.tool("search_knowledge", {"query": "keyboard", "limit": 5})
            require(
                any(row["assertion"]["id"] == assertion for row in result["results"]),
                "Concurrent offline search missed persisted fixture",
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(search, range(2)))
    return fixture or assertion


def run(argv, *, timeout=2100):
    try:
        result = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        raise ORCH["Refused"]("Physical operation unavailable or timed out") from None
    COMMANDS.append(
        {
            "argv": argv,
            "exit_code": result.returncode,
            "stdout_sha256": hashlib.sha256(result.stdout).hexdigest(),
            "stderr_sha256": hashlib.sha256(result.stderr).hexdigest(),
        }
    )
    require(result.returncode == 0, "Physical operation failed; private fixture retained")
    require(len(result.stdout) <= 1024 * 1024, "Physical command output exceeds limit")
    return result.stdout


class Evidence:
    def __init__(self, path):
        path.mkdir(mode=0o700)
        self.path = path
        self.steps = []

    def step(self, name, action):
        started = time.time()
        try:
            result = action()
        except Exception as error:
            self.steps.append(
                {
                    "name": name,
                    "status": "FAILED",
                    "error_type": type(error).__name__,
                    "started": started,
                    "finished": time.time(),
                }
            )
            ORCH["save"](
                self.path / "execution.json",
                {"steps": self.steps, "commands": COMMANDS, "runtime_acceptance": "NOT ACCEPTED"},
            )
            raise
        self.steps.append(
            {"name": name, "status": "PASSED", "started": started, "finished": time.time()}
        )
        if name.endswith("lan-denial"):
            self.steps[-1]["observations"] = result
        ORCH["save"](
            self.path / "execution.json",
            {
                "steps": self.steps,
                "commands": COMMANDS,
                "runtime_acceptance": "PENDING INDEPENDENT REVIEW",
            },
        )
        return result


def interrupt_desktop(state, phase, configuration):
    """Fault injection is confined to the acceptance process, never product flags."""
    implementation = runpy.run_path(str(PACKAGE / "apple-desktop.py"))
    with ORCH["locked"](state):
        session = ORCH["Session"](
            state, ORCH["BOUNDARY"]["DockerDesktop"]("desktop-linux"), execute=True
        )
        session.load()
        cls, _ = implementation["adapter_class"](session)
        instance = cls(
            state / "instance", json.loads((state / "instance/config.json").read_bytes())
        )
        original = instance.phase

        def killed(name, **metadata):
            original(name, **metadata)
            if name == phase:
                os.kill(os.getpid(), signal.SIGKILL)

        instance.phase = killed
        if phase == "credentials-selected":
            instance.rotate(retire_previous=True)
        elif phase == "starting-gateway":
            instance.upgrade(
                configuration["app-image"],
                Path(configuration["repository"]),
                Path(configuration["password-file"]),
            )
        else:
            raise ORCH["Refused"]("Unknown physical interruption boundary")
    raise ORCH["Refused"]("Physical interruption boundary was not reached")


def kill_desktop(state, phase, configuration):
    program = (
        "import json,runpy,sys; from pathlib import Path; "
        "runpy.run_path(sys.argv[1])['interrupt_desktop']("
        "Path(sys.argv[2]),sys.argv[3],json.loads(sys.argv[4]))"
    )
    result = subprocess.run(  # noqa: S603 - fixed Python fault harness, no shell
        [
            sys.executable,
            "-c",
            program,
            str(PACKAGE / "apple-physical.py"),
            str(state),
            phase,
            json.dumps(configuration),
        ],
        capture_output=True,
        timeout=2100,
        check=False,
    )
    require(
        result.returncode == -signal.SIGKILL, "Required physical fault boundary was not reached"
    )


def failed_desktop_upgrade(state, configuration):
    """Prove an acknowledged pre-quiesce write survives fresh-target failure recovery."""
    implementation = runpy.run_path(str(PACKAGE / "apple-desktop.py"))
    with ORCH["locked"](state):
        session = ORCH["Session"](
            state, ORCH["BOUNDARY"]["DockerDesktop"]("desktop-linux"), execute=True
        )
        session.load()
        cls, _ = implementation["adapter_class"](session)
        instance = cls(
            state / "instance", json.loads((state / "instance/config.json").read_bytes())
        )
        quiesce, compose = instance.quiesce, instance.compose
        acknowledged = []

        def late_write():
            acknowledged.append(
                client_contract(instance.secret_dir, configuration["port"], model=True)
            )
            quiesce()

        def fail_migration(*args, **kwargs):
            if args[-1:] == ("migrate",):
                raise implementation["NATIVE"]["Failed"](
                    "Injected physical fixture migration failure"
                )
            return compose(*args, **kwargs)

        instance.quiesce = late_write
        instance.compose = fail_migration
        try:
            instance.upgrade(
                configuration["app-image"],
                Path(configuration["repository"]),
                Path(configuration["password-file"]),
            )
        except implementation["NATIVE"]["Failed"]:
            require(
                len(acknowledged) == 1
                and instance.config["state"] == "upgrade-failed"
                and instance.config["operation"].get("migration_started")
                and not instance.config["operation"].get("migration_completed"),
                "Required pre-migration failure boundary was not reached",
            )
            return {"snapshot": instance.config["pre_upgrade_snapshot"], "fixture": acknowledged[0]}
    raise ORCH["Refused"]("Required failed-upgrade physical boundary was not reached")


def fault_machine(config, mode):
    """Inject a fault into only the selected allocation's native guest process."""
    require(mode in {"retirement", "forward-upgrade", "failed-upgrade"}, "Unknown Machine fault")
    state = Path(config["state"])
    with ORCH["locked"](state):
        adapter = ORCH["BOUNDARY"]["PodmanMachine"](config["selection"], config["connection"])
        session = ORCH["Session"](state, adapter, execute=True)
        session.load()
        root = Path(session.guest_home) / ".knowledge-vault-apple" / session.record["allocation"]
        program = """import runpy,sys,os,signal,json
from pathlib import Path
root=Path(sys.argv[1]); mode=sys.argv[2]
native=runpy.run_path(str(root/'source/deploy/standalone/docker.py'))
cls=native['Instance']; phase=cls.phase; compose=cls.compose
def injected(self,name,**metadata):
    phase(self,name,**metadata)
    retirement=mode=='retirement' and name=='credentials-selected'
    forward=mode=='forward-upgrade' and name=='starting-gateway'
    if retirement or forward:
        os.kill(os.getpid(),signal.SIGKILL)
def failed(self,*args,**kwargs):
    if mode=='failed-upgrade' and args[-1:]==('migrate',):
        raise native['Failed']('Injected physical fixture migration failure')
    return compose(self,*args,**kwargs)
cls.phase=injected; cls.compose=failed
args=['docker.py','--state',str(root/'instance')]
if mode=='retirement':
    args+=['rotate-token','--retire-previous']
else:
    args+=['upgrade','--app-image',sys.argv[3],'--repository',str(root/'repository'),'--password-file',str(root/'repository-password')]
sys.argv=args
raise SystemExit(native['main']())
"""
        session.fence()
        result = subprocess.run(  # noqa: S603 - fixed selected-Machine fault script, no host shell
            [  # noqa: S607 - same explicitly selected operator Podman CLI as enrolled preflight
                "podman",
                "machine",
                "ssh",
                config["selection"],
                "python3 -c "
                + shlex.quote(program)
                + " "
                + shlex.join([str(root), mode, config["app-image"]]),
            ],
            capture_output=True,
            timeout=2100,
            check=False,
        )
        require(result.returncode != 0, "Required native guest fault was not reached")
        session.fence()
        observation = (
            "import json,sys; from pathlib import Path; "
            "v=json.loads(Path(sys.argv[1]).read_bytes()); "
            "print(json.dumps({k:v.get(k) for k in ['state','operation','pre_upgrade_snapshot']}))"
        )
        native = json.loads(
            session.effect(
                [
                    "podman",
                    "machine",
                    "ssh",
                    config["selection"],
                    "python3 -c "
                    + shlex.quote(observation)
                    + " "
                    + shlex.quote(str(root / "instance/config.json")),
                ]
            )
        )
        phase = {
            "retirement": "credentials-selected",
            "forward-upgrade": "starting-gateway",
            "failed-upgrade": "migrating",
        }[mode]
        require(
            native["operation"]["phase"] == phase and native["state"] not in {"ready", "restored"},
            "Guest did not reach exact injected fault boundary",
        )
        if mode == "forward-upgrade":
            require(
                native["operation"].get("migration_completed") is True,
                "Forward recovery requires durable migration success",
            )
        if mode == "failed-upgrade":
            require(
                native["operation"].get("migration_started") is True
                and not native["operation"].get("migration_completed")
                and ORCH["HEX"].fullmatch(native["pre_upgrade_snapshot"]),
                "Fresh restore requires exact pre-migration failure snapshot",
            )
        return {"snapshot": native["pre_upgrade_snapshot"], "phase": phase}


def prepare(config, engine, source, *, state=None):
    state = Path(state or config["state"])
    require(not state.exists(), "Physical acceptance requires fresh fixture state")
    state.mkdir(mode=0o700)
    selectors = ["--engine", engine, "--selection", config.get("selection", "desktop-linux")]
    if engine == "podman-machine":
        selectors += ["--connection", config["connection"]]
    run([sys.executable, str(PACKAGE / "apple.py"), *selectors, "--state", str(state), "--enroll"])
    staging = [
        sys.executable,
        str(PACKAGE / "apple-orchestrate.py"),
        *selectors,
        "--state",
        str(state),
        "--execute",
        "stage-source",
        str(PACKAGE.parents[1]),
        source,
    ]
    if config.get("source-manifest-sha256"):
        staging += ["--source-manifest-sha256", config["source-manifest-sha256"]]
    run(staging)
    record = json.loads(
        ORCH["BOUNDARY"]["private_path"](state / "apple-operation.json").read_bytes()
    )
    require(
        record["source"] == source
        and record["files"].get("deploy/standalone/apple-physical.py")
        == hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "Physical runner bytes differ from staged exact source",
    )
    return state


def runtime_contract(config, engine):
    state = Path(config["state"])
    adapter = (
        ORCH["BOUNDARY"]["DockerDesktop"]("desktop-linux")
        if engine == "docker-desktop"
        else ORCH["BOUNDARY"]["PodmanMachine"](config["selection"], config["connection"])
    )
    with ORCH["locked"](state):
        session = ORCH["Session"](state, adapter, execute=True)
        session.load()
        if engine == "docker-desktop":
            native = json.loads((state / "instance/config.json").read_bytes())
            prefix = ["docker", "--context", "desktop-linux"]
        else:
            guest = (
                Path(session.guest_home)
                / ".knowledge-vault-apple"
                / session.record["allocation"]
                / "instance/config.json"
            )
            program = (
                "import json,os,stat,sys; p=sys.argv[1]; "
                "fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW); s=os.fstat(fd); "
                "assert stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and "
                "s.st_nlink==1 and s.st_mode&0o077==0 and s.st_size<1048576; "
                "v=json.loads(os.read(fd,1048576)); os.close(fd); "
                "print(json.dumps({k:v.get(k) for k in "
                "['project','model_manifest_sha256','app_image','port']}))"
            )
            native = json.loads(
                session.effect(
                    [
                        "podman",
                        "machine",
                        "ssh",
                        config["selection"],
                        "python3 -c " + shlex.quote(program) + " " + shlex.quote(str(guest)),
                    ]
                )
            )
            prefix = ["podman", "--connection", config["connection"]]
        require(
            isinstance(native["project"], str)
            and native["project"].startswith("kv")
            and all(c.isalnum() for c in native["project"]),
            "Invalid native project",
        )
        addresses = {}
        for service, uid, secret in (
            ("api", 10001, "database-url"),
            ("worker", 10001, "token-pepper"),
            ("db", 999, "postgres-password"),
            ("gateway", 101, "tls-key.pem"),
        ):
            identifier = (
                session.effect(
                    [
                        *prefix,
                        "ps",
                        "-q",
                        "--no-trunc",
                        "--filter",
                        "label=com.docker.compose.project=" + native["project"],
                        "--filter",
                        "label=com.docker.compose.service=" + service,
                    ]
                )
                .decode()
                .strip()
            )
            require(ORCH["HEX"].fullmatch(identifier), "Expected one exact native service")
            info = json.loads(session.effect([*prefix, "container", "inspect", identifier]))[0]
            require(
                info["State"]["Status"] == "running" and info["RestartCount"] == 0,
                "Service stopped or automatically restarted",
            )
            runtime = info["HostConfig"]
            require(
                runtime["ReadonlyRootfs"] is True
                and {str(v).upper() for v in runtime["CapDrop"]} >= {"ALL"}
                and not any("unconfined" in v for v in runtime["SecurityOpt"]),
                "Native runtime security differs",
            )
            status = session.effect([*prefix, "exec", identifier, "cat", "/proc/1/status"]).decode()
            fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
            require(
                fields.get("NoNewPrivs", "").strip() == "1"
                and fields.get("Seccomp", "").strip() == "2"
                and int(fields.get("CapEff", "1").strip(), 16) == 0,
                "Actual service kernel enforcement differs",
            )
            observed = (
                session.effect(
                    [
                        *prefix,
                        "exec",
                        identifier,
                        "stat",
                        "-c",
                        "%u:%g:%a",
                        "/run/kv-secrets/" + secret,
                    ]
                )
                .decode()
                .strip()
            )
            require(observed == f"{uid}:{uid}:600", "Private numeric service credential differs")
            for name, maximum in (("memory.max", 3 * 1024**3), ("pids.max", 128)):
                value = session.effect(
                    [*prefix, "exec", identifier, "cat", "/sys/fs/cgroup/" + name]
                ).strip()
                require(
                    value.isdigit() and 0 < int(value) <= maximum, "Native cgroup bound differs"
                )
            require(
                any(
                    m["Destination"] == "/run/kv-secrets" and m["RW"] is False
                    for m in info["Mounts"]
                ),
                "Credentials are not read-only",
            )
            if service in {"api", "db"}:
                require(not runtime["PortBindings"], "Internal service port was published")
                candidates = [
                    v["IPAddress"]
                    for v in info["NetworkSettings"]["Networks"].values()
                    if v.get("IPAddress")
                ]
                require(len(candidates) == 1, "Expected one internal service network")
                addresses[service] = candidates[0]
            if service in {"api", "worker"}:
                digest = native["model_manifest_sha256"]
                require(digest == config["model-manifest-sha256"], "Guest model identity differs")
                expected = {"/model-manifest.json", "/models/" + digest}
                require(
                    {
                        m["Destination"]
                        for m in info["Mounts"]
                        if m["Destination"] in expected and m["RW"] is False
                    }
                    == expected,
                    "Guest model mounts are not read-only",
                )
                session.effect(
                    [
                        *prefix,
                        "exec",
                        identifier,
                        "python",
                        "-c",
                        "from pathlib import Path; import sys; "
                        "from knowledge_vault.embeddings.manifest import verify_model_manifest; "
                        "verify_model_manifest(Path(sys.argv[1]),Path('/model-manifest.json'),"
                        "expected_digest=sys.argv[2],dimensions=384)",
                        "/models/" + digest,
                        digest,
                    ],
                    timeout=600,
                )
        probe = """import socket,sys
for host,port in ((sys.argv[1],8000),(sys.argv[2],5432)):
    try:
        connection=socket.create_connection((host,port),timeout=3)
    except OSError:
        continue
    connection.close()
    raise SystemExit(1)
"""
        session.effect(
            [
                *prefix,
                "run",
                "--rm",
                "--pull=never",
                "--network=bridge",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--pids-limit=16",
                "--memory=128m",
                "--entrypoint",
                "python",
                native["app_image"],
                "-c",
                probe,
                addresses["api"],
                addresses["db"],
            ]
        )
        # Read API diagnostics only after authenticated client execution; never relay them.
        api = (
            session.effect(
                [
                    *prefix,
                    "ps",
                    "-q",
                    "--no-trunc",
                    "--filter",
                    "label=com.docker.compose.project=" + native["project"],
                    "--filter",
                    "label=com.docker.compose.service=api",
                ]
            )
            .decode()
            .strip()
        )
        session.effect([*prefix, "logs", "--tail", "100", api])
    return {"kernel": True, "model_bytes": True, "unrelated_bridge_denied": True}


def desktop_fixture(config, evidence, *, source, peer, addresses):
    evidence.step("desktop-enroll-exact-source", lambda: prepare(config, "docker-desktop", source))
    state = Path(config["state"])
    command = [
        sys.executable,
        str(PACKAGE / "apple-desktop.py"),
        "--state",
        str(state),
        "--execute",
    ]
    images = [
        argument
        for name in ("app-image", "backup-image", "gateway-image", "helper-image")
        for argument in ("--" + name, config[name])
    ]
    model = [
        argument
        for name in ("model-dir", "model-manifest", "model-manifest-sha256")
        for argument in ("--" + name, config[name])
    ]

    def control(*args):
        return run([*command, *map(str, args)])

    evidence.step(
        "desktop-init-full-offline",
        lambda: control("init", *images, *model, "--port", config["port"]),
    )
    evidence.step("desktop-start-kernel-model-tls", lambda: control("start"))

    def credentials():
        native = json.loads((state / "instance/config.json").read_bytes())
        return state / "instance/credentials" / native["credential_generation"]

    assertion = evidence.step(
        "desktop-auth-mcp-concurrent-model",
        lambda: client_contract(credentials(), config["port"], model=True),
    )
    evidence.step(
        "desktop-guest-security-model-network", lambda: runtime_contract(config, "docker-desktop")
    )

    def verify():
        return client_contract(credentials(), config["port"], assertion=assertion, model=True)

    evidence.step("desktop-recreate", lambda: control("recreate"))
    evidence.step("desktop-recreate-persistence", verify)
    original_token = Client(credentials(), config["port"]).token
    evidence.step("desktop-token-overlap", lambda: control("rotate-token"))
    evidence.step(
        "desktop-overlapping-token-still-accepted",
        lambda: token_status(credentials(), config["port"], original_token, 200),
    )
    evidence.step(
        "desktop-token-retirement-interrupted",
        lambda: kill_desktop(state, "credentials-selected", config),
    )
    evidence.step("desktop-token-retirement-recovery", lambda: control("recover"))
    evidence.step(
        "desktop-retired-token-refused",
        lambda: token_status(credentials(), config["port"], original_token, 401),
    )
    evidence.step("desktop-rotation-persistence", verify)
    repository = Path(config["repository"])
    password = Path(config["password-file"])
    snapshot_raw = evidence.step(
        "desktop-encrypted-backup-check",
        lambda: control(
            "backup", "--init-repository", "--repository", repository, "--password-file", password
        ),
    )
    snapshot = json.loads(snapshot_raw)["snapshot"]
    evidence.step(
        "desktop-upgrade",
        lambda: control(
            "upgrade",
            "--app-image",
            config["app-image"],
            "--repository",
            repository,
            "--password-file",
            password,
        ),
    )
    evidence.step("desktop-upgrade-persistence", verify)
    evidence.step(
        "desktop-upgrade-post-migration-interrupted",
        lambda: kill_desktop(state, "starting-gateway", config),
    )
    evidence.step(
        "desktop-upgrade-forward-recovery",
        lambda: control("recover", "--repository", repository, "--password-file", password),
    )
    evidence.step("desktop-upgrade-recovery-persistence", verify)
    evidence.step(
        "desktop-host-interface-denial", lambda: ORCH["BOUNDARY"]["host_exposure"](config["port"])
    )
    evidence.step(
        "desktop-independent-lan-denial",
        lambda: lan_denial(peer, addresses, config["port"], config["lan-control"]),
    )
    evidence.step("desktop-stop", lambda: control("stop"))
    # Docker Desktop CLI restarts the existing VM; it never creates/resets it.
    evidence.step("desktop-vm-stop", lambda: run(["docker", "desktop", "stop"], timeout=180))
    evidence.step("desktop-vm-start", lambda: run(["docker", "desktop", "start"], timeout=180))
    evidence.step("desktop-reconnect-same-binding", lambda: control("start"))
    evidence.step("desktop-restart-persistence", verify)
    evidence.step(
        "desktop-restart-security-model-network", lambda: runtime_contract(config, "docker-desktop")
    )
    failure = evidence.step(
        "desktop-acknowledged-write-migration-failure",
        lambda: failed_desktop_upgrade(state, config),
    )
    snapshot = failure["snapshot"]
    evidence.step("desktop-stop-before-fresh-restore", lambda: control("stop"))
    target = Path(str(state) + "-restore")
    evidence.step(
        "desktop-restore-enroll-exact-source",
        lambda: prepare(config, "docker-desktop", source, state=target),
    )
    restored = [
        sys.executable,
        str(PACKAGE / "apple-desktop.py"),
        "--state",
        str(target),
        "--execute",
    ]
    evidence.step(
        "desktop-fresh-encrypted-restore",
        lambda: run(
            [
                *restored,
                "restore",
                *images,
                *model,
                "--port",
                str(config["port"]),
                "--snapshot",
                snapshot,
                "--repository",
                str(repository),
                "--password-file",
                str(password),
            ]
        ),
    )
    native = json.loads((target / "instance/config.json").read_bytes())
    evidence.step(
        "desktop-fresh-restore-persistence",
        lambda: client_contract(
            target / "instance/credentials" / native["credential_generation"],
            config["port"],
            assertion=assertion,
            model=True,
        ),
    )
    evidence.step(
        "desktop-acknowledged-write-fresh-recovery",
        lambda: client_contract(
            target / "instance/credentials" / native["credential_generation"],
            config["port"],
            assertion=failure["fixture"],
            model=True,
        ),
    )
    evidence.step(
        "desktop-backup-retention-prunes",
        lambda: run(
            [
                *restored,
                "retention",
                "--repository",
                str(repository),
                "--password-file",
                str(password),
            ]
        ),
    )
    evidence.step("desktop-cleanup-restore-resources", lambda: run([*restored, "cleanup"]))
    evidence.step(
        "desktop-cleanup-restore-private-controls", lambda: run([*restored, "cleanup-host"])
    )
    evidence.step("desktop-cleanup-source-resources", lambda: control("cleanup"))
    evidence.step("desktop-cleanup-source-private-controls", lambda: control("cleanup-host"))
    return {"snapshot": snapshot, "assertion": assertion}


def machine_fixture(config, evidence, *, source, peer, addresses):
    state = Path(config["state"])
    evidence.step("machine-enroll-exact-source", lambda: prepare(config, "podman-machine", source))
    selectors = [
        "--selection",
        config["selection"],
        "--connection",
        config["connection"],
        "--state",
        str(state),
        "--execute",
    ]
    extra = [sys.executable, str(PACKAGE / "apple-machine.py"), *selectors]
    native = [
        sys.executable,
        str(PACKAGE / "apple-orchestrate.py"),
        "--engine",
        "podman-machine",
        *selectors,
        "machine-controller",
    ]
    images = [
        argument
        for name in ("app-image", "backup-image", "gateway-image")
        for argument in ("--" + name, config[name])
    ]
    model = [
        argument
        for name in ("model-dir", "model-manifest", "model-manifest-sha256")
        for argument in ("--" + name, config[name])
    ]

    def control(*args):
        return run([*native, *map(str, args)])

    evidence.step(
        "machine-stage-verified-offline-model", lambda: run([*extra, "stage-model", *model])
    )
    evidence.step(
        "machine-init-full-offline",
        lambda: control(
            "init",
            *images,
            "--port",
            config["port"],
            "--full-profile",
        ),
    )
    evidence.step("machine-start", lambda: control("start"))
    credentials = state.with_name(state.name + "-client")
    evidence.step(
        "machine-private-client-export",
        lambda: run([*extra, "credentials", "--destination", str(credentials)]),
    )
    assertion = evidence.step(
        "machine-auth-mcp-concurrent-model",
        lambda: client_contract(credentials, config["port"], model=True),
    )

    def verify():
        return client_contract(credentials, config["port"], assertion=assertion, model=True)

    evidence.step(
        "machine-guest-security-model-network", lambda: runtime_contract(config, "podman-machine")
    )
    evidence.step("machine-recreate", lambda: control("recreate"))
    evidence.step("machine-recreate-persistence", verify)
    original_token = Client(credentials, config["port"]).token
    evidence.step("machine-token-overlap", lambda: control("rotate-token"))
    credentials = state.with_name(state.name + "-overlap-client")
    evidence.step(
        "machine-overlap-client-export",
        lambda: run([*extra, "credentials", "--destination", str(credentials)]),
    )
    evidence.step(
        "machine-overlapping-token-still-accepted",
        lambda: token_status(credentials, config["port"], original_token, 200),
    )
    evidence.step(
        "machine-token-retirement-interrupted", lambda: fault_machine(config, "retirement")
    )
    evidence.step("machine-token-retirement-recovery", lambda: control("recover"))
    credentials = state.with_name(state.name + "-retired-client")
    evidence.step(
        "machine-retired-client-export",
        lambda: run([*extra, "credentials", "--destination", str(credentials)]),
    )
    evidence.step(
        "machine-retired-token-refused",
        lambda: token_status(credentials, config["port"], original_token, 401),
    )
    evidence.step("machine-rotation-persistence", verify)
    evidence.step(
        "machine-repository",
        lambda: run(
            [
                sys.executable,
                str(PACKAGE / "apple-orchestrate.py"),
                "--engine",
                "podman-machine",
                *selectors,
                "machine-repository",
                "--password-file",
                config["password-file"],
            ]
        ),
    )
    evidence.step("machine-encrypted-backup-check", lambda: control("backup", "--init-repository"))
    evidence.step("machine-upgrade", lambda: control("upgrade", "--app-image", config["app-image"]))
    evidence.step("machine-upgrade-persistence", verify)
    evidence.step(
        "machine-upgrade-post-migration-interrupted",
        lambda: fault_machine(config, "forward-upgrade"),
    )
    evidence.step("machine-upgrade-forward-recovery", lambda: control("recover"))
    evidence.step("machine-upgrade-recovery-persistence", verify)
    evidence.step("machine-vm-restart-reconnect", lambda: run([*extra, "restart"]))
    evidence.step("machine-restart-persistence", verify)
    evidence.step(
        "machine-restart-security-model-network", lambda: runtime_contract(config, "podman-machine")
    )
    evidence.step(
        "machine-host-interface-denial", lambda: ORCH["BOUNDARY"]["host_exposure"](config["port"])
    )
    evidence.step(
        "machine-independent-lan-denial",
        lambda: lan_denial(peer, addresses, config["port"], config["lan-control"]),
    )
    late = evidence.step(
        "machine-pre-quiesce-acknowledged-write",
        lambda: client_contract(credentials, config["port"], model=True),
    )
    failure = evidence.step(
        "machine-acknowledged-write-migration-failure",
        lambda: fault_machine(config, "failed-upgrade"),
    )
    snapshot = failure["snapshot"]
    exported = evidence.path / "machine-repository"
    receipt = json.loads(
        evidence.step(
            "machine-durable-repository-export",
            lambda: run([*extra, "export-repository", "--destination", str(exported)]),
        )
    )
    require(
        snapshot in receipt["snapshot_ids"], "Acknowledged-write recovery snapshot was not exported"
    )
    evidence.step(
        "machine-stopped-forwarding-refused", lambda: disconnected_forwarding(config["port"])
    )
    target = Path(str(state) + "-restore")
    evidence.step(
        "machine-restore-enroll-exact-source",
        lambda: prepare(config, "podman-machine", source, state=target),
    )
    restored = [str(target) if value == str(state) else value for value in extra]
    evidence.step("machine-restore-model", lambda: run([*restored, "stage-model", *model]))
    evidence.step(
        "machine-restore-repository-import",
        lambda: run(
            [
                *restored,
                "import-repository",
                "--export",
                str(exported),
                "--password-file",
                config["password-file"],
            ]
        ),
    )
    evidence.step(
        "machine-fresh-encrypted-restore",
        lambda: run(
            [
                *restored,
                "restore",
                *images,
                "--port",
                str(config["port"]),
                "--snapshot",
                snapshot,
                "--full-profile",
                "--model-manifest-sha256",
                config["model-manifest-sha256"],
            ]
        ),
    )
    restored_credentials = target.with_name(target.name + "-client")
    evidence.step(
        "machine-restore-client-export",
        lambda: run([*restored, "credentials", "--destination", str(restored_credentials)]),
    )
    evidence.step(
        "machine-fresh-restore-persistence",
        lambda: client_contract(
            restored_credentials, config["port"], assertion=assertion, model=True
        ),
    )
    evidence.step(
        "machine-acknowledged-write-fresh-recovery",
        lambda: client_contract(restored_credentials, config["port"], assertion=late, model=True),
    )
    evidence.step("machine-backup-retention-prunes", lambda: run([*extra, "retention"]))
    evidence.step(
        "machine-restore-security-model-network",
        lambda: runtime_contract(config | {"state": str(target)}, "podman-machine"),
    )
    evidence.step("machine-owned-restore-cleanup", lambda: run([*restored, "cleanup"]))
    evidence.step("machine-owned-source-cleanup", lambda: run([*extra, "cleanup"]))
    evidence.step(
        "machine-owned-host-client-cleanup",
        lambda: purge_clients(
            state,
            [
                state.with_name(state.name + suffix)
                for suffix in ("-client", "-overlap-client", "-retired-client")
            ]
            + [restored_credentials],
        ),
    )
    return {"snapshot": snapshot, "assertion": assertion}


def purge_clients(state, directories):
    """Remove only enrolled credential exports after recording exact inode intents."""
    private = ORCH["BOUNDARY"]["private_path"]
    journal = state / "apple-client-cleanup.json"
    if journal.exists():
        record = json.loads(private(journal).read_bytes())
    else:
        binding = json.loads(private(state / "apple-binding.json").read_bytes())["identity"]
        entries = []
        for directory in directories:
            private(directory, directory=True)
            require(directory.parent == state.parent, "Client cleanup escapes the fixture parent")
            owner = json.loads(private(directory / "owner.json").read_bytes())
            require(
                owner["action"] == "credentials"
                and owner["binding"] == binding
                and owner["options"]["destination"] == str(directory),
                "Client export ownership differs",
            )
            require(
                {p.name for p in directory.iterdir()}
                == {"owner.json", "device-token", "tls-cert.pem"},
                "Client export contains unrelated files",
            )
            for path in [
                directory / "device-token",
                directory / "tls-cert.pem",
                directory / "owner.json",
                directory,
            ]:
                info = path.lstat()
                require(
                    info.st_uid == os.getuid()
                    and info.st_mode & 0o077 == 0
                    and (
                        stat.S_ISDIR(info.st_mode)
                        or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                    ),
                    "Client cleanup requires private owned controls",
                )
                entries.append(
                    {
                        "path": str(path),
                        "device": info.st_dev,
                        "inode": info.st_ino,
                        "directory": stat.S_ISDIR(info.st_mode),
                        "phase": "pending",
                    }
                )
        record = {"binding": binding, "entries": entries}
        ORCH["save"](journal, record)
    require(
        record["binding"]
        == json.loads(private(state / "apple-binding.json").read_bytes())["identity"],
        "Client cleanup binding changed",
    )
    for entry in record["entries"]:
        if entry["phase"] == "done":
            continue
        path = Path(entry["path"])
        require(
            any(path == d or path.parent == d for d in directories),
            "Cleanup inventory escapes fixture",
        )
        try:
            info = path.lstat()
        except FileNotFoundError:
            require(entry["phase"] == "removing", "Unplanned client control disappearance")
        else:
            require(
                info.st_dev == entry["device"]
                and info.st_ino == entry["inode"]
                and info.st_uid == os.getuid()
                and not stat.S_ISLNK(info.st_mode),
                "Client control inode changed",
            )
            entry["phase"] = "removing"
            ORCH["save"](journal, record)
            path.rmdir() if entry["directory"] else path.unlink()
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        entry["phase"] = "done"
        ORCH["save"](journal, record)
    return {"private_client_controls_removed": len(record["entries"])}


def disconnected_forwarding(port):
    import socket

    try:
        connection = socket.create_connection(("127.0.0.1", port), timeout=3)
    except OSError:
        return {"forwarding_disconnected": True}
    connection.close()
    raise ORCH["Refused"]("Quiesced fixture forwarding still accepts connections")


def token_status(directory, port, token, expected):
    client = Client(directory, port)
    status, _ = client.request("/api/v1/statistics", headers={"Authorization": "Bearer " + token})
    require(status == expected, "Token rotation overlap/retirement outcome differs")
    return {"status": status}


def lan_denial(peer, targets, port, control):
    require(
        isinstance(peer, str)
        and peer
        and not peer.startswith("-")
        and all(c.isalnum() or c in "_.@-" for c in peer),
        "Use a preconfigured SSH peer alias",
    )
    require(
        isinstance(targets, list) and targets and len(targets) <= 32,
        "Supply the Mac's actual LAN addresses for the independent peer",
    )
    import ipaddress

    for target in targets:
        address = ipaddress.ip_address(target)
        require(not address.is_loopback and not address.is_unspecified, "Real LAN address required")
    actual = set()
    for line in ORCH["BOUNDARY"]["call"](["/sbin/ifconfig", "-a"]).decode().splitlines():
        fields = line.split()
        if fields and fields[0] in {"inet", "inet6"}:
            address = ipaddress.ip_address(fields[1].split("%", 1)[0])
            if not (address.is_loopback or address.is_unspecified or address.is_multicast):
                actual.add(fields[1])
    require(set(targets) <= actual, "LAN peer targets must be observed Mac interface addresses")
    require(
        isinstance(control, dict)
        and set(control) == {"host", "port"}
        and control["host"] in targets
        and type(control["port"]) is int
        and 1 <= control["port"] <= 65535,
        "A known reachable control service on this Mac is required",
    )
    program = """import socket,sys,json,platform,os
with socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=5) as control:
    observed={'control_peer':list(control.getpeername()),'peer_hostname':platform.node(),
              'peer_uid':os.getuid(),'control_local':list(control.getsockname())}
for target in sys.argv[4:]:
    try:
        connection=socket.create_connection((target,int(sys.argv[3])),timeout=3)
    except OSError:
        continue
    connection.close()
    raise SystemExit(1)
observed['refused_targets']=sys.argv[4:]
observed['refused_port']=int(sys.argv[3])
print(json.dumps(observed))
"""
    observed = json.loads(
        run(
            [
                "ssh",
                "-oBatchMode=yes",
                "-oConnectTimeout=10",
                "--",
                peer,
                "python3 -c "
                + shlex.quote(program)
                + " "
                + shlex.join([control["host"], str(control["port"]), str(port), *targets]),
            ],
            timeout=180,
        )
    )
    require(
        observed["control_peer"][0].split("%", 1)[0] == control["host"].split("%", 1)[0]
        and observed["control_peer"][1] == control["port"]
        and not ipaddress.ip_address(observed["control_local"][0].split("%", 1)[0]).is_loopback
        and observed["control_local"][0].split("%", 1)[0]
        not in {address.split("%", 1)[0] for address in actual},
        "LAN probe must originate on a separate peer and reach the intended Mac control",
    )
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("configuration", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--execute-personal-physical-host", action="store_true")
    args = parser.parse_args()
    try:
        require(args.execute_personal_physical_host, "Physical execution requires explicit opt-in")
        ORCH["BOUNDARY"]["host_guard"]()
        config = json.loads(ORCH["BOUNDARY"]["private_path"](args.configuration).read_bytes())
        require(
            set(config) - {"source-manifest-sha256"}
            == {
                "schema_version",
                "source",
                "desktop",
                "machine",
                "lan-peer",
                "lan-addresses",
                "lan-control",
            }
            and config["schema_version"] == 1
            and ORCH["SHA"].fullmatch(config["source"]),
            "Invalid physical execution configuration",
        )
        evidence = Evidence(args.evidence)
        host = {
            "macos": run(["sw_vers", "-productVersion"]).decode().strip(),
            "hardware": run(["sysctl", "-n", "hw.model"]).decode().strip(),
            "source": config["source"],
            "configuration_sha256": hashlib.sha256(args.configuration.read_bytes()).hexdigest(),
        }
        ORCH["save"](args.evidence / "host.json", host)
        desktop_fixture(
            config["desktop"]
            | {
                "lan-control": config["lan-control"],
                "source-manifest-sha256": config.get("source-manifest-sha256"),
            },
            evidence,
            source=config["source"],
            peer=config["lan-peer"],
            addresses=config["lan-addresses"],
        )
        machine_fixture(
            config["machine"]
            | {
                "lan-control": config["lan-control"],
                "source-manifest-sha256": config.get("source-manifest-sha256"),
            },
            evidence,
            source=config["source"],
            peer=config["lan-peer"],
            addresses=config["lan-addresses"],
        )
        print(
            json.dumps(
                {"execution": "COMPLETE", "runtime_acceptance": "PENDING INDEPENDENT REVIEW"}
            )
        )
    except Exception as error:
        parser.exit(
            1,
            f"Physical acceptance incomplete ({type(error).__name__}); private evidence retained\n",
        )


if __name__ == "__main__":
    main()
