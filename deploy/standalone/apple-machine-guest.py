"""Private streamed Machine data operations; executed only over the selected SSH channel."""

import base64
import contextlib
import fcntl
import hashlib
import io
import json
import os
import platform
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

MAX_BYTES = 64 * 1024**3
MAX_FILES = 100000


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            value.update(chunk)
    return value.hexdigest()


def regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise ValueError("unsafe transfer file")
    return info


def safe_name(name):
    path = PurePosixPath(name)
    return (
        isinstance(name, str)
        and str(path) == name
        and not path.is_absolute()
        and bool(path.parts)
        and all(part not in {".", ".."} for part in path.parts)
        and "\\" not in name
    )


def inventory(paths):
    result, total = {}, 0
    for name, path in paths.items():
        if not safe_name(name):
            raise ValueError("unsafe transfer name")
        info = regular(path)
        total += info.st_size
        if len(result) >= MAX_FILES or total > MAX_BYTES:
            raise ValueError("transfer bounds exceeded")
        result[name] = {"sha256": digest(path), "size": info.st_size}
    return result


def tree(root, prefix):
    paths = {}
    if root.resolve() != root.absolute() or not root.is_dir():
        raise ValueError("unsafe tree root")
    for path in root.rglob("*"):
        if path.is_symlink() or path.is_mount():
            raise ValueError("transfer links or mounts forbidden")
        if path.is_dir():
            continue
        regular(path)
        paths[prefix + "/" + path.relative_to(root).as_posix()] = path
    return paths


def send(paths, stream, metadata):
    manifest = {"schema_version": 1, "metadata": metadata, "files": inventory(paths)}
    raw = json.dumps(manifest, sort_keys=True).encode()
    if len(raw) > 16 * 1024**2:
        raise ValueError("transfer manifest exceeds limit")
    with tarfile.open(fileobj=stream, mode="w|") as archive:
        member = tarfile.TarInfo("transfer.json")
        member.size, member.mode = len(raw), 0o600
        archive.addfile(member, io.BytesIO(raw))
        for name, path in sorted(paths.items()):
            before = regular(path)
            member = tarfile.TarInfo(name)
            member.size, member.mode = before.st_size, 0o600
            with path.open("rb") as source:
                archive.addfile(member, source)
            if before != path.lstat() or digest(path) != manifest["files"][name]["sha256"]:
                raise ValueError("transfer file changed")


def receive(stream, destination, kind, sync, private, record):
    """Resume only an identical owned transfer; files become visible after fsync/hash."""
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        first = archive.next()
        if (
            first is None
            or first.name != "transfer.json"
            or not first.isfile()
            or first.size > 16 * 1024**2
        ):
            raise ValueError("transfer manifest missing")
        manifest = json.loads(archive.extractfile(first).read())
        if (
            set(manifest) != {"schema_version", "metadata", "files"}
            or manifest["schema_version"] != 1
            or not isinstance(manifest["files"], dict)
            or not 1 <= len(manifest["files"]) <= MAX_FILES
        ):
            raise ValueError("transfer manifest invalid")
        files = manifest["files"]
        total = 0
        for name, value in files.items():
            allowed = (
                name.startswith("repository/")
                if kind == "repository"
                else (name.startswith("model/") or name == "model-manifest.json")
            )
            if (
                not safe_name(name)
                or ".transfer-pending" in name
                or not allowed
                or not isinstance(value, dict)
                or set(value) != {"sha256", "size"}
                or not re.fullmatch("[0-9a-f]{64}", value["sha256"])
                or type(value["size"]) is not int
                or value["size"] < 0
            ):
                raise ValueError("transfer inventory invalid")
            total += value["size"]
        if total > MAX_BYTES:
            raise ValueError("transfer bounds exceeded")
        if not destination.exists():
            destination.mkdir(mode=0o700)
            sync(destination.parent)
        private(destination)
        seal = destination / "transfer.json"
        if seal.exists() or seal.is_symlink():
            if json.loads(record(seal, 16 * 1024**2)) != manifest:
                raise ValueError("partial transfer belongs to another inventory")
        else:
            with seal.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(json.dumps(manifest, sort_keys=True).encode())
                output.flush()
                os.fsync(output.fileno())
            sync(destination)
        seen = set()
        for member in iter(archive.next, None):
            name = member.name
            if (
                name in seen
                or name not in files
                or not member.isfile()
                or member.size != files[name]["size"]
            ):
                raise ValueError("transfer entry differs")
            seen.add(name)
            target = destination / name
            parent = destination
            for component in PurePosixPath(name).parent.parts:
                parent = parent / component
                if not parent.exists():
                    parent.mkdir(mode=0o700)
                    sync(parent.parent)
                private(parent)
            pending = target.with_name(target.name + ".transfer-pending")
            if pending.exists() or pending.is_symlink():
                regular(pending)
                pending.unlink()
            hasher = hashlib.sha256()
            with pending.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                source = archive.extractfile(member)
                while chunk := source.read(1024 * 1024):
                    hasher.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if hasher.hexdigest() != files[name]["sha256"]:
                raise ValueError("transfer hash differs")
            if target.exists() or target.is_symlink():
                regular(target)
                if digest(target) != files[name]["sha256"]:
                    raise ValueError("existing transferred file changed")
                pending.unlink()
            else:
                os.rename(pending, target)
            sync(target.parent)
        if seen != set(files):
            raise ValueError("transfer incomplete")
        actual = set()
        for path in destination.rglob("*"):
            if path.is_symlink() or path.is_mount():
                raise ValueError("unexpected transferred link or mount")
            if path.is_dir():
                private(path)
            else:
                regular(path)
                actual.add(path.relative_to(destination).as_posix())
        allowed_seals = (
            {"repository.json", "repository-password"} if kind == "repository" else set()
        )
        if actual - allowed_seals != set(files) | {"transfer.json"}:
            raise ValueError("unexpected transfer files")
        sync(destination)
        return manifest


@contextlib.contextmanager
def lock(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        regular(path)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def invoke(argv):
    result = subprocess.run(argv, capture_output=True, timeout=1800, check=False)  # noqa: S603
    if result.returncode:
        raise ValueError("native Machine operation failed")
    return result.stdout


def execute(request):
    if (
        platform.system() != "Linux"
        or platform.machine() != "aarch64"
        or os.getuid() == 0
        or request["uid"] != os.getuid()
        or request["gid"] != os.getgid()
        or str(Path.home().resolve()) != request["guest_home"]
    ):
        raise ValueError("bound native guest required")
    if not re.fullmatch("[0-9a-f]{32}", request["allocation"]):
        raise ValueError("invalid allocation")
    root = Path.home() / ".knowledge-vault-apple" / request["allocation"]
    package = root / "source/deploy/standalone"
    tombstone = root.parent / (request["allocation"] + ".cleaned.json")
    guard_copy = root.parent / (request["allocation"] + ".cleanup-guard.py")
    if (
        root.parent.resolve() != root.parent.absolute()
        or root.parent.stat().st_uid != os.getuid()
        or stat.S_IMODE(root.parent.stat().st_mode) != 0o700
    ):
        raise ValueError("unsafe allocation parent")
    if request["action"] == "cleanup" and (tombstone.exists() or tombstone.is_symlink()):
        if regular(tombstone).st_size > 4096 or stat.S_IMODE(tombstone.stat().st_mode) != 0o600:
            raise ValueError("unsafe cleanup receipt")
        marker = json.loads(tombstone.read_bytes())
        identity = {
            key: request[key] for key in ("allocation", "source", "archive_sha256", "guest_engine")
        }
        if {key: marker.get(key) for key in identity} != identity:
            raise ValueError("cleanup receipt identity differs")
        regular(guard_copy)
        if digest(guard_copy) != request["files"].get("deploy/standalone/podman-engine.py"):
            raise ValueError("cleanup guard bytes changed")
        if (
            runpy.run_path(str(guard_copy))["podman_configuration"](invoke)["engine_id"]
            != request["guest_engine"]
        ):
            raise ValueError("cleanup engine/store changed")
        verify_cleanup_identity(root, marker["root_identity"])
        remove_tree(root)
        return {"complete": True, "action": "cleanup", "allocation": request["allocation"]}
    if digest(package / "apple-guest.py") != request["files"].get(
        "deploy/standalone/apple-guest.py"
    ):
        raise ValueError("guest verifier source changed")
    guest = runpy.run_path(str(package / "apple-guest.py"))
    guest["private"](root)
    source_record = {
        key: request[key] for key in ("allocation", "source", "archive_sha256", "files")
    }
    if guest["private_record"](root / "complete.json", 131072) != source_record:
        raise ValueError("source identity changed")
    guest["verify_source"](root, source_record)
    native = runpy.run_path(str(package / "docker.py"))
    if native["PODMAN"]["podman_configuration"](invoke)["engine_id"] != request["guest_engine"]:
        raise ValueError("guest engine/store changed")
    action = request["action"]
    with lock(root / ".machine-extra.lock"):
        if action in {"export-repository", "credentials", "cleanup", "retention"}:
            with native["lifecycle_lock"](root / "instance"):
                instance = native["Instance"](
                    root / "instance",
                    json.loads(native["read_private"](root / "instance/config.json")),
                )
                if action == "export-repository":
                    guest["repository_binding"](root, request["guest_engine"])
                    storage = guest["repository_storage"](root)
                    locks = storage / "repository/locks"
                    if locks.exists() and (
                        locks.is_symlink() or not locks.is_dir() or any(locks.iterdir())
                    ):
                        raise ValueError("restic repository has active locks")
                    paths = tree(storage / "repository", "repository")
                    snapshots = sorted(
                        path.name
                        for path in (storage / "repository/snapshots").iterdir()
                        if re.fullmatch("[0-9a-f]{64}", path.name)
                    )
                    if not snapshots:
                        raise ValueError("repository has no complete snapshot IDs")
                    send(
                        paths,
                        sys.stdout.buffer,
                        {
                            "source": request["source"],
                            "allocation": request["allocation"],
                            "snapshot_ids": snapshots,
                        },
                    )
                    return
                if action == "credentials":
                    payload = instance.credentials()
                    # The SSH response is private data and is written only to fresh host files.
                    return {name: payload[name] for name in ("device-token", "tls-cert.pem")}
                if action == "retention":
                    guest["repository_binding"](root, request["guest_engine"])
                    storage = guest["repository_storage"](root)
                    return retention(instance, native, storage, guest)
                cleanup(instance, native)
        elif action in {"import-repository", "stage-model"}:
            kind = "repository" if action == "import-repository" else "model"
            if (root / "instance").exists():
                raise ValueError("data staging requires a fresh native target")
            destination = root / ("import" if kind == "repository" else "offline-model")
            password = None
            if kind == "repository":
                header = sys.stdin.buffer.readline(100000)
                if not header.endswith(b"\n"):
                    raise ValueError("private import header missing")
                password = base64.b64decode(json.loads(header)["password"], validate=True)
                if not 16 <= len(password) <= 65536:
                    raise ValueError("private import password bounds")
                existing_password = destination / "repository-password"
                if (existing_password.exists() or existing_password.is_symlink()) and guest[
                    "private_bytes"
                ](existing_password, 65536) != password:
                    raise ValueError("import password replay differs")
            receive(
                sys.stdin.buffer,
                destination,
                kind,
                guest["sync"],
                guest["private"],
                guest["private_bytes"],
            )
            if kind == "model":
                native["verify_host_model"](
                    destination / "model",
                    destination / "model-manifest.json",
                    request["model_digest"],
                )
            else:
                password_path = destination / "repository-password"
                if not password_path.exists():
                    with password_path.open("xb") as output:
                        os.fchmod(output.fileno(), 0o600)
                        output.write(password)
                        output.flush()
                        os.fsync(output.fileno())
                    guest["sync"](destination)
                guest["dispatch_record"](
                    destination / "repository.json",
                    guest["repository_snapshot"](destination, request["guest_engine"]),
                )
        elif action == "restart-services":
            state = guest["native_state"](root, request["guest_engine"])
            command = "start" if state["healthy"] else "recover"
            args = [
                sys.executable,
                str(package / "docker.py"),
                "--state",
                str(root / "instance"),
                command,
            ]
            if command == "recover" and guest["repository_present"](root):
                repository = guest["repository_storage"](root)
                args += [
                    "--repository",
                    str(repository / "repository"),
                    "--password-file",
                    str(repository / "repository-password"),
                ]
            invoke(args)
            invoke(
                [
                    sys.executable,
                    str(package / "docker.py"),
                    "--state",
                    str(root / "instance"),
                    "verify",
                ]
            )
        elif action == "restore":
            options = request["options"]
            if (root / "instance").exists():
                state = guest["native_state"](root, request["guest_engine"])
                if not state["healthy"]:
                    raise ValueError("partial restore retained; use another fresh allocation")
                configuration = guest["private_record"](root / "instance/config.json", 131072)
                if configuration.get("restored_snapshot") != options["snapshot"]:
                    raise ValueError("restore snapshot differs")
                for key in ("app-image", "backup-image", "gateway-image", "port"):
                    if key in options and configuration.get(key.replace("-", "_")) != options[key]:
                        raise ValueError("restored configuration differs")
                if bool(configuration.get("model_dir")) != bool(request.get("full_profile")) or (
                    request.get("full_profile")
                    and configuration.get("model_manifest_sha256") != request["model_digest"]
                ):
                    raise ValueError("restored model profile differs")
                invoke(
                    [
                        sys.executable,
                        str(package / "docker.py"),
                        "--state",
                        str(root / "instance"),
                        "verify",
                    ]
                )
            else:
                repository = root / "import"
                guest["private"](repository)
                guest["repository_binding"](root, request["guest_engine"])
                args = [
                    sys.executable,
                    str(package / "docker.py"),
                    "--state",
                    str(root / "instance"),
                    "restore",
                    "--engine",
                    "podman",
                    "--repository",
                    str(repository / "repository"),
                    "--password-file",
                    str(repository / "repository-password"),
                ]
                for key in ("snapshot", "app-image", "backup-image", "gateway-image", "port"):
                    if key in options:
                        args += ["--" + key, str(options[key])]
                if request.get("full_profile"):
                    model = root / "offline-model"
                    args += [
                        "--model-dir",
                        str(model / "model"),
                        "--model-manifest",
                        str(model / "model-manifest.json"),
                        "--model-manifest-sha256",
                        request["model_digest"],
                    ]
                invoke(args)
        else:
            raise ValueError("unknown Machine data operation")
    if action == "cleanup":
        guard_raw = (package / "podman-engine.py").read_bytes()
        if guard_copy.exists():
            regular(guard_copy)
            if guard_copy.read_bytes() != guard_raw:
                raise ValueError("cleanup guard differs")
        else:
            with guard_copy.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(guard_raw)
                output.flush()
                os.fsync(output.fileno())
            guest["sync"](root.parent)
        info = root.lstat()
        marker = {
            key: request[key] for key in ("allocation", "source", "archive_sha256", "guest_engine")
        }
        marker["root_identity"] = {"device": info.st_dev, "inode": info.st_ino}
        guest["dispatch_record"](tombstone, marker)
        remove_tree(root)
    return {"complete": True, "action": action, "allocation": request["allocation"]}


def cleanup(instance, native):
    """Remove only exact inspected owned IDs, then their proven anonymous volumes."""
    project = instance.config["project"]

    def exists(kind, identifier):
        result = subprocess.run(  # noqa: S603 -- exact engine and recorded candidate, no shell
            [*instance.docker, kind, "exists", identifier],
            capture_output=True,
            timeout=60,
            check=False,
        )
        if result.returncode not in {0, 1}:
            raise ValueError("resource existence check failed")
        return result.returncode == 0

    path = instance.path.parent / "cleanup-plan.json"
    if path.exists():
        plan = json.loads(native["read_private"](path))
        if plan["project"] != project or plan["engine_id"] != instance.config["engine_id"]:
            raise ValueError("cleanup plan binding changed")
    else:
        identifiers = instance.compose("ps", "--all", "--quiet").decode().split()
        anchors = list(instance.config.get("anchors", []))
        # A timed-out create may have exported an anchor before its ID was recorded.
        # Discover by journaled intent, inspect ownership, then remove only its full ID.
        for intent in instance.config.get("resource_intents", []):
            if not intent.get("container_id") and exists("container", intent["name"]):
                candidate = instance.inspect("container", intent["name"])
                if (
                    candidate.get("Name", "").lstrip("/") != intent["name"]
                    or candidate["Config"].get("Labels", {}).get("knowledge-vault.instance")
                    != project
                    or not any(
                        m.get("Destination") == intent["destination"] and m.get("Type") == "volume"
                        for m in candidate["Mounts"]
                    )
                ):
                    raise ValueError("unacknowledged anchor ownership differs")
                anchors.append(candidate["Id"])
        volumes = set()
        owned = []
        for identifier in dict.fromkeys([*identifiers, *anchors]):
            if not re.fullmatch("[0-9a-f]{64}", identifier):
                raise ValueError("container ID must be complete")
            info = instance.inspect("container", identifier)
            labels = info["Config"].get("Labels") or {}
            label = (
                "knowledge-vault.instance"
                if identifier in anchors
                else "com.docker.compose.project"
            )
            if info["Id"] != identifier or labels.get(label) != project:
                raise ValueError("foreign cleanup container")
            owned.append([identifier, label])
            if identifier in anchors:
                volumes.update(m["Name"] for m in info["Mounts"] if m["Type"] == "volume")
        network = (
            instance.inspect("network", project + "_private")
            if exists("network", project + "_private")
            else None
        )
        if network is not None and (
            network.get("Labels", network.get("labels", {})).get("com.docker.compose.project")
            != project
        ):
            raise ValueError("foreign cleanup network")
        plan = {
            "project": project,
            "engine_id": instance.config["engine_id"],
            "containers": owned,
            "volumes": {name: instance.inspect("volume", name) for name in volumes},
            "network": network.get("Id", network.get("id")) if network is not None else None,
        }
        native["atomic_private"](path, json.dumps(plan).encode())

    for identifier, label in plan["containers"]:
        if not re.fullmatch("[0-9a-f]{64}", identifier):
            raise ValueError("container ID must be complete")
        if not exists("container", identifier):
            continue
        info = instance.inspect("container", identifier)
        if info["Id"] != identifier or info["Config"]["Labels"].get(label) != project:
            raise ValueError("cleanup ownership changed")
        if info["State"]["Running"]:
            native["call"]([*instance.docker, "stop", "--time", "10", identifier])
        native["call"]([*instance.docker, "rm", identifier])
    for volume, expected in plan["volumes"].items():
        if not exists("volume", volume):
            continue
        observed = instance.inspect("volume", volume)
        if any(
            observed.get(key) != expected.get(key)
            for key in ("Name", "CreatedAt", "Mountpoint", "Driver", "Labels")
        ):
            raise ValueError("cleanup volume identity changed")
        if native["call"](
            [*instance.docker, "ps", "--all", "--quiet", "--filter", "volume=" + volume]
        ).strip():
            raise ValueError("cleanup volume has a consumer")
        native["call"]([*instance.docker, "volume", "rm", volume])
    if plan["network"] is not None and exists("network", plan["network"]):
        network = instance.inspect("network", plan["network"])
        if (
            network.get("Labels", network.get("labels", {})).get("com.docker.compose.project")
            != project
            or network["Containers"]
        ):
            raise ValueError("foreign or occupied cleanup network")
        native["call"]([*instance.docker, "network", "rm", plan["network"]])


def remove_tree(root):
    if not root.exists():
        return
    if root.is_symlink() or root.resolve() != root.absolute() or root.stat().st_uid != os.getuid():
        raise ValueError("unsafe cleanup root")
    for path in root.rglob("*"):
        info = path.lstat()
        if (
            path.is_symlink()
            or path.is_mount()
            or info.st_uid != os.getuid()
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
            or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)
        ):
            raise ValueError("foreign or special cleanup file")
    shutil.rmtree(root)


def verify_cleanup_identity(root, identity):
    if root.exists() or root.is_symlink():
        info = root.lstat()
        if (
            root.is_symlink()
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or identity != {"device": info.st_dev, "inode": info.st_ino}
        ):
            raise ValueError("cleanup allocation was replaced")


def retention(instance, native, storage, guest):
    password = guest["private_bytes"](storage / "repository-password", 65536)
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        member = tarfile.TarInfo("restic-password")
        member.size, member.mode = len(password), 0o600
        archive.addfile(member, io.BytesIO(password))
    program = """set -eu
umask 077
tar -xf - --no-same-owner -C /scratch
export RESTIC_PASSWORD_FILE=/scratch/restic-password RESTIC_REPOSITORY=/repository
export RESTIC_CACHE_DIR=/scratch/cache
restic snapshots --json
restic forget --keep-last 1 --prune >/dev/null
restic check --read-data >/dev/null
restic snapshots --json
"""
    raw = native["call"](
        [
            *instance.docker,
            "run",
            "--rm",
            "-i",
            "--pull=never",
            "--userns=keep-id",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=128",
            "--memory=512m",
            "--tmpfs",
            "/scratch:rw,noexec,nosuid,nodev,size=64m,mode=0700,U",
            "--mount",
            f"type=bind,src={storage / 'repository'},dst=/repository",
            "--entrypoint",
            "sh",
            instance.config["backup_image"],
            "-c",
            program,
        ],
        data=payload.getvalue(),
        timeout=1800,
    )
    decoder = json.JSONDecoder()
    before, end = decoder.raw_decode(raw.decode().lstrip())
    remaining = raw.decode().lstrip()[end:].lstrip()
    after, trailing = decoder.raw_decode(remaining)
    if (
        remaining[trailing:].strip()
        or not isinstance(before, list)
        or not isinstance(after, list)
        or len(before) <= 1
        or len(after) != 1
    ):
        raise ValueError("retention pruning not demonstrated")
    return {
        "complete": True,
        "action": "retention",
        "before": len(before),
        "after": len(after),
        "read_data_verified": True,
        "snapshot_inventory_sha256": hashlib.sha256(
            json.dumps(after, sort_keys=True).encode()
        ).hexdigest(),
    }


def main():
    try:
        request = json.loads(base64.b64decode(sys.argv[1], validate=True))
        result = execute(request)
        if result is not None:
            print(json.dumps(result))
    except Exception:
        print("Private Machine operation refused", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
