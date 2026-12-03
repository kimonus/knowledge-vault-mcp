#!/usr/bin/env python3
"""Selected-Machine streaming, fresh restore, reconnect and ownership cleanup.

No image/model downloads, VM allocation/reset, global connection changes or shell input.
Physical macOS acceptance requires execution on separately authorized hardware.
"""

import argparse
import base64
import hashlib
import json
import os
import runpy
import shlex
import subprocess
import tarfile
import tempfile
import threading
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
HOST = runpy.run_path(str(PACKAGE / "apple-orchestrate.py"))
DATA = runpy.run_path(str(PACKAGE / "apple-machine-guest.py"))
BOUNDARY = HOST["BOUNDARY"]
require = HOST["require"]
WIRE_LIMIT = 64 * 1024**3


def fresh(path, owner):
    path = path.absolute()
    BOUNDARY["private_path"](path.parent, directory=True)
    if path.exists() or path.is_symlink():
        BOUNDARY["private_path"](path, directory=True)
        require(
            json.loads(BOUNDARY["private_path"](path / "owner.json").read_bytes()) == owner,
            "Host output belongs to another operation",
        )
    else:
        path.mkdir(mode=0o700)
        write(path / "owner.json", json.dumps(owner, sort_keys=True).encode())
    return BOUNDARY["private_path"](path, directory=True)


def write(path, raw):
    with path.open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    HOST["GUEST"]["sync"](path.parent)


def ssh_argv(session, action, **options):
    session.fence()
    raw = (PACKAGE / "apple-machine-guest.py").read_bytes()
    require(
        hashlib.sha256(raw).hexdigest()
        == session.record["files"].get("deploy/standalone/apple-machine-guest.py"),
        "Machine program differs from staged reviewed source",
    )
    request = {
        key: session.record[key] for key in ("allocation", "source", "archive_sha256", "files")
    }
    binding = session.observation["binding"]
    request.update(
        uid=binding["guest_uid"],
        gid=binding["guest_gid"],
        guest_engine=binding["guest_engine"],
        guest_home=session.guest_home,
        action=action,
        **options,
    )
    encoded = base64.b64encode(json.dumps(request).encode()).decode()
    return [
        "podman",
        "machine",
        "ssh",
        session.adapter.selection,
        "python3 -c " + shlex.quote(raw.decode()) + " " + shlex.quote(encoded),
    ]


def remote(session, action, *, source=None, output=None, producer=None, **options):
    argv = ssh_argv(session, action, **options)
    # File streams avoid holding encrypted repositories or model weights in memory.
    # stderr never reaches public logs; failures disclose only a fixed diagnostic.
    with tempfile.TemporaryFile() as errors:
        if producer is not None:
            process = subprocess.Popen(  # noqa: S603 -- fenced selected Machine, quoted fixed program
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors
            )
            deadline = threading.Timer(2400, process.kill)
            deadline.start()
            try:
                producer(process.stdin)
                process.stdin.close()
                result = process.stdout.read(1024 * 1024 + 1)
                code = process.wait(timeout=2400)
                require(len(result) <= 1024 * 1024 and code == 0, "Private Machine transfer failed")
            except BaseException:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=10)
                raise
            finally:
                deadline.cancel()
        else:
            if output is not None:
                process = subprocess.Popen(  # noqa: S603 -- fenced selected Machine export
                    argv, stdin=source, stdout=subprocess.PIPE, stderr=errors
                )
                deadline = threading.Timer(2400, process.kill)
                deadline.start()
                try:
                    total = 0
                    while chunk := process.stdout.read(1024 * 1024):
                        total += len(chunk)
                        available = os.fstatvfs(output.fileno())
                        require(
                            total <= WIRE_LIMIT
                            and available.f_bavail * available.f_frsize >= 1024**3 + len(chunk),
                            "Export wire/disk bound reached",
                        )
                        output.write(chunk)
                    require(process.wait(timeout=10) == 0, "Private Machine export failed")
                    return None
                finally:
                    deadline.cancel()
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=10)
            result = subprocess.run(  # noqa: S603 -- same selected SSH channel and file descriptors
                argv,
                stdin=source,
                stdout=output or subprocess.PIPE,
                stderr=errors,
                timeout=2400,
                check=False,
            )
            require(result.returncode == 0, "Private Machine operation failed")
            result = result.stdout
    if output is not None:
        return None
    require(
        isinstance(result, bytes) and len(result) <= 1024 * 1024, "Private response exceeds limit"
    )
    return json.loads(result)


def machine_static(machine):
    return {
        key: machine[key]
        for key in ("Name", "Created", "ConfigDir", "SSHConfig", "Rootful", "Rosetta")
    }


def restart(directory, adapter, execute):
    require(execute, "Explicit --execute required")
    BOUNDARY["host_guard"]()
    path = directory / "machine-extra.json"
    previous = json.loads(BOUNDARY["private_path"](path).read_bytes()) if path.exists() else None
    if previous is None or previous.get("phase") == "complete":
        session = HOST["Session"](directory, adapter, execute=True)
        session.load()
        require(session.record["phase"] == "ready", "Resolve pending native dispatch first")
        observed = json.loads(HOST["call"](["podman", "machine", "inspect", adapter.selection]))[0]
        record = {
            "action": "restart",
            "phase": "stopping",
            "binding": session.identity,
            "machine": machine_static(observed),
        }
        HOST["save"](path, record)
    else:
        record = previous
        require(record.get("action") == "restart", "Resume the pending data operation first")
        bound = json.loads(BOUNDARY["private_path"](directory / "apple-binding.json").read_bytes())
        require(record["binding"] == bound["identity"], "Restart binding changed")
    observed = json.loads(HOST["call"](["podman", "machine", "inspect", adapter.selection]))[0]
    require(
        machine_static(observed) == record["machine"], "Named VM identity changed while stopped"
    )
    if record["phase"] == "stopping":
        if observed["State"] == "running":
            session = HOST["Session"](directory, adapter, execute=True)
            session.load()
            HOST["call"](["podman", "machine", "stop", adapter.selection], timeout=300)
        else:
            require(observed["State"] == "stopped", "Machine is in an ambiguous state")
        record["phase"] = "starting"
        HOST["save"](path, record)
    observed = json.loads(HOST["call"](["podman", "machine", "inspect", adapter.selection]))[0]
    require(
        machine_static(observed) == record["machine"], "Named VM identity changed before reconnect"
    )
    if observed["State"] == "stopped":
        HOST["call"](["podman", "machine", "start", adapter.selection], timeout=300)
    else:
        require(observed["State"] == "running", "Machine is in an ambiguous state")
    session = HOST["Session"](directory, adapter, execute=True)
    session.load()
    require(session.identity == record["binding"], "Engine/store changed after restart")
    remote(session, "restart-services")
    record["phase"] = "complete"
    HOST["save"](path, record)
    return {
        "complete": True,
        "action": "restart",
        "same_store": True,
        "physical_power_loss_test": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--selection", required=True)
    parser.add_argument("--connection", required=True)
    parser.add_argument("--execute", action="store_true")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("export-repository", "credentials"):
        commands.add_parser(action).add_argument("--destination", type=Path, required=True)
    importer = commands.add_parser("import-repository")
    importer.add_argument("--export", dest="exported", type=Path, required=True)
    importer.add_argument("--password-file", type=Path, required=True)
    model = commands.add_parser("stage-model")
    model.add_argument("--model-dir", type=Path, required=True)
    model.add_argument("--model-manifest", type=Path, required=True)
    model.add_argument("--model-manifest-sha256", required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("--snapshot", required=True)
    restore.add_argument("--app-image", required=True)
    restore.add_argument("--backup-image", required=True)
    restore.add_argument("--gateway-image")
    restore.add_argument("--port", type=int, default=8443)
    restore.add_argument("--full-profile", action="store_true")
    restore.add_argument("--model-manifest-sha256")
    commands.add_parser("restart")
    commands.add_parser("cleanup")
    commands.add_parser("retention")
    args = parser.parse_args()
    try:
        with HOST["locked"](args.state):
            adapter = BOUNDARY["PodmanMachine"](args.selection, args.connection)
            if args.action == "restart":
                result = restart(args.state, adapter, args.execute)
            else:
                session = HOST["Session"](args.state, adapter, execute=args.execute)
                session.load()
                require(session.record["phase"] == "ready", "Reconcile the native dispatch first")
                journal = args.state / "machine-extra.json"
                identity = {
                    "action": args.action,
                    "binding": session.identity,
                    "allocation": session.record["allocation"],
                    "options": {
                        key: str(value) if isinstance(value, Path) else value
                        for key, value in vars(args).items()
                        if key not in {"execute", "state", "selection", "connection"}
                    },
                }
                if journal.exists():
                    previous = json.loads(BOUNDARY["private_path"](journal).read_bytes())
                    require(
                        previous.get("phase") == "complete"
                        or all(previous.get(key) == value for key, value in identity.items()),
                        "Resume identical interrupted operation first",
                    )
                HOST["save"](journal, {**identity, "phase": "in-progress"})
                if args.action == "export-repository":
                    destination = fresh(args.destination, identity)
                    archive = destination / "repository.tar"
                    if (destination / "export.json").exists():
                        receipt = json.loads(
                            BOUNDARY["private_path"](destination / "export.json").read_bytes()
                        )
                        BOUNDARY["private_path"](archive)
                        require(
                            receipt["source"] == session.record["source"]
                            and receipt["allocation"] == session.record["allocation"]
                            and receipt["archive_size"] == archive.stat().st_size
                            and receipt["archive_sha256"] == DATA["digest"](archive),
                            "Completed export bytes changed",
                        )
                        HOST["save"](journal, {**identity, "phase": "complete"})
                        print(json.dumps(receipt, sort_keys=True))
                        return
                    if archive.exists() or archive.is_symlink():
                        BOUNDARY["private_path"](archive)
                        # Exact owned destination; a failed transfer never replaces foreign files.
                        archive.unlink()
                    with archive.open("xb") as output:
                        os.fchmod(output.fileno(), 0o600)
                        remote(session, args.action, output=output)
                        output.flush()
                        os.fsync(output.fileno())
                    with tarfile.open(archive, "r:") as data:
                        first = data.next()
                        require(
                            first.name == "transfer.json" and first.size <= 16 * 1024**2,
                            "Export manifest differs",
                        )
                        metadata = json.loads(data.extractfile(first).read())["metadata"]
                    result = {
                        "complete": True,
                        "snapshot_ids": metadata["snapshot_ids"],
                        "archive_sha256": DATA["digest"](archive),
                        "archive_size": archive.stat().st_size,
                        "source": session.record["source"],
                        "allocation": session.record["allocation"],
                    }
                    write(destination / "export.json", json.dumps(result, sort_keys=True).encode())
                elif args.action == "import-repository":
                    exported = BOUNDARY["private_path"](args.exported, directory=True)
                    receipt = json.loads(
                        BOUNDARY["private_path"](exported / "export.json").read_bytes()
                    )
                    archive = BOUNDARY["private_path"](exported / "repository.tar")
                    require(
                        archive.stat().st_size == receipt["archive_size"]
                        and DATA["digest"](archive) == receipt["archive_sha256"],
                        "Export bytes changed",
                    )
                    password = BOUNDARY["private_path"](args.password_file)
                    require(
                        16 <= password.stat().st_size <= 65536, "Private import password bounds"
                    )
                    header = (
                        json.dumps(
                            {"password": base64.b64encode(password.read_bytes()).decode()}
                        ).encode()
                        + b"\n"
                    )

                    def import_stream(output):
                        output.write(header)
                        with archive.open("rb") as source:
                            while chunk := source.read(1024 * 1024):
                                output.write(chunk)

                    result = remote(session, args.action, producer=import_stream)
                elif args.action == "stage-model":
                    native = runpy.run_path(str(PACKAGE / "docker.py"))
                    native["verify_host_model"](
                        args.model_dir, args.model_manifest, args.model_manifest_sha256
                    )
                    paths = DATA["tree"](args.model_dir, "model")
                    paths["model-manifest.json"] = args.model_manifest
                    result = remote(
                        session,
                        args.action,
                        producer=lambda output: DATA["send"](
                            paths, output, {"manifest_sha256": args.model_manifest_sha256}
                        ),
                        model_digest=args.model_manifest_sha256,
                    )
                elif args.action == "credentials":
                    destination = fresh(args.destination, identity)
                    payload = remote(session, args.action)
                    require(
                        set(payload) == {"device-token", "tls-cert.pem"},
                        "Client file response differs",
                    )
                    for name, value in payload.items():
                        require(
                            isinstance(value, str) and len(value) <= 131072,
                            "Client file exceeds limit",
                        )
                        if (destination / name).exists() or (destination / name).is_symlink():
                            require(
                                BOUNDARY["private_path"](destination / name).read_bytes()
                                == value.encode(),
                                "Existing client file changed",
                            )
                        else:
                            write(destination / name, value.encode())
                    result = {"complete": True, "private_client_files": True}
                elif args.action == "restore":
                    require(HOST["HEX"].fullmatch(args.snapshot), "Pin complete snapshot ID")
                    require(
                        not args.full_profile
                        or (
                            isinstance(args.model_manifest_sha256, str)
                            and HOST["HEX"].fullmatch(args.model_manifest_sha256)
                        ),
                        "Full restore requires trusted model digest",
                    )
                    options = {
                        name.replace("_", "-"): getattr(args, name)
                        for name in (
                            "app_image",
                            "backup_image",
                            "gateway_image",
                            "port",
                            "snapshot",
                        )
                        if getattr(args, name) is not None
                    }
                    HOST["GUEST"]["controller_arguments"](
                        "init", {key: value for key, value in options.items() if key != "snapshot"}
                    )
                    result = remote(
                        session,
                        args.action,
                        options=options,
                        full_profile=args.full_profile,
                        model_digest=args.model_manifest_sha256,
                    )
                else:
                    result = remote(session, args.action)
                HOST["save"](journal, {**identity, "phase": "complete"})
            print(json.dumps(result, sort_keys=True))
    except Exception as exc:
        parser.exit(
            1,
            f"Private Machine operation refused ({type(exc).__name__}); "
            "retained journal and partial data\n",
        )


if __name__ == "__main__":
    main()
