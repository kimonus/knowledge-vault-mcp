#!/usr/bin/env python3
"""Experimental Apple host orchestration; execution requires explicit operator opt-in.

Desktop stages fresh private numeric-user volumes through a non-root pinned helper.
Machine stages reviewed source and invokes the unchanged native controller in that VM.
No operation creates/starts/resets a VM, pulls images, or changes global engine selection.
"""

import argparse
import base64
import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import runpy
import secrets
import shlex
import stat
import subprocess
import tarfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
BOUNDARY = runpy.run_path(str(PACKAGE / "apple.py"))
GUEST = runpy.run_path(str(PACKAGE / "apple-guest.py"))
Refused = BOUNDARY["Refused"]
require = BOUNDARY["require"]
HEX = re.compile(r"[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
ALLOCATION = re.compile(r"[0-9a-f]{32}")
LABEL = "io.knowledge-vault.apple-allocation"
OWNER = "io.knowledge-vault.apple-owner"
ROLE_FILES = {
    10001: {"database-url", "token-pepper", "bootstrap-tokens"},
    999: {"postgres-password"},
    101: {"tls-cert.pem", "tls-key.pem"},
}
LIMIT = 8 * 1024 * 1024


def call(argv, *, data=None, timeout=60):
    try:
        result = subprocess.run(  # noqa: S603 - fixed CLI operations, no shell
            argv, input=data, capture_output=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("Selected-engine operation unavailable or interrupted") from None
    require(result.returncode == 0, "Selected-engine operation failed")
    require(len(result.stdout) <= 1024 * 1024, "Selected-engine response exceeds limit")
    return result.stdout


def source_package(repository, source, run=call, expected_manifest=None):
    """Read only immutable allowlisted Git blobs; no credentials, model or working files."""
    require(SHA.fullmatch(source) is not None, "Pin a full source commit")
    if not (Path(repository) / ".git").exists() and (Path(repository) / "SOURCE.json").exists():
        return installed_source_package(Path(repository), source, expected_manifest)
    rows = run(
        [
            "git",
            "--no-replace-objects",
            "-C",
            str(repository),
            "ls-tree",
            "-rz",
            source,
            "deploy/standalone",
            "src/knowledge_vault/embeddings/manifest.py",
        ]
    )
    inventory, contents, total = {}, {}, 0
    for row in rows.split(b"\0"):
        if not row:
            continue
        metadata, raw_name = row.split(b"\t", 1)
        mode, kind, oid = metadata.decode().split()
        name = raw_name.decode()
        require(
            kind == "blob" and mode in {"100644", "100755"} and GUEST["relative"](name),
            "Unsafe source package entry",
        )
        raw = run(["git", "--no-replace-objects", "-C", str(repository), "cat-file", "blob", oid])
        total += len(raw)
        require(total <= LIMIT and len(contents) < 256, "Source package exceeds limit")
        contents[name] = raw
        inventory[name] = hashlib.sha256(raw).hexdigest()
    require(
        {
            "deploy/standalone/docker.py",
            "deploy/standalone/podman-engine.py",
            "src/knowledge_vault/embeddings/manifest.py",
        }
        <= set(contents),
        "Native source package is incomplete",
    )
    return pack_source(contents, inventory, source)


def installed_source_package(repository, source, expected_manifest):
    """Use exact verified installed package bytes, never fall back after Git failure.

    SOURCE.json records bytes and declared source; outer release trust verification is separate.
    """
    require(repository.resolve() == repository.absolute(), "Installed source root contains links")
    manifest_path = repository / "SOURCE.json"
    require(
        not manifest_path.is_symlink() and manifest_path.stat().st_size <= 1024 * 1024,
        "Unsafe installed source inventory",
    )
    raw_manifest = manifest_path.read_bytes()
    require(
        isinstance(expected_manifest, str)
        and HEX.fullmatch(expected_manifest)
        and hashlib.sha256(raw_manifest).hexdigest() == expected_manifest,
        "Pin the installed SOURCE.json digest from the verified distribution",
    )
    manifest = json.loads(raw_manifest)
    require(
        manifest.get("source") == source
        and manifest.get("kind") == "standalone-source"
        and manifest.get("signed_release") is False
        and isinstance(manifest.get("files"), dict)
        and 1 <= len(manifest["files"]) <= 512,
        "Installed source identity differs",
    )
    actual, contents, inventory, total = set(), {}, {}, 0
    for path in repository.rglob("*"):
        require(
            not path.is_symlink() and not path.is_mount(),
            "Installed source contains links or mounts",
        )
        if path.is_dir():
            continue
        name = path.relative_to(repository).as_posix()
        require(
            path.is_file() and path.stat().st_nlink == 1, "Installed source contains special files"
        )
        actual.add(name)
        if name == "SOURCE.json":
            continue
        total += path.stat().st_size
        require(
            total <= LIMIT and name in manifest["files"], "Installed source exceeds exact inventory"
        )
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        require(digest == manifest["files"][name], "Installed source bytes differ")
        if GUEST["relative"](name):
            contents[name], inventory[name] = raw, digest
    require(
        actual == set(manifest["files"]) | {"SOURCE.json"}
        and {
            "deploy/standalone/docker.py",
            "deploy/standalone/podman-engine.py",
            "src/knowledge_vault/embeddings/manifest.py",
        }
        <= set(contents),
        "Installed source is incomplete or has extra files",
    )
    return pack_source(contents, inventory, source)


def pack_source(contents, inventory, source):
    require(1 <= len(contents) <= 256, "Source inventory exceeds guest limit")
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, raw in sorted(contents.items()):
            item = tarfile.TarInfo(name)
            item.mode, item.size = 0o600, len(raw)
            archive.addfile(item, io.BytesIO(raw))
    raw = output.getvalue()
    require(len(raw) <= LIMIT, "Source archive exceeds limit")
    return raw, {
        "source": source,
        "archive_sha256": hashlib.sha256(raw).hexdigest(),
        "files": inventory,
    }


def save(path, document):
    temporary = path.with_name(path.name + "-pending-" + secrets.token_hex(8))
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as output:
        json.dump(document, output, sort_keys=True)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def locked(directory):
    directory = BOUNDARY["private_path"](directory, directory=True)
    fd = os.open(
        directory / ".apple-operation.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and info.st_mode & 0o077 == 0,
            "Unsafe operation lock",
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("Another Apple operation holds this state lock") from None
        yield directory
    finally:
        os.close(fd)


class Session:
    def __init__(self, directory, adapter, *, execute=False, run=call, guard=None):
        require(execute is True, "Mutating orchestration requires explicit --execute")
        self.directory = BOUNDARY["private_path"](directory, directory=True)
        self.adapter, self.run = adapter, run
        self.host_guard = guard or BOUNDARY["host_guard"]
        self.path = self.directory / "apple-operation.json"
        self.fence()

    def fence(self):
        self.host_guard()
        observation = self.adapter.inspect(self.run)
        self.identity = BOUNDARY["bind_state"](self.directory, observation)
        self.observation = observation
        self.guest_home = None
        if isinstance(self.adapter, BOUNDARY["PodmanMachine"]):
            program = (
                "import json,os; from pathlib import Path; "
                "print(json.dumps({'home':str(Path.home().resolve()),"
                "'uid':os.getuid(),'gid':os.getgid()}))"
            )
            home = json.loads(
                self.run(
                    [
                        "podman",
                        "machine",
                        "ssh",
                        self.adapter.selection,
                        "python3 -c " + shlex.quote(program),
                    ]
                )
            )
            binding = observation["binding"]
            require(
                set(home) == {"home", "uid", "gid"}
                and home["uid"] == binding["guest_uid"]
                and home["gid"] == binding["guest_gid"]
                and isinstance(home["home"], str)
                and Path(home["home"]).is_absolute()
                and len(home["home"]) <= 4096
                and not any(c in home["home"] for c in "\n\r\0"),
                "Guest home identity unavailable",
            )
            self.guest_home = home["home"]
        if hasattr(self, "record"):
            require(self.record["binding"] == self.identity, "Operation belongs to another engine")
            require(self.record["guest_home"] == self.guest_home, "Guest home changed")

    def load(self):
        path = BOUNDARY["private_path"](self.path)
        require(path.stat().st_size <= 1024 * 1024, "Operation journal exceeds limit")
        self.record = json.loads(path.read_bytes())
        require(
            set(self.record)
            == {
                "schema_version",
                "allocation",
                "binding",
                "source",
                "archive_sha256",
                "files",
                "phase",
                "volumes",
                "last_operation",
                "guest_home",
                "dispatch_id",
            }
            and type(self.record["schema_version"]) is int
            and self.record["schema_version"] == 1
            and ALLOCATION.fullmatch(self.record["allocation"]) is not None
            and SHA.fullmatch(self.record["source"]) is not None
            and HEX.fullmatch(self.record["archive_sha256"]) is not None
            and HEX.fullmatch(self.record["binding"]) is not None
            and (
                self.record["dispatch_id"] is None
                or ALLOCATION.fullmatch(self.record["dispatch_id"]) is not None
            )
            and isinstance(self.record["files"], dict)
            and 1 <= len(self.record["files"]) <= 256
            and all(
                GUEST["relative"](name) and HEX.fullmatch(digest)
                for name, digest in self.record["files"].items()
            )
            and isinstance(self.record["volumes"], dict)
            and set(self.record["volumes"]) <= {str(uid) for uid in ROLE_FILES}
            and all(
                name == f"kvapple-{self.record['allocation']}-{identity}"
                for identity, name in self.record["volumes"].items()
            )
            and self.record["phase"]
            in {
                "planned",
                "in-progress",
                "interrupted",
                "ready",
                "allocating-volume",
                "volume-owned",
                "transferring",
                "reconciled",
                "cleaning",
                "cleaned",
            }
            and self.record["last_operation"]
            in {
                "prepare",
                "stage",
                "init",
                "start",
                "stop",
                "status",
                "verify",
                "recreate",
                "rotate-token",
                "recover",
                "desktop-credentials",
                "desktop-reconcile",
                "desktop-cleanup",
                "reconcile",
                "repository",
                "backup",
                "upgrade",
            },
            "Invalid operation journal",
        )
        self.fence()

    def create(self, source_record):
        require(not self.path.exists(), "An allocation already exists; inspect/reconcile it")
        self.record = {
            "schema_version": 1,
            "allocation": secrets.token_hex(16),
            "binding": self.identity,
            **source_record,
            "phase": "planned",
            "volumes": {},
            "last_operation": "prepare",
            "guest_home": self.guest_home,
            "dispatch_id": None,
        }
        self.phase("planned", "prepare")

    def phase(self, phase, operation):
        self.record.update(phase=phase, last_operation=operation)
        save(self.path, self.record)

    def effect(self, argv, *, data=None, timeout=60):
        # Fence immediately before every effect, even later in one long recovery.
        self.fence()
        return self.run(argv, data=data, timeout=timeout)

    def machine(self, operation, *, archive=None, action=None, options=None, password=None):
        require(isinstance(self.adapter, BOUNDARY["PodmanMachine"]), "Named Machine required")
        if operation == "controller":
            extra = self.directory / "machine-extra.json"
            if extra.exists() or extra.is_symlink():
                document = json.loads(BOUNDARY["private_path"](extra).read_bytes())
                require(
                    action == "status" or document.get("phase") == "complete",
                    "Recover the pending Machine data operation first",
                )
            GUEST["controller_arguments"](action, options)
            require(
                action == "status" or self.record["phase"] == "ready",
                "Uncertain lifecycle outcome; status and reconciliation required",
            )
        require(
            operation in {"stage", "controller", "reconcile", "repository"},
            "Unknown Machine operation",
        )
        if operation == "repository":
            require(
                self.record["phase"] == "ready" and self.record["dispatch_id"] is None,
                "Uncertain lifecycle outcome; status and reconciliation required",
            )
            require(
                isinstance(password, bytes) and 16 <= len(password) <= 65536,
                "An existing private repository password of 16 to 65536 bytes is required",
            )
        else:
            require(password is None, "Password transfer is restricted to repository preparation")
        if operation == "stage":
            require(
                self.record["dispatch_id"] is None, "Source replay cannot clear a lifecycle intent"
            )
        observational = operation == "controller" and action == "status"
        uncertain = self.record["phase"] in {"interrupted", "in-progress"}
        binding = self.observation["binding"]
        request = {
            key: self.record[key] for key in ("allocation", "source", "archive_sha256", "files")
        }
        request.update(
            operation=operation,
            uid=binding["guest_uid"],
            gid=binding["guest_gid"],
            guest_engine=binding["guest_engine"],
            guest_home=self.guest_home,
        )
        if archive is not None:
            require(
                hashlib.sha256(archive).hexdigest() == self.record["archive_sha256"],
                "Source replay differs from the original allocation",
            )
            request["archive"] = base64.b64encode(archive).decode()
        if password is not None:
            request["repository_password"] = base64.b64encode(password).decode()
        if action is not None:
            request.update(action=action, options=options)
        if operation == "reconcile":
            require(self.record["dispatch_id"] is not None, "No uncertain dispatch to reconcile")
            request["dispatch_id"] = self.record["dispatch_id"]
        elif operation in {"controller", "repository"}:
            request["dispatch_id"] = secrets.token_hex(16)
            if not observational:
                self.record["dispatch_id"] = request["dispatch_id"]
        if not observational:
            self.phase("in-progress", action or operation)
        program = (PACKAGE / "apple-guest.py").read_text()
        try:
            raw = self.effect(
                [
                    "podman",
                    "machine",
                    "ssh",
                    self.adapter.selection,
                    "python3 -c " + shlex.quote(program),
                ],
                data=json.dumps(request).encode(),
                timeout=1900,
            )
            result = json.loads(raw)
            native = result.pop("native", None)
            dispatch_id = result.pop("dispatch_id", None)
            require(
                result
                == {
                    "allocation": request["allocation"],
                    "source": request["source"],
                    "archive_sha256": request["archive_sha256"],
                    "guest_uid": binding["guest_uid"],
                    "guest_gid": binding["guest_gid"],
                    "operation": operation,
                    "complete": True,
                },
                "Guest completion receipt differs",
            )
            if operation in {"controller", "reconcile", "repository"}:
                keys = set(native) if isinstance(native, dict) else set()
                require(
                    dispatch_id == request["dispatch_id"]
                    and isinstance(native, dict)
                    and keys
                    in (
                        {"healthy", "generation"},
                        {"healthy", "generation", "repository_binding"},
                    )
                    and type(native["healthy"]) is bool
                    and type(native["generation"]) is int
                    and native["generation"] >= 0
                    and (
                        "repository_binding" not in native
                        or (
                            isinstance(native["repository_binding"], str)
                            and HEX.fullmatch(native["repository_binding"]) is not None
                        )
                    )
                    and (
                        (operation != "repository" and action not in {"backup", "upgrade"})
                        or "repository_binding" in native
                    ),
                    "Native lifecycle receipt is incomplete",
                )
                if not observational:
                    require(native["healthy"] is True, "Native recovery remains incomplete")
        except Exception:
            if not observational:
                self.phase("interrupted", action or operation)
            raise
        if not observational:
            self.record["dispatch_id"] = None
            self.phase("ready", action or operation)
        return {
            "operation": operation,
            "complete": True,
            "runtime_acceptance": "unverified",
            "uncertain": uncertain if observational else False,
        }

    def volume(self, name):
        self.fence()
        records = json.loads(
            self.run(["docker", "--context", self.adapter.selection, "volume", "inspect", name])
        )
        require(len(records) == 1, "Expected one owned volume")
        info = records[0]
        require(
            info["Name"] == name
            and info["Scope"] == "local"
            and info["Labels"].get(LABEL) == self.record["allocation"]
            and info["Labels"].get(OWNER) == self.identity,
            "Volume ownership or engine identity differs",
        )
        return info

    def desktop_credentials(self, image, credentials):
        require(isinstance(self.adapter, BOUNDARY["DockerDesktop"]), "Desktop context required")
        self.inspect_helper(image)
        require(set(credentials) == set().union(*ROLE_FILES.values()), "Unexpected credential set")
        for identity, names in ROLE_FILES.items():
            name = f"kvapple-{self.record['allocation']}-{identity}"
            if str(identity) not in self.record["volumes"]:
                self.phase("allocating-volume", "desktop-credentials")
                # Names are random allocation identities, never ambient/prefix-owned resources.
                listed = self.effect(
                    [
                        "docker",
                        "--context",
                        self.adapter.selection,
                        "volume",
                        "ls",
                        "--filter",
                        "name=" + name,
                        "--format",
                        "{{.Name}}",
                    ]
                )
                require(
                    not listed.strip(), "A planned fresh volume already exists; reconcile first"
                )
                self.effect(
                    [
                        "docker",
                        "--context",
                        self.adapter.selection,
                        "volume",
                        "create",
                        "--label",
                        LABEL + "=" + self.record["allocation"],
                        "--label",
                        OWNER + "=" + self.identity,
                        name,
                    ]
                )
                self.volume(name)
                self.record["volumes"][str(identity)] = name
                self.phase("volume-owned", "desktop-credentials")
            name = self.record["volumes"][str(identity)]
            self.volume(name)
            payload = {
                "allocation": self.record["allocation"],
                "files": {key: credentials[key] for key in sorted(names)},
            }
            require(
                len(json.dumps(payload).encode()) <= 1024 * 1024, "Credential channel exceeds limit"
            )
            self.phase("transferring", "desktop-credentials")
            try:
                result = json.loads(
                    self.effect(
                        [
                            "docker",
                            "--context",
                            self.adapter.selection,
                            "run",
                            "--rm",
                            "-i",
                            "--pull=never",
                            "--name",
                            name + "-handoff",
                            "--label",
                            LABEL + "=" + self.record["allocation"],
                            "--label",
                            OWNER + "=" + self.identity,
                            "--user",
                            f"{identity}:{identity}",
                            "--network=none",
                            "--read-only",
                            "--cap-drop=ALL",
                            "--pids-limit=32",
                            "--memory=128m",
                            "--security-opt=no-new-privileges",
                            "--mount",
                            f"type=volume,src={name},dst=/handoff/{identity}",
                            image,
                        ],
                        data=json.dumps(payload).encode(),
                    )
                )
                require(
                    result
                    == {
                        "allocation": self.record["allocation"],
                        "uid": identity,
                        "files": len(names),
                        "private": True,
                    },
                    "Private handoff receipt differs",
                )
            except Exception:
                self.phase("interrupted", "desktop-credentials")
                raise
        self.phase("ready", "desktop-credentials")
        return {"credential_volumes": len(ROLE_FILES), "runtime_acceptance": "unverified"}

    def inspect_helper(self, reference):
        require(
            isinstance(reference, str)
            and re.fullmatch(r"(?:sha256:|[^\s@]+@sha256:)[0-9a-f]{64}", reference),
            "Pin the helper image identity",
        )
        self.fence()
        records = json.loads(
            self.run(["docker", "--context", self.adapter.selection, "image", "inspect", reference])
        )
        require(len(records) == 1, "Expected one native helper image")
        info = records[0]
        require(
            info["Os"] == "linux"
            and info["Architecture"] == "arm64"
            and (
                info["Id"] == reference
                if reference.startswith("sha256:")
                else reference in info["RepoDigests"]
            )
            and info["Config"]["User"] == "10001:10001"
            and info["Config"]["Entrypoint"] == ["python3", "/opt/apple-handoff.py"]
            and (info["Config"].get("Labels") or {}).get("io.knowledge-vault.apple-handoff")
            == "v1",
            "Helper image configuration differs from the native non-root handoff contract",
        )
        return info["Id"]

    def reconcile_desktop_volumes(self):
        require(isinstance(self.adapter, BOUNDARY["DockerDesktop"]), "Desktop context required")
        for identity in ROLE_FILES:
            name = f"kvapple-{self.record['allocation']}-{identity}"
            listed = self.effect(
                [
                    "docker",
                    "--context",
                    self.adapter.selection,
                    "volume",
                    "ls",
                    "--filter",
                    "name=" + name,
                    "--format",
                    "{{.Name}}",
                ]
            )
            names = listed.decode().splitlines()
            require(names in ([], [name]), "Unexpected allocation volume inventory")
            if names:
                self.volume(name)
                self.record["volumes"][str(identity)] = name
            else:
                self.record["volumes"].pop(str(identity), None)
        self.phase("reconciled", "desktop-reconcile")
        return {"owned_volumes": len(self.record["volumes"]), "ready": False}

    def cleanup_desktop_volumes(self):
        require(isinstance(self.adapter, BOUNDARY["DockerDesktop"]), "Desktop context required")
        self.phase("cleaning", "desktop-cleanup")
        for identity, name in list(self.record["volumes"].items()):
            require(
                name == f"kvapple-{self.record['allocation']}-{identity}", "Invalid recorded volume"
            )
            self.volume(name)
            clients = self.effect(
                [
                    "docker",
                    "--context",
                    self.adapter.selection,
                    "ps",
                    "-aq",
                    "--filter",
                    "volume=" + name,
                ]
            )
            require(
                not clients.strip(),
                "Owned volume has consumers; stop/inspect exact resources first",
            )
            self.volume(name)
            self.effect(["docker", "--context", self.adapter.selection, "volume", "rm", name])
            del self.record["volumes"][identity]
            self.phase("cleaning", "desktop-cleanup")
        self.phase("cleaned", "desktop-cleanup")
        return {"owned_volumes": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--engine", choices=["docker-desktop", "podman-machine"], required=True)
    parser.add_argument("--selection", required=True)
    parser.add_argument("--connection")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument(
        "--execute", action="store_true", help="Explicitly authorize these local effects"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    stage = commands.add_parser("stage-source")
    stage.add_argument("repository", type=Path)
    stage.add_argument("source")
    stage.add_argument(
        "--source-manifest-sha256",
        help="Verified distribution SOURCE.json digest for installed packages",
    )
    credentials = commands.add_parser("stage-desktop-credentials")
    credentials.add_argument("--helper-image", required=True)
    credentials.add_argument("--credentials", type=Path, required=True)
    for command in ("desktop-reconcile", "desktop-cleanup", "status"):
        commands.add_parser(command)
    commands.add_parser("machine-reconcile")
    repository = commands.add_parser("machine-repository")
    repository.add_argument("--password-file", type=Path, required=True)
    lifecycle = commands.add_parser("machine-controller")
    lifecycle.add_argument(
        "action",
        choices=[
            "init",
            "start",
            "stop",
            "status",
            "verify",
            "recreate",
            "rotate-token",
            "recover",
            "backup",
            "upgrade",
        ],
    )
    lifecycle.add_argument("--app-image")
    lifecycle.add_argument("--backup-image")
    lifecycle.add_argument("--gateway-image")
    lifecycle.add_argument("--port", type=int)
    lifecycle.add_argument("--retire-previous", action="store_true")
    lifecycle.add_argument("--init-repository", action="store_true")
    lifecycle.add_argument("--full-profile", action="store_true")
    args = parser.parse_args()
    try:
        with locked(args.state):
            adapter = (
                BOUNDARY["DockerDesktop"](args.selection, args.connection)
                if args.engine == "docker-desktop"
                else BOUNDARY["PodmanMachine"](args.selection, args.connection)
            )
            session = Session(args.state, adapter, execute=args.execute)
            if args.command == "stage-source":
                raw, record = source_package(
                    args.repository, args.source, expected_manifest=args.source_manifest_sha256
                )
                if session.path.exists():
                    session.load()
                    require(
                        all(session.record[key] == value for key, value in record.items()),
                        "Source replay differs",
                    )
                else:
                    session.create(record)
                result = (
                    session.machine("stage", archive=raw)
                    if args.engine == "podman-machine"
                    else {"source_recorded": True}
                )
            else:
                session.load()
                if args.command == "stage-desktop-credentials":
                    root = BOUNDARY["private_path"](args.credentials, directory=True)
                    values = {}
                    for name in set().union(*ROLE_FILES.values()):
                        path = BOUNDARY["private_path"](root / name)
                        require(path.stat().st_size <= 131072, "Private control file exceeds limit")
                        values[name] = path.read_text()
                    result = session.desktop_credentials(args.helper_image, values)
                elif args.command == "desktop-reconcile":
                    result = session.reconcile_desktop_volumes()
                elif args.command == "desktop-cleanup":
                    result = session.cleanup_desktop_volumes()
                elif args.command == "machine-controller":
                    options = {
                        name.replace("_", "-"): getattr(args, name)
                        for name in ("app_image", "backup_image", "gateway_image", "port")
                        if getattr(args, name) is not None
                    }
                    if args.retire_previous:
                        options["retire-previous"] = True
                    if args.init_repository:
                        options["init-repository"] = True
                    if args.full_profile:
                        options["full-profile"] = True
                    result = session.machine("controller", action=args.action, options=options)
                elif args.command == "machine-reconcile":
                    result = session.machine("reconcile")
                elif args.command == "machine-repository":
                    path = BOUNDARY["private_path"](args.password_file)
                    require(path.stat().st_size <= 65536, "Repository password exceeds limit")
                    result = session.machine("repository", password=path.read_bytes())
                else:
                    result = {
                        "phase": session.record["phase"],
                        "last_operation": session.record["last_operation"],
                        "runtime_acceptance": "unverified",
                    }
            print(json.dumps(result, sort_keys=True))
    except Exception as exc:
        parser.exit(1, f"Apple orchestration refused ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
