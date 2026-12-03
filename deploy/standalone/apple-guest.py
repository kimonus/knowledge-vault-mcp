"""Fixed named-Machine source staging and native controller dispatcher.

Sent as code over the already selected Machine SSH channel, with bounded JSON on stdin.
Never relax native podman-engine.py predicates. Every controller call runs on native Linux.
"""

import base64
import hashlib
import io
import json
import os
import platform
import re
import runpy
import stat
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

LIMIT = 8 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}")
HEX = re.compile(r"[0-9a-f]{64}")
PIN = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}")


def private(path):
    info = path.lstat()
    if (
        path.resolve() != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("unsafe private guest directory")


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_bytes(path, maximum):
    """Read bounded private bytes without following links or blocking on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > maximum
        ):
            raise ValueError("unsafe private guest record")
        raw = source.read(maximum + 1)
        if len(raw) > maximum:
            raise ValueError("guest record exceeds limit")
        return raw


def private_record(path, maximum):
    return json.loads(private_bytes(path, maximum))


def repository_snapshot(root, expected_engine):
    root = repository_storage(root)
    directory = root / "repository"
    password = root / "repository-password"
    private(directory)
    raw = private_bytes(password, 65536)
    if len(raw) < 16:
        raise ValueError("guest repository password is shorter than the native contract")
    info, secret = directory.lstat(), password.lstat()
    return {
        "allocation": root.name,
        "engine": expected_engine,
        "repository_device": info.st_dev,
        "repository_inode": info.st_ino,
        "password_device": secret.st_dev,
        "password_inode": secret.st_ino,
        "password_sha256": hashlib.sha256(raw).hexdigest(),
    }


def repository_present(root):
    root = repository_storage(root)
    return any(
        (root / name).exists() or (root / name).is_symlink()
        for name in ("repository", "repository-password", "repository.json")
    )


def repository_binding(root, expected_engine):
    root = repository_storage(root)
    snapshot = repository_snapshot(root, expected_engine)
    if private_record(root / "repository.json", 4096) != snapshot:
        raise ValueError("guest repository ownership or password changed")
    # This public receipt identity does not derive from password bytes. The secret digest
    # remains only inside the private guest seal, never in host journals or output.
    identity = {key: value for key, value in snapshot.items() if key != "password_sha256"}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def repository_storage(root):
    imported = root / "import"
    if imported.exists() or imported.is_symlink():
        private(imported)
        return imported
    return root


def prepare_repository(root, encoded_password, expected_engine):
    raw = base64.b64decode(encoded_password, validate=True)
    if not 16 <= len(raw) <= 65536:
        raise ValueError("guest repository password differs from native length bounds")
    paths = [root / name for name in ("repository", "repository-password", "repository.json")]
    if any(path.exists() or path.is_symlink() for path in paths):
        binding = repository_binding(root, expected_engine)
        if private_bytes(paths[1], 65536) != raw:
            raise ValueError("repository password replay differs")
        return binding
    paths[0].mkdir(mode=0o700)
    sync(root)
    with paths[1].open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    sync(root)
    dispatch_record(paths[2], repository_snapshot(root, expected_engine))
    return repository_binding(root, expected_engine)


def relative(name):
    path = PurePosixPath(name)
    return (
        not path.is_absolute()
        and str(path) == name
        and ".." not in path.parts
        and "\\" not in name
        and all(ord(c) >= 32 for c in name)
        and (
            name.startswith("deploy/standalone/")
            or name == "src/knowledge_vault/embeddings/manifest.py"
        )
    )


def verify_source(root, record):
    private(root / "source")
    actual = set()
    directories = set()
    for path in (root / "source").rglob("*"):
        info = path.lstat()
        if path.resolve() != path or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError("guest source contains an unsafe entry")
        if stat.S_ISREG(info.st_mode):
            actual.add(path.relative_to(root / "source").as_posix())
        else:
            private(path)
            directories.add(path.relative_to(root / "source").as_posix())
    if actual != set(record["files"]):
        raise ValueError("guest source inventory changed")
    expected_directories = {
        str(parent)
        for name in record["files"]
        for parent in PurePosixPath(name).parents
        if str(parent) != "."
    }
    if directories != expected_directories:
        raise ValueError("guest source directory inventory changed")
    for name, expected in record["files"].items():
        path = root / "source" / name
        info = path.lstat()
        if (
            path.resolve() != path
            or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > LIMIT
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError("guest source changed")


def controller_arguments(action, options, storage=None):
    allowed = {
        "init": {"app-image", "backup-image", "gateway-image", "port", "full-profile"},
        "start": set(),
        "stop": set(),
        "status": set(),
        "verify": set(),
        "recreate": set(),
        "rotate-token": {"retire-previous"},
        "recover": set(),
        "backup": {"init-repository"},
        "upgrade": {"app-image"},
    }
    if action not in allowed or not isinstance(options, dict) or set(options) - allowed[action]:
        raise ValueError("unsupported guest lifecycle action")
    if action == "init" and not {"app-image", "backup-image"} <= set(options):
        raise ValueError("immutable init image identities required")
    if action == "upgrade" and set(options) != {"app-image"}:
        raise ValueError("immutable upgrade image identity required")
    result = [action]
    if action == "init":
        result += ["--engine", "podman"]
    for key, value in sorted(options.items()):
        if key.endswith("-image"):
            if not isinstance(value, str) or not PIN.fullmatch(value):
                raise ValueError("guest images must be immutable registry references")
            result += ["--" + key, value]
        elif key == "port":
            if type(value) is not int or not 1024 <= value <= 65535:
                raise ValueError("unprivileged guest TLS port required")
            result += ["--port", str(value)]
        elif key in {"retire-previous", "init-repository"}:
            if value is not True:
                raise ValueError("retirement is explicit")
            result.append("--" + key)
        elif key == "full-profile":
            if value is not True:
                raise ValueError("full profile must be explicit")
            if storage is not None:
                manifest = storage / "offline-model/model-manifest.json"
                transfer = private_record(storage / "offline-model/transfer.json", 16 * 1024**2)
                digest = hashlib.sha256(private_bytes(manifest, 131072)).hexdigest()
                if (
                    transfer.get("metadata", {}).get("manifest_sha256") != digest
                    or transfer.get("files", {}).get("model-manifest.json", {}).get("sha256")
                    != digest
                ):
                    raise ValueError("staged model manifest no longer matches trusted transfer")
                result += [
                    "--model-dir",
                    str(storage / "offline-model/model"),
                    "--model-manifest",
                    str(manifest),
                    "--model-manifest-sha256",
                    digest,
                ]
    if storage is not None and (
        action in {"backup", "upgrade"} or (action == "recover" and repository_present(storage))
    ):
        repository_root = repository_storage(storage)
        result += [
            "--repository",
            str(repository_root / "repository"),
            "--password-file",
            str(repository_root / "repository-password"),
        ]
    return result


def native_state(root, expected_engine):
    path = root / "instance/config.json"
    private(path.parent)
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_size > 131072
    ):
        raise ValueError("unsafe native instance metadata")
    config = json.loads(path.read_bytes())
    if (
        config.get("engine") != "podman"
        or config.get("engine_id") != expected_engine
        or type(config.get("configuration_generation")) is not int
        or config["configuration_generation"] < 0
    ):
        raise ValueError("native instance identity differs")
    healthy = (
        config.get("state") in {"ready", "restored"}
        and config.get("operation", {}).get("phase") == "complete"
    )
    result = {"healthy": healthy, "generation": config["configuration_generation"]}
    if repository_present(root):
        result["repository_binding"] = repository_binding(root, expected_engine)
    return result


def dispatch_record(path, value):
    pending = path.with_suffix(".pending")
    with pending.open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(json.dumps(value, sort_keys=True).encode())
        output.flush()
        os.fsync(output.fileno())
    os.replace(pending, path)
    sync(path.parent)


def execute(request, home=None, invoke=subprocess.run):
    if (
        platform.system() != "Linux"
        or platform.machine() != "aarch64"
        or os.getuid() == 0
        or request.get("uid") != os.getuid()
        or request.get("gid") != os.getgid()
    ):
        raise ValueError("native non-root bound guest required")
    if (
        not re.fullmatch(r"[0-9a-f]{32}", request.get("allocation", ""))
        or not SHA.fullmatch(request.get("source", ""))
        or not HEX.fullmatch(request.get("archive_sha256", ""))
    ):
        raise ValueError("invalid guest allocation/source identity")
    guest_home = (home or Path.home()).resolve()
    if str(guest_home) != request.get("guest_home"):
        raise ValueError("guest home changed")
    if request.get("operation") not in {"stage", "controller", "reconcile", "repository"}:
        raise ValueError("unsupported guest operation")
    if request["operation"] == "controller":
        controller_arguments(request["action"], request["options"])
    if request["operation"] in {"controller", "reconcile", "repository"} and not re.fullmatch(
        r"[0-9a-f]{32}", request.get("dispatch_id", "")
    ):
        raise ValueError("guest dispatch identity required")
    record = {key: request[key] for key in ("allocation", "source", "archive_sha256", "files")}
    if (
        not isinstance(record["files"], dict)
        or not 1 <= len(record["files"]) <= 256
        or any(
            not relative(name) or not HEX.fullmatch(digest)
            for name, digest in record["files"].items()
        )
    ):
        raise ValueError("unsafe source inventory")
    parent = guest_home / ".knowledge-vault-apple"
    if not parent.exists():
        parent.mkdir(mode=0o700)
        sync(guest_home)
    private(parent)
    root = parent / request["allocation"]
    if request["operation"] == "stage":
        raw = base64.b64decode(request["archive"], validate=True)
        if len(raw) > LIMIT or hashlib.sha256(raw).hexdigest() != record["archive_sha256"]:
            raise ValueError("source archive differs from expected digest")
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            members = archive.getmembers()
            if (
                len(members) != len(record["files"])
                or len({m.name for m in members}) != len(members)
                or any(not m.isfile() or not relative(m.name) for m in members)
                or sum(m.size for m in members) > LIMIT
                or {m.name for m in members} != set(record["files"])
            ):
                raise ValueError("source archive inventory differs")
            # Validate every byte before creating a guest allocation.
            contents = {}
            for member in members:
                data = archive.extractfile(member).read()
                if hashlib.sha256(data).hexdigest() != record["files"][member.name]:
                    raise ValueError("source file digest mismatch")
                contents[member.name] = data
        if root.exists():
            private(root)
            if private_record(root / "complete.json", 131072) != record:
                raise ValueError("incomplete or different source allocation")
        else:
            root.mkdir(mode=0o700)
            sync(parent)
            (root / "source").mkdir(mode=0o700)
            for name, data in contents.items():
                destination = root / "source" / name
                directory = root / "source"
                for component in PurePosixPath(name).parent.parts:
                    directory = directory / component
                    if not directory.exists():
                        directory.mkdir(mode=0o700)
                    private(directory)
                with destination.open("xb") as output:
                    os.fchmod(output.fileno(), 0o600)
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
            for directory in sorted(
                (p for p in (root / "source").rglob("*") if p.is_dir()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                sync(directory)
            sync(root / "source")
            with (root / "complete.json").open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(json.dumps(record, sort_keys=True).encode())
                output.flush()
                os.fsync(output.fileno())
            sync(root)
            sync(parent)
    else:
        private(root)
        if private_record(root / "complete.json", 131072) != record:
            raise ValueError("guest source seal differs")
    verify_source(root, record)
    native = None
    if request["operation"] in {"controller", "reconcile", "repository"}:
        # This is the unchanged accepted guard in the actual native Linux VM.
        guard = runpy.run_path(str(root / "source/deploy/standalone/podman-engine.py"))

        def capture(argv):
            result = invoke(argv, capture_output=True, timeout=60, check=False)
            if result.returncode:
                raise ValueError("guest engine inspection failed")
            return result.stdout

        observation = guard["podman_configuration"](capture)
        if observation["engine_id"] != request["guest_engine"]:
            raise ValueError("guest store changed before lifecycle operation")
        if request["operation"] == "repository":
            if native_state(root, request["guest_engine"])["healthy"] is not True:
                raise ValueError("initialize and recover the native instance before its repository")
        elif request["operation"] == "controller" and (
            request["action"] in {"backup", "upgrade"}
            or (request["action"] == "recover" and repository_present(root))
        ):
            repository_binding(root, request["guest_engine"])
        receipt_path = root / ("dispatch-" + request["dispatch_id"] + ".json")
        dispatch_identity = {
            "allocation": record["allocation"],
            "dispatch_id": request["dispatch_id"],
            "source": record["source"],
            "archive_sha256": record["archive_sha256"],
        }
        if request["operation"] == "reconcile":
            receipt = private_record(receipt_path, 4096)
            native = native_state(root, request["guest_engine"])
            if (
                receipt != {**dispatch_identity, "state": "complete", "native": native}
                or native["healthy"] is not True
            ):
                raise ValueError("dispatch outcome uncertain; operator inspection required")
        elif request["operation"] == "controller" and request["action"] == "status":
            native = native_state(root, request["guest_engine"])
        else:
            # A durable intent precedes invocation. Neither a timed-out request nor an intent
            # without a completed receipt can trigger this mutation a second time.
            if receipt_path.exists() or receipt_path.is_symlink():
                raise ValueError("dispatch already exists; reconcile instead of replaying")
            dispatch_record(receipt_path, {**dispatch_identity, "state": "intent"})
    if request["operation"] == "repository":
        prepare_repository(root, request["repository_password"], request["guest_engine"])
        native = native_state(root, request["guest_engine"])
        dispatch_record(receipt_path, {**dispatch_identity, "state": "complete", "native": native})
    if request["operation"] == "controller" and request["action"] != "status":
        argv = [
            sys.executable,
            str(root / "source/deploy/standalone/docker.py"),
            "--state",
            str(root / "instance"),
            *controller_arguments(request["action"], request["options"], storage=root),
        ]
        result = invoke(
            argv,
            capture_output=True,
            timeout=1800,
            check=False,
            env=os.environ | {"PYTHONDONTWRITEBYTECODE": "1"},
        )
        if result.returncode:
            raise ValueError("native guest lifecycle operation failed")
        native = native_state(root, request["guest_engine"])
        dispatch_record(receipt_path, {**dispatch_identity, "state": "complete", "native": native})
        # Never relay controller stdout: status/credentials/restore diagnostics may be private.
    result = {
        "allocation": record["allocation"],
        "source": record["source"],
        "archive_sha256": record["archive_sha256"],
        "guest_uid": os.getuid(),
        "guest_gid": os.getgid(),
        "operation": request["operation"],
        "complete": True,
    }
    if native is not None:
        result.update(native=native, dispatch_id=request["dispatch_id"])
    return result


def main():
    try:
        raw = sys.stdin.buffer.read(12 * 1024 * 1024 + 1)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError("request exceeds limit")
        print(json.dumps(execute(json.loads(raw)), sort_keys=True))
    except Exception:
        print("Guest orchestration refused", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
