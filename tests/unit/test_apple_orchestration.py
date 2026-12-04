"""Synthetic boundary execution tests; no Docker, Podman, Mac or model is accessed."""

import base64
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), ROOT / "deploy/standalone" / name
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


orch = load("apple-orchestrate.py")
guest = load("apple-guest.py")
handoff = load("apple-handoff.py")


@pytest.fixture
def private(tmp_path):
    tmp_path.chmod(0o700)
    return tmp_path


def source_record():
    return {
        "source": "a" * 40,
        "archive_sha256": "b" * 64,
        "files": {"deploy/standalone/docker.py": "c" * 64},
    }


class Desktop:
    def __init__(self):
        self.binding = {"adapter": "docker-desktop", "daemon": "fixture"}
        self.selection = "desktop-linux"

    def inspect(self, run):
        return {"binding": self.binding}


class Machine(Desktop):
    def __init__(self):
        self.binding = {
            "adapter": "podman-machine",
            "guest_uid": os.getuid(),
            "guest_gid": os.getgid(),
            "guest_engine": "podman:fixture",
        }
        self.selection = "fixture-machine"


class Runner:
    def __init__(self, adapter, home):
        self.adapter, self.home = adapter, home
        self.calls, self.volumes = [], {}
        self.interrupt = False
        self.image = "sha256:" + "d" * 64
        self.own = None
        self.clients = b""
        self.receipts = {}
        self.lose_ack = False
        self.repository_binding = None

    def __call__(self, argv, *, data=None, timeout=60):
        self.calls.append((argv, data))
        if argv[:3] == ["podman", "machine", "ssh"]:
            if data is None:
                return json.dumps(
                    {"home": str(self.home), "uid": os.getuid(), "gid": os.getgid()}
                ).encode()
            request = json.loads(data)
            if self.interrupt:
                raise TimeoutError("synthetic interruption")
            receipt = {
                "allocation": request["allocation"],
                "source": request["source"],
                "archive_sha256": request["archive_sha256"],
                "guest_uid": os.getuid(),
                "guest_gid": os.getgid(),
                "operation": request["operation"],
                "complete": True,
            }
            if request["operation"] in {"controller", "reconcile", "repository"}:
                receipt.update(
                    dispatch_id=request["dispatch_id"], native={"healthy": True, "generation": 1}
                )
                if request["operation"] == "repository":
                    self.repository_binding = "9" * 64
                if self.repository_binding is not None:
                    receipt["native"]["repository_binding"] = self.repository_binding
                if request["operation"] == "reconcile":
                    assert request["dispatch_id"] in self.receipts
                elif request.get("action") != "status":
                    self.receipts[request["dispatch_id"]] = receipt
                    if self.lose_ack:
                        self.lose_ack = False
                        raise TimeoutError("synthetic lost completion acknowledgment")
            return json.dumps(receipt).encode()
        args = argv[3:]
        if args[:2] == ["image", "inspect"]:
            return json.dumps(
                [
                    {
                        "Os": "linux",
                        "Architecture": "arm64",
                        "Id": self.image,
                        "Config": {
                            "User": "10001:10001",
                            "Entrypoint": ["python3", "/opt/apple-handoff.py"],
                            "Labels": {"io.knowledge-vault.apple-handoff": "v1"},
                        },
                    }
                ]
            ).encode()
        if args[:2] == ["volume", "ls"]:
            name = args[3][5:]
            return (name + "\n").encode() if name in self.volumes else b""
        if args[:2] == ["volume", "create"]:
            name = args[-1]
            labels = dict(
                args[i + 1].split("=", 1) for i, value in enumerate(args) if value == "--label"
            )
            self.volumes[name] = {"Name": name, "Scope": "local", "Labels": labels}
            return name.encode()
        if args[:2] == ["volume", "inspect"]:
            return json.dumps([self.volumes[args[-1]]]).encode()
        if args[:2] == ["volume", "rm"]:
            del self.volumes[args[-1]]
            return b""
        if args[0] == "ps":
            return self.clients
        if args[0] == "run":
            if self.interrupt:
                raise TimeoutError("synthetic interruption")
            request = json.loads(data)
            uid = int(args[args.index("--user") + 1].split(":")[0])
            return json.dumps(
                {
                    "allocation": request["allocation"],
                    "uid": uid,
                    "files": len(request["files"]),
                    "private": True,
                }
            ).encode()
        raise AssertionError(argv)


@pytest.fixture
def desktop(private, monkeypatch):
    monkeypatch.setitem(orch.BOUNDARY, "DockerDesktop", Desktop)
    monkeypatch.setitem(orch.BOUNDARY, "PodmanMachine", Machine)
    adapter = Desktop()
    orch.BOUNDARY["bind_state"](private, adapter.inspect(None), enroll=True)
    runner = Runner(adapter, private)
    session = orch.Session(private, adapter, execute=True, run=runner, guard=lambda: None)
    session.create(source_record())
    return session, runner


@pytest.fixture
def machine(private, monkeypatch):
    monkeypatch.setitem(orch.BOUNDARY, "DockerDesktop", Desktop)
    monkeypatch.setitem(orch.BOUNDARY, "PodmanMachine", Machine)
    adapter = Machine()
    orch.BOUNDARY["bind_state"](private, adapter.inspect(None), enroll=True)
    runner = Runner(adapter, private)
    session = orch.Session(private, adapter, execute=True, run=runner, guard=lambda: None)
    session.create(source_record())
    return session, runner


def test_explicit_opt_in_and_stable_lock_are_required(private):
    with pytest.raises(orch.Refused):
        orch.Session(private, Desktop(), execute=False)
    with orch.locked(private), pytest.raises(orch.Refused), orch.locked(private):
        raise AssertionError("second lock entered")


def test_desktop_numeric_handoff_is_explicit_private_and_nonroot(desktop):
    session, runner = desktop
    values = {name: "synthetic-marker" for names in orch.ROLE_FILES.values() for name in names}
    result = session.desktop_credentials(runner.image, values)
    assert result["credential_volumes"] == 3
    runs = [argv for argv, data in runner.calls if "run" in argv]
    assert len(runs) == 3
    for command in runs:
        assert command[:3] == ["docker", "--context", "desktop-linux"]
        assert (
            "--network=none" in command and "--read-only" in command and "--cap-drop=ALL" in command
        )
        assert "--pull=never" in command and not any("CHOWN" in item for item in command)
        assert command[command.index("--user") + 1] in {"10001:10001", "999:999", "101:101"}
        assert not any("type=bind" in item for item in command)
        assert "synthetic-marker" not in " ".join(command)
    assert session.record["phase"] == "ready"
    assert "synthetic-marker" not in session.path.read_text()
    before = len([argv for argv, _ in runner.calls if "create" in argv])
    session.desktop_credentials(runner.image, values)
    assert len([argv for argv, _ in runner.calls if "create" in argv]) == before


def test_identity_drift_refuses_next_mutation(desktop):
    session, runner = desktop
    session.adapter.binding["daemon"] = "replacement"
    with pytest.raises(orch.Refused):
        session.effect(["docker", "--context", "desktop-linux", "volume", "rm", "unrelated"])
    assert not runner.calls


def test_desktop_interrupted_volume_intent_reconciles_only_owned_resources(desktop):
    session, runner = desktop
    runner.interrupt = True
    values = {name: "synthetic-marker" for names in orch.ROLE_FILES.values() for name in names}
    with pytest.raises(TimeoutError):
        session.desktop_credentials(runner.image, values)
    assert session.record["phase"] == "interrupted"
    session.record["volumes"] = {}
    session.phase("interrupted", "desktop-credentials")
    assert session.reconcile_desktop_volumes()["owned_volumes"] == 1
    next(iter(runner.volumes.values()))["Labels"][orch.OWNER] = "someone-else"
    with pytest.raises(orch.Refused):
        session.reconcile_desktop_volumes()


def test_desktop_cleanup_checks_owner_and_consumers_without_pruning(desktop):
    session, runner = desktop
    values = {name: "synthetic-marker" for names in orch.ROLE_FILES.values() for name in names}
    session.desktop_credentials(runner.image, values)
    runner.clients = b"unrelated-container"
    with pytest.raises(orch.Refused):
        session.cleanup_desktop_volumes()
    assert len(runner.volumes) == 3
    runner.clients = b""
    assert session.cleanup_desktop_volumes() == {"owned_volumes": 0}
    assert not runner.volumes
    assert not any(
        any(word in argv for word in ("prune", "reset", "--force")) for argv, _ in runner.calls
    )


def test_machine_named_source_transfer_and_controller_are_fenced(machine):
    session, runner = machine
    raw = b"synthetic-source"
    session.record["archive_sha256"] = hashlib.sha256(raw).hexdigest()
    session.machine("stage", archive=raw)
    session.machine("controller", action="start", options={})
    effects = [(argv, json.loads(data)) for argv, data in runner.calls if data is not None]
    assert all(argv[:4] == ["podman", "machine", "ssh", "fixture-machine"] for argv, _ in effects)
    assert base64.b64decode(effects[0][1]["archive"]) == raw
    assert effects[1][1]["guest_home"] == str(runner.home)
    assert effects[1][1]["guest_engine"] == "podman:fixture"
    assert effects[1][1]["action"] == "start"
    runner.home = runner.home / "changed-home"
    with pytest.raises(orch.Refused):
        session.machine("controller", action="start", options={})


def test_machine_interruption_records_fixed_state_and_refuses_arbitrary_commands(machine):
    session, runner = machine
    session.phase("ready", "stage")
    runner.interrupt = True
    with pytest.raises(TimeoutError):
        session.machine("controller", action="stop", options={})
    assert session.record["phase"] == "interrupted"
    assert "synthetic interruption" not in session.path.read_text()
    with pytest.raises(ValueError):
        session.machine("controller", action="shell", options={})


def test_lost_ack_mutation_cannot_replay_or_be_cleared_by_status(machine):
    session, runner = machine
    session.phase("ready", "stage")
    runner.lose_ack = True
    with pytest.raises(TimeoutError):
        session.machine("controller", action="rotate-token", options={})
    dispatch = session.record["dispatch_id"]
    count = len([1 for _, data in runner.calls if data is not None])
    with pytest.raises(orch.Refused):
        session.machine("controller", action="rotate-token", options={})
    assert len([1 for _, data in runner.calls if data is not None]) == count
    assert session.machine("controller", action="status", options={})["uncertain"] is True
    assert session.record["phase"] == "interrupted" and session.record["dispatch_id"] == dispatch
    session.machine("reconcile")
    assert session.record["phase"] == "ready" and session.record["dispatch_id"] is None


def source_request(private):
    contents = {
        "deploy/standalone/docker.py": b"# synthetic controller\n",
        "deploy/standalone/podman-engine.py": b"# synthetic engine\n",
        "src/knowledge_vault/embeddings/manifest.py": b"# synthetic verifier\n",
    }
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, raw in contents.items():
            member = tarfile.TarInfo(name)
            member.mode, member.size = 0o600, len(raw)
            archive.addfile(member, io.BytesIO(raw))
    raw = output.getvalue()
    request = {
        "operation": "stage",
        "allocation": "a" * 32,
        "source": "b" * 40,
        "archive_sha256": hashlib.sha256(raw).hexdigest(),
        "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in contents.items()},
        "archive": base64.b64encode(raw).decode(),
        "uid": os.getuid(),
        "gid": os.getgid(),
        "guest_engine": "podman:fixture",
        "guest_home": str(private),
    }
    return request


@pytest.fixture
def guest_platform(monkeypatch):
    monkeypatch.setattr(guest.platform, "system", lambda: "Linux")
    monkeypatch.setattr(guest.platform, "machine", lambda: "aarch64")


def test_guest_source_stage_is_verified_durable_replay_and_refuses_drift(private, guest_platform):
    request = source_request(private)
    result = guest.execute(request, home=private)
    assert result["complete"] is True
    assert guest.execute(request, home=private) == result
    root = private / ".knowledge-vault-apple" / request["allocation"]
    assert (root / "complete.json").stat().st_mode & 0o777 == 0o600
    (root / "source/extra.py").write_text("unexpected")
    with pytest.raises(ValueError):
        guest.execute(request, home=private)


@pytest.mark.parametrize("case", ["digest", "source", "home", "traversal", "uid", "os"])
def test_guest_invalid_request_refuses_before_allocation(
    private, guest_platform, monkeypatch, case
):
    request = source_request(private)
    if case == "digest":
        request["archive_sha256"] = "f" * 64
    elif case == "source":
        request["source"] = "main"
    elif case == "home":
        request["guest_home"] = "/somewhere-else"
    elif case == "traversal":
        request["files"]["../../escape"] = "c" * 64
    elif case == "uid":
        request["uid"] += 1
    else:
        monkeypatch.setattr(guest.platform, "system", lambda: "Darwin")
    with pytest.raises(ValueError):
        guest.execute(request, home=private)
    assert not (private / ".knowledge-vault-apple" / request["allocation"]).exists()


@pytest.fixture
def native_guest(private, guest_platform, monkeypatch):
    request = source_request(private)
    guest.execute(request, home=private)
    request.update(
        operation="controller",
        dispatch_id="e" * 32,
        action="init",
        options={
            "app-image": "fixture/app@sha256:" + "c" * 64,
            "backup-image": "fixture/backup@sha256:" + "d" * 64,
            "port": 8443,
        },
    )
    monkeypatch.setattr(
        guest.runpy,
        "run_path",
        lambda _: {"podman_configuration": lambda capture: {"engine_id": "podman:fixture"}},
    )
    calls = []

    def invoke(argv, **kwargs):
        calls.append((argv, kwargs))
        root = private / ".knowledge-vault-apple" / request["allocation"] / "instance"
        root.mkdir(mode=0o700, exist_ok=True)
        config = root / "config.json"
        generation = (
            json.loads(config.read_bytes())["configuration_generation"] if config.exists() else 1
        )
        if "upgrade" in argv:
            generation += 1
        config.write_text(
            json.dumps(
                {
                    "engine": "podman",
                    "engine_id": "podman:fixture",
                    "configuration_generation": generation,
                    "state": "ready",
                    "operation": {"phase": "complete"},
                }
            )
        )
        config.chmod(0o600)
        return SimpleNamespace(returncode=0, stdout=b"must-not-be-relayed")

    root = private / ".knowledge-vault-apple" / request["allocation"]
    return request, root, calls, invoke


def test_guest_native_controller_dispatch_revalidates_unchanged_guard_and_suppresses_output(
    private, native_guest, monkeypatch
):
    request, _, calls, invoke = native_guest
    result = guest.execute(request, home=private, invoke=invoke)
    assert "must-not-be-relayed" not in json.dumps(result)
    argv, options = calls[0]
    assert argv[argv.index("--engine") + 1] == "podman"
    assert "--state" in argv and "init" in argv
    assert options["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    with pytest.raises(ValueError):
        guest.execute(request, home=private, invoke=invoke)
    assert len(calls) == 1
    request["operation"] = "reconcile"
    assert guest.execute(request, home=private, invoke=invoke)["native"]["healthy"] is True
    monkeypatch.setattr(
        guest.runpy,
        "run_path",
        lambda _: {"podman_configuration": lambda capture: {"engine_id": "podman:replacement"}},
    )
    with pytest.raises(ValueError):
        guest.execute(request, home=private, invoke=invoke)
    assert len(calls) == 1


@pytest.mark.parametrize("drift", ["generation", "unsafe-state", "dispatch", "intent-only"])
def test_guest_reconciliation_refuses_stale_or_incomplete_dispatch(private, native_guest, drift):
    request, root, calls, invoke = native_guest
    guest.execute(request, home=private, invoke=invoke)
    receipt_path = root / ("dispatch-" + request["dispatch_id"] + ".json")
    receipt = json.loads(receipt_path.read_bytes())
    config_path = root / "instance/config.json"
    config = json.loads(config_path.read_bytes())
    if drift == "generation":
        config["configuration_generation"] += 1
    elif drift == "unsafe-state":
        config["state"] = "rotation-failed"
    elif drift == "dispatch":
        receipt["dispatch_id"] = "f" * 32
    else:
        receipt["state"] = "intent"
        receipt.pop("native")
    config_path.write_text(json.dumps(config))
    receipt_path.write_text(json.dumps(receipt))
    request["operation"] = "reconcile"
    with pytest.raises(ValueError):
        guest.execute(request, home=private, invoke=invoke)
    assert len(calls) == 1


def test_guest_refuses_completion_seal_mode_drift_before_dispatch(private, native_guest):
    request, root, calls, invoke = native_guest
    (root / "complete.json").chmod(0o644)
    with pytest.raises(ValueError):
        guest.execute(request, home=private, invoke=invoke)
    assert not calls


def test_guest_dangling_dispatch_receipt_refuses_mutation(private, native_guest):
    request, root, calls, invoke = native_guest
    (root / ("dispatch-" + request["dispatch_id"] + ".json")).symlink_to(root / "missing")
    with pytest.raises(ValueError):
        guest.execute(request, home=private, invoke=invoke)
    assert not calls


def test_handoff_has_no_runtime_chown_and_replay_verifies_private_numeric_files(
    private, monkeypatch
):
    identity = os.getuid()
    monkeypatch.setitem(handoff.FILES, identity, {"marker"})
    request = {"allocation": "a" * 32, "files": {"marker": "synthetic-value"}}
    result = handoff.handoff(private, request, identity)
    assert result["private"] is True
    assert handoff.handoff(private, request, identity) == result
    assert (private / "marker").stat().st_mode & 0o777 == 0o600
    (private / "marker").chmod(0o644)
    with pytest.raises(ValueError):
        handoff.handoff(private, request, identity)
    source = (ROOT / "deploy/standalone/apple-handoff.py").read_text()
    assert "os.chown" not in source and "os.fchown" not in source


def test_source_package_uses_only_exact_committed_allowlist():
    source = (
        subprocess.check_output(  # noqa: S603 - fixed read-only local Git command
            ["/usr/bin/git", "-C", str(ROOT), "rev-parse", "HEAD"]
        )
        .decode()
        .strip()
    )
    raw, record = orch.source_package(ROOT, source)
    assert record["source"] == source and len(record["files"]) < 256
    assert all(guest.relative(name) for name in record["files"])
    assert hashlib.sha256(raw).hexdigest() == record["archive_sha256"]
    assert not any("credentials/" in name or "models/" in name for name in record["files"])


def test_helper_build_preserves_existing_base_security_floors():
    helper = (ROOT / "deploy/standalone/Dockerfile.apple-handoff").read_text()
    main = (ROOT / "Dockerfile").read_text()
    base = next(line for line in main.splitlines() if line.startswith("FROM python:")).removesuffix(
        " AS python-base"
    )
    assert helper.splitlines()[0] == base
    patched = main.split("FROM python-base AS builder", 1)[0].split("RUN apt-get update", 1)[1]
    assert "RUN apt-get update" + patched.rstrip() in helper
    assert "USER 10001:10001" in helper and "chown 999:999 /handoff/999" in helper
    ignore = (ROOT / "deploy/standalone/Dockerfile.apple-handoff.dockerignore").read_text()
    assert ignore.splitlines() == ["**", "!Dockerfile.apple-handoff", "!apple-handoff.py"]


def test_handoff_kernel_security_requires_observed_enforcement():
    handoff.kernel_security("Name:\thelper\nNoNewPrivs:\t1\nSeccomp:\t2\nCapEff:\t00000000\n")


@pytest.mark.parametrize(
    "status",
    [
        "NoNewPrivs: 0\nSeccomp: 2\nCapEff: 00000000",
        "NoNewPrivs: 1\nSeccomp: 0\nCapEff: 00000000",
        "NoNewPrivs: 1\nSeccomp: 2\nCapEff: 00000001",
        "NoNewPrivs: 1\nSeccomp: 2",
        "NoNewPrivs: 1\nSeccomp: 2\nSeccomp: 0\nCapEff: 00000000",
    ],
)
def test_handoff_kernel_security_refuses_unsafe_or_ambiguous_status(status):
    with pytest.raises(ValueError):
        handoff.kernel_security(status)


def test_machine_repository_password_is_stdin_only_and_lost_ack_is_fenced(machine):
    session, runner = machine
    session.phase("ready", "init")
    password = b"synthetic-existing-private-password"
    runner.lose_ack = True
    with pytest.raises(TimeoutError):
        session.machine("repository", password=password)
    assert session.record["phase"] == "interrupted"
    dispatch = session.record["dispatch_id"]
    count = len(runner.calls)
    with pytest.raises(orch.Refused):
        session.machine("repository", password=password)
    assert len(runner.calls) == count
    assert session.machine("controller", action="status", options={})["uncertain"] is True
    assert session.record["dispatch_id"] == dispatch
    session.machine("reconcile")
    assert session.record["phase"] == "ready"
    payloads = [json.loads(data) for _, data in runner.calls if data is not None]
    transfer = next(p for p in payloads if p["operation"] == "repository")
    assert base64.b64decode(transfer["repository_password"]) == password
    assert all(password.decode() not in " ".join(argv) for argv, _ in runner.calls)
    assert password.decode() not in session.path.read_text()
    assert transfer["repository_password"] not in session.path.read_text()


@pytest.mark.parametrize("password", [b"", b"short", b"x" * 65537, "plain-text"])
def test_machine_repository_rejects_bad_password_channel_before_effect(machine, password):
    session, runner = machine
    session.phase("ready", "init")
    count = len(runner.calls)
    with pytest.raises(orch.Refused):
        session.machine("repository", password=password)
    assert len(runner.calls) == count


def prepare_native_repository(private, native_guest):
    request, root, calls, invoke = native_guest
    guest.execute(request, home=private, invoke=invoke)
    password = b"synthetic-existing-private-password"
    request.update(
        operation="repository",
        dispatch_id="f" * 32,
        repository_password=base64.b64encode(password).decode(),
    )
    result = guest.execute(request, home=private, invoke=invoke)
    return request, root, calls, invoke, password, result


def test_guest_repository_preparation_backup_upgrade_and_reconciliation(private, native_guest):
    request, root, calls, invoke, password, result = prepare_native_repository(
        private, native_guest
    )
    assert result["native"]["repository_binding"] == guest.repository_binding(
        root, "podman:fixture"
    )
    assert (root / "repository").stat().st_mode & 0o777 == 0o700
    assert (root / "repository-password").stat().st_mode & 0o777 == 0o600
    assert (root / "repository-password").read_bytes() == password
    assert password.decode() not in json.dumps(result)
    seal = (root / "repository.json").read_bytes()
    request["dispatch_id"] = "1" * 32
    assert guest.execute(request, home=private, invoke=invoke)["native"] == result["native"]
    assert (root / "repository.json").read_bytes() == seal
    request.update(
        operation="controller",
        action="backup",
        options={"init-repository": True},
        dispatch_id="2" * 32,
    )
    request.pop("repository_password")
    guest.execute(request, home=private, invoke=invoke)
    argv = calls[-1][0]
    assert argv[argv.index("--repository") + 1] == str(root / "repository")
    assert argv[argv.index("--password-file") + 1] == str(root / "repository-password")
    assert "--init-repository" in argv and password.decode() not in " ".join(argv)
    request.update(
        action="upgrade",
        options={"app-image": "fixture/app@sha256:" + "a" * 64},
        dispatch_id="3" * 32,
    )
    upgraded = guest.execute(request, home=private, invoke=invoke)
    assert upgraded["native"]["generation"] == 2
    request["operation"] = "reconcile"
    assert guest.execute(request, home=private, invoke=invoke)["native"] == upgraded["native"]


@pytest.mark.parametrize("drift", ["password", "mode", "repository", "seal"])
@pytest.mark.parametrize("action", ["backup", "recover"])
def test_guest_repository_drift_refuses_native_mutation(private, native_guest, drift, action):
    request, root, calls, invoke, _, _ = prepare_native_repository(private, native_guest)
    if drift == "password":
        (root / "repository-password").write_bytes(b"changed")
    elif drift == "mode":
        (root / "repository-password").chmod(0o644)
    elif drift == "repository":
        (root / "repository").rename(root / "old-repository")
        (root / "repository").mkdir(mode=0o700)
    else:
        (root / "repository.json").write_text("{}")
    request.update(operation="controller", action=action, options={}, dispatch_id="4" * 32)
    with pytest.raises(ValueError):
        guest.execute(request, home=private, invoke=invoke)
    assert len(calls) == 1


@pytest.mark.parametrize("drift", ["missing-password", "dangling-seal", "partial-seal"])
def test_guest_partial_repository_refuses_recover_before_invoke(private, native_guest, drift):
    request, root, calls, invoke, _, _ = prepare_native_repository(private, native_guest)
    if drift == "missing-password":
        (root / "repository-password").unlink()
    else:
        (root / "repository.json").unlink()
        if drift == "dangling-seal":
            (root / "repository.json").symlink_to(root / "missing-seal")
    request.update(operation="controller", action="recover", options={}, dispatch_id="5" * 32)
    with pytest.raises((ValueError, OSError)):
        guest.execute(request, home=private, invoke=invoke)
    assert len(calls) == 1


def test_guest_repository_replay_never_rotates_existing_password(private, native_guest):
    request, root, calls, invoke, password, _ = prepare_native_repository(private, native_guest)
    request.update(
        dispatch_id="4" * 32,
        repository_password=base64.b64encode(b"replacement-password-long-enough").decode(),
    )
    with pytest.raises(ValueError):
        guest.execute(request, home=private, invoke=invoke)
    assert (root / "repository-password").read_bytes() == password
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("action", "options"),
    [
        ("backup", {"repository": "/outside"}),
        ("backup", {"password-file": "/outside"}),
        ("backup", {"init-repository": False}),
        ("upgrade", {"app-image": "floating:tag"}),
    ],
)
def test_machine_repository_operations_reject_ambient_paths_and_unpinned_options(
    machine, action, options
):
    session, runner = machine
    session.phase("ready", "init")
    count = len(runner.calls)
    with pytest.raises(ValueError):
        session.machine("controller", action=action, options=options)
    assert len(runner.calls) == count
