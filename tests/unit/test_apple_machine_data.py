import hashlib
import io
import json
import runpy
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUEST = runpy.run_path(str(ROOT / "deploy/standalone/apple-machine-guest.py"))
HOST = runpy.run_path(str(ROOT / "deploy/standalone/apple-orchestrate.py"))
MACHINE = runpy.run_path(str(ROOT / "deploy/standalone/apple-machine.py"))
PRIVATE = HOST["GUEST"]["private"]
READ = HOST["GUEST"]["private_bytes"]
SYNC = HOST["GUEST"]["sync"]


def archive(tmp_path, *, name="repository/config", data=b"encrypted-synthetic-only"):
    source = tmp_path / "source"
    source.write_bytes(data)
    source.chmod(0o600)
    output = io.BytesIO()
    GUEST["send"]({name: source}, output, {"synthetic": True})
    return output.getvalue()


def receive(raw, destination, kind="repository"):
    return GUEST["receive"](io.BytesIO(raw), destination, kind, SYNC, PRIVATE, READ)


def test_streamed_private_transfer_exact_replay_and_changed_existing_file(tmp_path):
    raw = archive(tmp_path)
    destination = tmp_path / "fresh"
    first = receive(raw, destination)
    assert receive(raw, destination) == first
    output = destination / "repository/config"
    assert output.read_bytes() == b"encrypted-synthetic-only"
    assert output.stat().st_mode & 0o777 == 0o600
    output.write_bytes(b"operator changed")
    with pytest.raises(ValueError, match="existing transferred"):
        receive(raw, destination)


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "/absolute",
        "repository/../escape",
        "repository/a.transfer-pending",
        "other/config",
        "repository-password",
    ],
)
def test_transfer_refuses_unsafe_or_unexpected_names(tmp_path, name):
    source = tmp_path / "source"
    source.write_bytes(b"bytes")
    manifest = {
        "schema_version": 1,
        "metadata": {},
        "files": {name: {"size": 5, "sha256": hashlib.sha256(b"bytes").hexdigest()}},
    }
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        raw = json.dumps(manifest).encode()
        member = tarfile.TarInfo("transfer.json")
        member.size = len(raw)
        archive.addfile(member, io.BytesIO(raw))
    with pytest.raises(ValueError, match="inventory"):
        receive(output.getvalue(), tmp_path / "fresh")
    assert not (tmp_path / "fresh").exists()


def test_interrupted_transfer_resumes_exact_inventory_and_refuses_new_manifest(tmp_path):
    raw = archive(tmp_path, data=b"x" * 20000)
    destination = tmp_path / "fresh"
    with pytest.raises((tarfile.ReadError, OSError)):
        receive(raw[:2500], destination)
    assert destination.exists()
    # Incomplete owned sibling is removed, complete files are never overwritten.
    assert receive(raw, destination)["files"]["repository/config"]["size"] == 20000
    with pytest.raises(ValueError, match="another inventory"):
        receive(archive(tmp_path, data=b"different"), destination)


def test_transfer_refuses_symlink_and_added_file(tmp_path):
    raw = archive(tmp_path)
    destination = tmp_path / "fresh"
    receive(raw, destination)
    (destination / "foreign").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="link or mount"):
        receive(raw, destination)


@pytest.mark.parametrize("corruption", ["link", "duplicate", "hash"])
def test_untrusted_tar_members_cannot_bypass_exact_inventory(tmp_path, corruption):
    raw = archive(tmp_path)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source:
        manifest = source.extractfile("transfer.json").read()
        content = source.extractfile("repository/config").read()
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as data:
        first = tarfile.TarInfo("transfer.json")
        first.size = len(manifest)
        data.addfile(first, io.BytesIO(manifest))
        entry = tarfile.TarInfo("repository/config")
        entry.size = len(content)
        if corruption == "link":
            entry.type, entry.linkname = tarfile.SYMTYPE, "/outside"
            data.addfile(entry)
        else:
            data.addfile(
                entry, io.BytesIO(b"x" * len(content) if corruption == "hash" else content)
            )
            if corruption == "duplicate":
                data.addfile(entry, io.BytesIO(content))
    with pytest.raises(ValueError, match=r"entry differs|hash differs"):
        receive(output.getvalue(), tmp_path / "fresh")


def test_installed_package_source_checks_every_file_and_declared_source(tmp_path):
    required = {
        "deploy/standalone/docker.py",
        "deploy/standalone/podman-engine.py",
        "src/knowledge_vault/embeddings/manifest.py",
    }
    source = "a" * 40
    files = {}
    for name in required:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"reviewed source")
        files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {
        "source": source,
        "kind": "standalone-source",
        "signed_release": False,
        "files": files,
    }
    (tmp_path / "SOURCE.json").write_text(json.dumps(manifest))
    expected_manifest = hashlib.sha256((tmp_path / "SOURCE.json").read_bytes()).hexdigest()
    with pytest.raises(Exception, match="Pin the installed"):
        HOST["source_package"](tmp_path, source)
    raw, record = HOST["source_package"](
        tmp_path,
        source,
        run=lambda _: pytest.fail("installed source must not call git"),
        expected_manifest=expected_manifest,
    )
    assert record["files"] == files and hashlib.sha256(raw).hexdigest() == record["archive_sha256"]
    (tmp_path / "untracked").write_bytes(b"unexpected")
    with pytest.raises(Exception, match="inventory"):
        HOST["source_package"](tmp_path, source, expected_manifest=expected_manifest)


def test_full_profile_init_pins_original_staged_manifest(tmp_path):
    model = tmp_path / "offline-model"
    model.mkdir(mode=0o700)
    manifest = model / "model-manifest.json"
    manifest.write_bytes(b"trusted manifest")
    manifest.chmod(0o600)
    expected = hashlib.sha256(manifest.read_bytes()).hexdigest()
    seal = model / "transfer.json"
    seal.write_text(
        json.dumps(
            {
                "metadata": {"manifest_sha256": expected},
                "files": {"model-manifest.json": {"sha256": expected}},
            }
        )
    )
    seal.chmod(0o600)
    options = {
        "app-image": "app@sha256:" + "a" * 64,
        "backup-image": "backup@sha256:" + "b" * 64,
        "full-profile": True,
    }
    args = HOST["GUEST"]["controller_arguments"]("init", options, storage=tmp_path)
    assert args[args.index("--model-manifest-sha256") + 1] == expected
    manifest.write_bytes(b"changed manifest")
    with pytest.raises(ValueError, match="trusted transfer"):
        HOST["GUEST"]["controller_arguments"]("init", options, storage=tmp_path)


def test_cleanup_refuses_links_and_preserves_foreign_target(tmp_path):
    directory = tmp_path / "owned"
    directory.mkdir(mode=0o700)
    foreign = tmp_path / "foreign"
    foreign.write_bytes(b"keep")
    (directory / "link").symlink_to(foreign)
    with pytest.raises(ValueError, match="cleanup file"):
        GUEST["remove_tree"](directory)
    assert foreign.read_bytes() == b"keep"
    (directory / "link").unlink()
    GUEST["remove_tree"](directory)
    assert not directory.exists()


def test_cleanup_tombstone_refuses_replaced_root(tmp_path):
    root = tmp_path / "allocation"
    root.mkdir(mode=0o700)
    identity = {"device": root.stat().st_dev, "inode": root.stat().st_ino}
    GUEST["verify_cleanup_identity"](root, identity)
    root.rename(tmp_path / "previous")
    root.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="replaced"):
        GUEST["verify_cleanup_identity"](root, identity)
    assert root.exists() and (tmp_path / "previous").exists()


def test_cleanup_foreign_container_blocks_all_destructive_effects(tmp_path):
    class Instance:
        def __init__(self):
            self.path = tmp_path / "instance"
            self.config = {"project": "owned-project", "engine_id": "bound-engine"}

        def compose(self, *args):
            return ("a" * 64).encode()

        def inspect(self, kind, identifier):
            return {
                "Id": identifier,
                "Config": {"Labels": {"com.docker.compose.project": "foreign"}},
            }

    with pytest.raises(ValueError, match="foreign cleanup container"):
        GUEST["cleanup"](Instance(), {"call": lambda *a, **k: pytest.fail("must not mutate")})


def test_export_wire_limit_kills_transport_before_disk_growth(tmp_path, monkeypatch):
    module = MACHINE["remote"].__globals__
    monkeypatch.setitem(module, "WIRE_LIMIT", 8)
    monkeypatch.setitem(module, "ssh_argv", lambda *a, **k: ["fixed-selected-ssh"])

    class Process:
        def __init__(self):
            self.stdout = io.BytesIO(b"more than limit")
            self.returncode = None

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

        def wait(self, **kwargs):
            return self.returncode

    process = Process()
    monkeypatch.setattr(module["subprocess"], "Popen", lambda *a, **k: process)
    with (
        (tmp_path / "output").open("wb") as output,
        pytest.raises(Exception, match="bound reached"),
    ):
        MACHINE["remote"](None, "export-repository", output=output)
    assert (tmp_path / "output").stat().st_size == 0
    assert process.returncode == -9


def test_retention_uses_sealed_password_stdin_and_proves_actual_pruning(tmp_path):
    calls = []

    class Instance:
        def __init__(self):
            self.docker = ["podman", "--remote=false"]
            self.config = {"backup_image": "backup@sha256:" + "a" * 64}

    def call(argv, **kwargs):
        calls.append((argv, kwargs))
        return b'[{"id":"first"},{"id":"last"}]\n[{"id":"last"}]\n'

    result = GUEST["retention"](
        Instance(),
        {"call": call},
        tmp_path,
        {"private_bytes": lambda *a: b"private-password-value"},
    )
    assert result["before"] == 2 and result["after"] == 1 and result["read_data_verified"]
    argv, options = calls[0]
    assert "--network=none" in argv and "--read-only" in argv and "--cap-drop=ALL" in argv
    assert all("private-password-value" not in arg for arg in argv)
    with tarfile.open(fileobj=io.BytesIO(options["data"]), mode="r:") as data:
        assert data.getnames() == ["restic-password"]
        assert data.extractfile("restic-password").read() == b"private-password-value"


def test_restart_resumes_stopped_same_vm_without_second_stop(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    machine = {
        "Name": "test-machine",
        "Created": "original",
        "ConfigDir": {"Path": "/owned"},
        "SSHConfig": {"Port": 1234},
        "Rootful": False,
        "Rosetta": False,
        "State": "stopped",
    }
    binding = "a" * 64
    calls = []

    class Adapter:
        selection = "test-machine"

    class Session:
        def __init__(self, *args, **kwargs):
            self.identity = binding

        def load(self):
            self.record = {"phase": "ready"}

    def call(argv, **kwargs):
        calls.append(argv)
        if argv[2] == "inspect":
            return json.dumps([machine]).encode()
        assert argv[2] == "start"
        machine["State"] = "running"
        return b""

    HOST["save"](tmp_path / "apple-binding.json", {"identity": binding})
    HOST["save"](
        tmp_path / "machine-extra.json",
        {
            "action": "restart",
            "phase": "starting",
            "binding": binding,
            "machine": MACHINE["machine_static"](machine),
        },
    )
    module = MACHINE["restart"].__globals__
    monkeypatch.setitem(module["BOUNDARY"], "host_guard", lambda: None)
    monkeypatch.setitem(module["HOST"], "Session", Session)
    monkeypatch.setitem(module["HOST"], "call", call)
    monkeypatch.setitem(module, "remote", lambda *a, **k: {"complete": True})
    assert MACHINE["restart"](tmp_path, Adapter(), True)["same_store"]
    assert not any(argv[2] == "stop" for argv in calls)
    assert json.loads((tmp_path / "machine-extra.json").read_bytes())["phase"] == "complete"
