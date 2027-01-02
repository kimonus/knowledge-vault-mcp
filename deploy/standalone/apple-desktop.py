#!/usr/bin/env python3
"""Selected Docker Desktop adapter over the shared durable lifecycle implementation.

No Linux host predicate is weakened: this adapter enrolls and fences the physical
Mac/Desktop identity independently, then reuses transport-independent lifecycle,
migration, forward-recovery and authenticated TLS checks.
"""

import argparse
import hashlib
import json
import os
import runpy
import secrets
import stat
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ORCH = runpy.run_path(str(PACKAGE / "apple-orchestrate.py"))
NATIVE = runpy.run_path(str(PACKAGE / "docker.py"))
require = ORCH["require"]


def adapter_class(session):
    # Each run_path creates an isolated module namespace. Native calls are routed
    # through the selected Desktop fence, including late recovery/backup calls.
    namespace = NATIVE["Instance"].__init__.__globals__
    namespace["call"] = session.effect

    class Desktop(NATIVE["Instance"]):
        def verify(self, *, worker_after=None):
            super().verify(worker_after=worker_after)
            roles = {
                "api": (10001, "database-url"),
                "worker": (10001, "token-pepper"),
                "db": (999, "postgres-password"),
                "gateway": (101, "tls-key.pem"),
            }
            for service, (uid, filename) in roles.items():
                identifier = self.container(service)
                info = self.inspect("container", identifier)
                runtime = info["HostConfig"]
                require(
                    runtime["ReadonlyRootfs"] is True
                    and set(runtime["CapDrop"]) >= {"ALL"}
                    and any(s.startswith("no-new-privileges") for s in runtime["SecurityOpt"])
                    and not any("unconfined" in s for s in runtime["SecurityOpt"]),
                    "Desktop service runtime security differs",
                )
                require(
                    0
                    < runtime["Memory"]
                    <= (3 * 1024**3 if service in {"api", "worker"} else 1024**3)
                    and 0 < runtime["PidsLimit"] <= 128,
                    "Desktop service bounds differ",
                )
                mounts = [m for m in info["Mounts"] if m["Destination"] == "/run/kv-secrets"]
                require(
                    len(mounts) == 1 and mounts[0]["RW"] is False,
                    "Desktop credential mount is not read-only",
                )
                mode = (
                    session.effect(
                        [
                            *self.docker,
                            "exec",
                            identifier,
                            "stat",
                            "-c",
                            "%u:%g:%a",
                            "/run/kv-secrets/" + filename,
                        ]
                    )
                    .decode()
                    .strip()
                )
                require(mode == f"{uid}:{uid}:600", "Private credential numeric ownership differs")
                status = session.effect(
                    [*self.docker, "exec", identifier, "cat", "/proc/self/status"]
                )
                security = dict(
                    line.split(":", 1) for line in status.decode().splitlines() if ":" in line
                )
                require(
                    security.get("NoNewPrivs", "").strip() == "1"
                    and security.get("Seccomp", "").strip() == "2"
                    and int(security.get("CapEff", "1").strip(), 16) == 0,
                    "Guest kernel security enforcement differs",
                )
                for filename, maximum in (
                    ("memory.max", runtime["Memory"]),
                    ("pids.max", runtime["PidsLimit"]),
                ):
                    value = session.effect(
                        [*self.docker, "exec", identifier, "cat", "/sys/fs/cgroup/" + filename]
                    ).strip()
                    require(
                        value.isdigit() and 0 < int(value) <= maximum,
                        "Guest cgroup bounds are not enforced",
                    )
                if self.config.get("model_dir") and service in {"api", "worker"}:
                    expected = {
                        f"/models/{self.config['model_manifest_sha256']}",
                        "/model-manifest.json",
                    }
                    observed = {
                        m["Destination"]
                        for m in info["Mounts"]
                        if m["Destination"] in expected and m["RW"] is False
                    }
                    require(observed == expected, "Guest model mounts differ")
                    session.effect(
                        [
                            *self.docker,
                            "exec",
                            identifier,
                            "python",
                            "-c",
                            "from pathlib import Path; "
                            "from knowledge_vault.embeddings.manifest import "
                            "verify_model_manifest; import sys; "
                            "verify_model_manifest(Path(sys.argv[1]),Path(sys.argv[2]),"
                            "expected_digest=sys.argv[3],dimensions=384)",
                            f"/models/{self.config['model_manifest_sha256']}",
                            "/model-manifest.json",
                            self.config["model_manifest_sha256"],
                        ],
                        timeout=600,
                    )

        def compose(self, *args, timeout=300, image=None):
            self.check_model()
            config = self.config
            generation = config["credential_volume"]
            credentials = config["desktop_generations"][generation]
            journal = session.directory / "desktop-generations" / generation
            child = ORCH["Session"](journal, session.adapter, execute=True)
            child.load()
            require(child.record["volumes"] == credentials, "Credential allocation changed")
            for name in credentials.values():
                child.volume(name)
            environment = {
                "KV_APP_IMAGE": image or config["app_image"],
                "KV_GATEWAY_IMAGE": config["gateway_image"],
                "KV_SECRETS_DIR": str(self.secret_dir),
                "KV_MODEL_DIR": config.get("model_dir") or "",
                "KV_MODEL_MANIFEST": config.get("model_manifest_path") or "",
                "KV_MODEL_ID": config.get("model_manifest_sha256") or "",
            }
            env = self.path / "desktop.env"
            # Compose env-file syntax has quoting rules; refuse ambiguous paths.
            require(
                all(not any(c in str(v) for c in "\n\r\0'$") for v in environment.values()),
                "Unsupported Desktop path",
            )
            NATIVE["atomic_private"](
                env, "".join(f"{k}='{v}'\n" for k, v in environment.items()).encode()
            )
            base = [*self.docker, "compose", "--env-file", str(env), "-p", config["project"]]
            files = ["-f", str(PACKAGE / "compose.yaml")]
            if config.get("model_dir"):
                files += ["-f", str(PACKAGE / "compose.full.yaml")]
            with NATIVE["clean_compose_environment"]():
                document = json.loads(
                    session.effect([*base, *files, "--profile", "*", "config", "--format", "json"])
                )
            for service, uid in (
                ("api", "10001"),
                ("worker", "10001"),
                ("migrate", "10001"),
                ("db", "999"),
                ("gateway", "101"),
            ):
                spec = document["services"][service]
                spec["pull_policy"] = "never"
                spec["labels"] = {
                    **spec.get("labels", {}),
                    ORCH["LABEL"]: session.record["allocation"],
                    ORCH["OWNER"]: session.identity,
                }
                mounts = [
                    m for m in spec["volumes"] if not m["target"].startswith("/run/kv-secrets")
                ]
                mounts.append(
                    {
                        "type": "volume",
                        "source": "credentials" + uid,
                        "target": "/run/kv-secrets",
                        "read_only": True,
                    }
                )
                spec["volumes"] = mounts
                if service in {"api", "worker"}:
                    spec["environment"]["KNOWLEDGE_VAULT_PUBLIC_BASE_URL"] = (
                        f"https://localhost:{config['port']}"
                    )
                if service == "worker":
                    spec["environment"]["KNOWLEDGE_VAULT_MAINTENANCE_INTERVAL_SECONDS"] = "10"
            document["services"]["gateway"]["ports"] = [
                {
                    "target": 8443,
                    "published": str(config["port"]),
                    "host_ip": "127.0.0.1",
                    "protocol": "tcp",
                }
            ]
            document["volumes"] = {
                "database": {"external": True, "name": config["database_volume"]},
                **{
                    "credentials" + uid: {"external": True, "name": name}
                    for uid, name in credentials.items()
                },
            }
            generated = self.path / "desktop-compose.json"
            NATIVE["atomic_private"](generated, json.dumps(document).encode())
            with NATIVE["clean_compose_environment"]():
                return session.effect([*base, "-f", str(generated), *args], timeout=timeout)

        def repository(self, action, repository, password_file, snapshot=""):
            # Desktop sharing is not a numeric ownership guarantee. Observe it
            # with the exact backup image before using the shared native protocol.
            repository = NATIVE["private_directory"](repository)
            observed = (
                session.effect(
                    [
                        *self.docker,
                        "run",
                        "--rm",
                        "--pull=never",
                        "--network=none",
                        "--read-only",
                        "--cap-drop=ALL",
                        "--security-opt=no-new-privileges",
                        "--pids-limit=16",
                        "--memory=64m",
                        "--user",
                        f"{os.getuid()}:{os.getgid()}",
                        "--mount",
                        f"type=bind,src={repository},dst=/repository,readonly",
                        "--entrypoint",
                        "/usr/bin/stat",
                        self.config["backup_image"],
                        "-c",
                        "%u:%g:%a",
                        "/repository",
                    ]
                )
                .decode()
                .strip()
            )
            require(
                observed == f"{os.getuid()}:{os.getgid()}:700",
                "Desktop repository sharing does not preserve private numeric ownership",
            )
            if action == "retention":
                password = NATIVE["read_private"](password_file)
                require(
                    16 <= len(password) <= 65536, "Private bounded repository password required"
                )
                script = (
                    "set -eu; umask 077; cat > /scratch/password; "
                    "export RESTIC_PASSWORD_FILE=/scratch/password RESTIC_REPOSITORY=/repository "
                    "RESTIC_CACHE_DIR=/scratch/cache; restic snapshots --json; "
                    "restic forget --keep-last 1 --prune >/dev/null; "
                    "restic check --read-data >/dev/null; restic snapshots --json"
                )
                output = (
                    session.effect(
                        [
                            *self.docker,
                            "run",
                            "--rm",
                            "-i",
                            "--pull=never",
                            "--network=none",
                            "--read-only",
                            "--cap-drop=ALL",
                            "--security-opt=no-new-privileges",
                            "--pids-limit=64",
                            "--memory=2g",
                            "--user",
                            f"{os.getuid()}:{os.getgid()}",
                            "--tmpfs",
                            f"/scratch:uid={os.getuid()},gid={os.getgid()},mode=0700,size=1073741824",
                            "--tmpfs",
                            "/tmp:mode=1777,size=67108864",  # noqa: S108 - isolated container tmpfs
                            "--mount",
                            f"type=bind,src={repository},dst=/repository",
                            "--entrypoint",
                            "/bin/bash",
                            self.config["backup_image"],
                            "-c",
                            script,
                        ],
                        data=password,
                        timeout=1800,
                    )
                    .decode()
                    .splitlines()
                )
                rows = [json.loads(row) for row in output if row.startswith("[")]
                require(
                    len(rows) == 2 and len(rows[0]) > 1 and len(rows[1]) == 1,
                    "Retention did not prune the disposable repository",
                )
                return "retention-verified"
            return super().repository(action, repository, password_file, snapshot)

    def seed(instance, payload):
        generation = instance.config["operation"].get("desktop_candidate")
        native_generation = instance.config["operation"].get(
            "candidate_generation", instance.config["credential_generation"]
        )
        if (
            generation is None
            or instance.config["operation"].get("desktop_candidate_for") != native_generation
        ):
            generation = secrets.token_hex(16)
            instance.phase(
                "desktop-credential-intent",
                desktop_candidate=generation,
                desktop_candidate_for=native_generation,
            )
        parent = session.directory / "desktop-generations"
        if not parent.exists():
            parent.mkdir(mode=0o700)
            NATIVE["sync_directory"](session.directory)
        NATIVE["private_directory"](parent)
        directory = parent / generation
        if not directory.exists():
            directory.mkdir(mode=0o700)
            NATIVE["sync_directory"](parent)
        # Child enrollment is explicit and bound to the already enrolled parent.
        if not (directory / "apple-binding.json").exists():
            ORCH["BOUNDARY"]["bind_state"](directory, session.observation, enroll=True)
        child = ORCH["Session"](directory, session.adapter, execute=True)
        if child.path.exists():
            child.load()
        else:
            child.create(
                {key: session.record[key] for key in ("source", "archive_sha256", "files")}
            )
        child.desktop_credentials(
            instance.config["helper_image"],
            {k: v for k, v in payload.items() if k != "device-token"},
        )
        instance.config.setdefault("desktop_generations", {})[generation] = child.record["volumes"]
        instance.save()
        return generation

    namespace["seed_credentials"] = seed
    return Desktop, seed


def initialize(session, args, cls, seed):
    existing = session.directory / "instance"
    require(
        not existing.exists()
        or (NATIVE["private_directory"](existing) and not any(existing.iterdir())),
        "Fresh Desktop instance required; cleanup partial initialization before a new fixture",
    )
    require(1024 <= args.port <= 65535, "Choose an unprivileged port")
    for image in (args.app_image, args.backup_image, args.gateway_image, NATIVE["DB_IMAGE"]):
        ORCH["BOUNDARY"]["inspect_image"](session.adapter, image, session.run)
    session.inspect_helper(args.helper_image)
    model_info = None
    if args.model_dir:
        require(
            args.model_manifest is not None and args.model_manifest_sha256 is not None,
            "Full Desktop profile requires a pinned manifest",
        )
        model_info = NATIVE["verify_host_model"](
            args.model_dir, args.model_manifest, args.model_manifest_sha256
        )
    path = session.directory / "instance"
    path.mkdir(mode=0o700, exist_ok=True)
    generation = secrets.token_hex(16)
    config = {
        "project": "kvapple" + session.record["allocation"],
        "context": session.adapter.selection,
        "engine_id": session.observation["binding"]["daemon"],
        "app_image": args.app_image,
        "backup_image": args.backup_image,
        "gateway_image": args.gateway_image,
        "helper_image": args.helper_image,
        "port": args.port,
        "credential_generation": generation,
        "state": "initializing",
        "operation": {
            "id": secrets.token_hex(16),
            "kind": "restore" if args.action == "restore" else "init",
            "phase": "planned",
        },
        "model_dir": str(args.model_dir.resolve()) if args.model_dir else None,
        "model_manifest_path": str(args.model_manifest.resolve()) if model_info else None,
        "model_manifest_sha256": model_info["manifest_sha256"] if model_info else None,
    }
    instance = cls(path, config)
    instance.save()
    (path / "credentials").mkdir(mode=0o700)
    credentials = path / "credentials" / generation
    runpy.run_path(str(PACKAGE / "provision-secrets.py"))["provision"](credentials)
    # Preallocate both files privately so interruption before chmod cannot leave
    # a public-mode partial control that the owned cleanup protocol must refuse.
    for name in ("tls-key.pem", "tls-cert.pem"):
        NATIVE["private_file"](credentials / name, b"")
    session.effect(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:3072",
            "-nodes",
            "-days",
            "365",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(credentials / "tls-key.pem"),
            "-out",
            str(credentials / "tls-cert.pem"),
        ]
    )
    for name in ("tls-key.pem", "tls-cert.pem"):
        (credentials / name).chmod(0o600)
    NATIVE["seal_generation"](credentials)
    config["database_volume"] = instance.fresh_volume(
        NATIVE["DB_IMAGE"], "/var/lib/postgresql/data"
    )
    config["credential_volume"] = seed(instance, instance.credentials())
    if args.action == "restore":
        instance.config["state"] = "restore-in-progress"
        instance.save()
    else:
        instance.complete()
    return instance


def cleanup_plan(session, instance):
    """Validate complete ownership before recording a restartable deletion plan."""
    project = instance.config["project"]
    docker = instance.docker
    containers = {}
    owned_volumes = set()
    for label in ("com.docker.compose.project", "knowledge-vault.instance"):
        identifiers = (
            session.effect(
                [*docker, "ps", "-aq", "--no-trunc", "--filter", f"label={label}={project}"]
            )
            .decode()
            .split()
        )
        require(len(identifiers) <= 64, "Unexpected Desktop container inventory")
        for identifier in identifiers:
            info = instance.inspect("container", identifier)
            require(info["Id"] == identifier, "Container identity changed")
            labels = info["Config"].get("Labels") or {}
            if labels.get("com.docker.compose.project") == project:
                require(
                    labels.get(ORCH["LABEL"]) == session.record["allocation"]
                    and labels.get(ORCH["OWNER"]) == session.identity,
                    "Desktop service ownership differs",
                )
            else:
                intent = next(
                    (
                        i
                        for i in instance.config.get("resource_intents", [])
                        if info.get("Name") == "/" + i["name"]
                    ),
                    None,
                )
                require(intent is not None, "Unrecorded anchor")
                requests = info["HostConfig"].get("Mounts", [])
                require(
                    labels.get("knowledge-vault.instance") == project
                    and info["Config"]["Image"] == intent["image"]
                    and info["HostConfig"]["NetworkMode"] == "none"
                    and len(requests) == 1
                    and requests[0].get("Type") == "volume"
                    and not requests[0].get("Source")
                    and requests[0].get("Target") == intent["destination"]
                    and intent["destination"] == "/var/lib/postgresql/data",
                    "Database allocation ownership differs",
                )
                allocated = [
                    m["Name"]
                    for m in info["Mounts"]
                    if m.get("Type") == "volume" and m.get("Destination") == intent["destination"]
                ]
                require(len(allocated) == 1, "Anchor allocation is incomplete")
                owned_volumes.update(allocated)
            containers[identifier] = info
    require(
        not instance.config.get("database_volume")
        or instance.config["database_volume"] in owned_volumes,
        "Database source-less allocation anchor is required",
    )
    networks = []
    for suffix in ("private", "frontend"):
        name = project + "_" + suffix
        listed = (
            session.effect(
                [*docker, "network", "ls", "--filter", "name=" + name, "--format", "{{.Name}}"]
            )
            .decode()
            .splitlines()
        )
        require(listed in ([], [name]), "Network selection collision")
        if listed:
            info = instance.inspect("network", name)
            require(
                info["Labels"].get("com.docker.compose.project") == project
                and set(info["Containers"]) <= set(containers),
                "Network has unrelated consumers",
            )
            networks.append(name)
    parent = session.directory / "desktop-generations"
    if parent.exists():
        NATIVE["private_directory"](parent)
        children = list(parent.iterdir())
        require(len(children) <= 64, "Too many credential allocations")
        for directory in children:
            require(
                ORCH["ALLOCATION"].fullmatch(directory.name), "Unexpected credential allocation"
            )
            NATIVE["private_directory"](directory)
            # A directory allocated before its enrollment has no engine effects.
            if not (directory / "apple-operation.json").exists():
                continue
            child = ORCH["Session"](directory, session.adapter, execute=True)
            child.load()
            child.reconcile_desktop_volumes()
            owned_volumes.update(child.record["volumes"].values())
    for volume in owned_volumes:
        consumers = (
            session.effect([*docker, "ps", "-aq", "--no-trunc", "--filter", "volume=" + volume])
            .decode()
            .split()
        )
        require(set(consumers) <= set(containers), "Owned volume has unrelated consumers")
    return {
        "binding": session.identity,
        "container": {
            identifier: {"fingerprint": resource_fingerprint("container", info), "phase": "pending"}
            for identifier, info in containers.items()
        },
        "network": {
            name: {
                "fingerprint": resource_fingerprint("network", instance.inspect("network", name)),
                "phase": "pending",
            }
            for name in networks
        },
        "volume": {
            name: {
                "fingerprint": resource_fingerprint("volume", instance.inspect("volume", name)),
                "phase": "pending",
            }
            for name in owned_volumes
        },
    }


def resource_fingerprint(kind, info):
    fields = {
        "container": ("Id", "Name", "Config", "Mounts"),
        "network": ("Id", "Name", "Labels", "Internal", "Driver"),
        "volume": ("Name", "Driver", "Mountpoint", "CreatedAt", "Labels", "Scope", "Options"),
    }
    return hashlib.sha256(
        json.dumps({key: info.get(key) for key in fields[kind]}, sort_keys=True).encode()
    ).hexdigest()


def cleanup(session, instance):
    """Resume exact owned removals, including lost acknowledgments and partial init."""
    plan = instance.config.get("desktop_cleanup")
    if plan is None:
        plan = cleanup_plan(session, instance)
        instance.config["desktop_cleanup"] = plan
        instance.phase("desktop-cleanup")
    require(plan["binding"] == session.identity, "Cleanup binding changed")
    docker = instance.docker
    for kind in ("container", "network", "volume"):
        for name, item in plan[kind].items():
            if item["phase"] == "done":
                continue
            if kind == "container":
                listed = (
                    session.effect([*docker, "ps", "-aq", "--no-trunc", "--filter", "id=" + name])
                    .decode()
                    .splitlines()
                )
            else:
                listed = (
                    session.effect(
                        [*docker, kind, "ls", "--filter", "name=" + name, "--format", "{{.Name}}"]
                    )
                    .decode()
                    .splitlines()
                )
            require(listed in ([], [name]), "Cleanup resource selection changed")
            if not listed:
                require(item["phase"] == "removing", "Unplanned resource disappearance")
            else:
                current = instance.inspect(kind, name)
                require(
                    resource_fingerprint(kind, current) == item["fingerprint"],
                    "Cleanup resource changed",
                )
                if kind == "network":
                    require(not current["Containers"], "Network acquired a consumer")
                elif kind == "volume":
                    require(
                        not session.effect(
                            [*docker, "ps", "-aq", "--filter", "volume=" + name]
                        ).strip(),
                        "Volume acquired a consumer",
                    )
                item["phase"] = "removing"
                instance.save()
                if kind == "container":
                    session.effect([*docker, "stop", "--time", "60", name], timeout=90)
                    require(
                        instance.inspect(kind, name)["State"]["Status"] in {"exited", "created"},
                        "Container failed to stop",
                    )
                    session.effect([*docker, "rm", name])
                else:
                    session.effect([*docker, kind, "rm", name])
            item["phase"] = "done"
            instance.save()
    instance.config["state"] = "cleaned"
    instance.save()
    return {"owned_containers_removed": len(plan["container"]), "host_private_state_retained": True}


def cleanup_host(session):
    """Purge only inventoried private controls after successful resource cleanup."""
    journal = session.directory / "apple-host-cleanup.json"
    if journal.exists():
        record = json.loads(NATIVE["read_private"](journal))
        require(record["binding"] == session.identity, "Host cleanup binding changed")
    else:
        instance = session.directory / "instance"
        config = json.loads(NATIVE["read_private"](instance / "config.json"))
        require(config["state"] == "cleaned", "Remove owned engine resources before host controls")
        entries = []
        for root in (instance, session.directory / "desktop-generations"):
            if not root.exists():
                continue
            paths = [root, *root.rglob("*")]
            require(len(paths) <= 8192, "Host cleanup inventory exceeds limit")
            for path in sorted(paths, key=lambda p: len(p.parts), reverse=True):
                require(
                    host_control_path(path.relative_to(session.directory)),
                    "Host cleanup inventory contains an unrelated path",
                )
                info = path.lstat()
                require(
                    info.st_uid == os.getuid()
                    and info.st_mode & 0o077 == 0
                    and (
                        stat.S_ISDIR(info.st_mode)
                        or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                    ),
                    "Host cleanup requires private owned regular files and directories",
                )
                entries.append(
                    {
                        "path": str(path.relative_to(session.directory)),
                        "device": info.st_dev,
                        "inode": info.st_ino,
                        "directory": stat.S_ISDIR(info.st_mode),
                        "phase": "pending",
                    }
                )
        record = {"binding": session.identity, "entries": entries}
        ORCH["save"](journal, record)
    for item in record["entries"]:
        if item["phase"] == "done":
            continue
        relative = Path(item["path"])
        require(
            relative.parts
            and relative.parts[0] in {"instance", "desktop-generations"}
            and ".." not in relative.parts
            and not relative.is_absolute(),
            "Unsafe cleanup path",
        )
        path = session.directory / relative
        try:
            info = path.lstat()
        except FileNotFoundError:
            require(item["phase"] == "removing", "Unplanned host file disappearance")
        else:
            require(
                info.st_dev == item["device"]
                and info.st_ino == item["inode"]
                and info.st_uid == os.getuid()
                and not stat.S_ISLNK(info.st_mode),
                "Host cleanup identity changed",
            )
            item["phase"] = "removing"
            ORCH["save"](journal, record)
            path.rmdir() if item["directory"] else path.unlink()
            NATIVE["sync_directory"](path.parent)
        item["phase"] = "done"
        ORCH["save"](journal, record)
    return {"private_controls_removed": len(record["entries"]), "binding_receipt_retained": True}


def host_control_path(relative):
    parts = relative.parts
    if parts == ("instance",) or parts == ("desktop-generations",):
        return True
    if parts[0] == "instance":
        if len(parts) == 2:
            return parts[1] in {"config.json", "desktop.env", "desktop-compose.json", "credentials"}
        if (
            len(parts) in {3, 4}
            and parts[1] == "credentials"
            and ORCH["ALLOCATION"].fullmatch(parts[2])
        ):
            return len(parts) == 3 or parts[3] in {*NATIVE["CREDENTIAL_FILES"], "complete.json"}
    if (
        parts[0] == "desktop-generations"
        and len(parts) in {2, 3}
        and ORCH["ALLOCATION"].fullmatch(parts[1])
    ):
        return len(parts) == 2 or parts[2] in {
            "apple-binding.json",
            "apple-operation.json",
            ".apple-operation.lock",
        }
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--execute", action="store_true")
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    restore = commands.add_parser("restore")
    for sub in (init, restore):
        for name in ("app-image", "backup-image", "gateway-image", "helper-image"):
            sub.add_argument("--" + name, required=True)
        sub.add_argument("--port", type=int, default=8443)
        sub.add_argument("--model-dir", type=Path)
        sub.add_argument("--model-manifest", type=Path)
        sub.add_argument("--model-manifest-sha256")
    restore.add_argument("--snapshot", required=True)
    for name in ("start", "stop", "verify", "status", "recreate", "cleanup", "cleanup-host"):
        commands.add_parser(name)
    rotate = commands.add_parser("rotate-token")
    rotate.add_argument("--retire-previous", action="store_true")
    backup = commands.add_parser("backup")
    backup.add_argument("--init-repository", action="store_true")
    upgrade = commands.add_parser("upgrade")
    upgrade.add_argument("--app-image", required=True)
    recovery = commands.add_parser("recover")
    retention = commands.add_parser("retention")
    for sub in (backup, upgrade, recovery, restore, retention):
        sub.add_argument("--repository", type=Path, required=sub is not recovery)
        sub.add_argument("--password-file", type=Path, required=sub is not recovery)
    args = parser.parse_args()
    try:
        with ORCH["locked"](args.state):
            session = ORCH["Session"](
                args.state, ORCH["BOUNDARY"]["DockerDesktop"]("desktop-linux"), execute=args.execute
            )
            session.load()
            # Executed adapter and shared files must match the pinned staged source.
            require(
                {
                    "deploy/standalone/apple-desktop.py",
                    "deploy/standalone/docker.py",
                    "deploy/standalone/apple-orchestrate.py",
                    "deploy/standalone/apple.py",
                }
                <= set(session.record["files"]),
                "Pinned Desktop source is incomplete",
            )
            for name, digest in session.record["files"].items():
                candidate = PACKAGE.parents[1] / name
                require(
                    candidate.is_file()
                    and not candidate.is_symlink()
                    and hashlib.sha256(candidate.read_bytes()).hexdigest() == digest,
                    "Executed source differs from staged exact source",
                )
            cls, seed = adapter_class(session)
            if args.action == "cleanup-host":
                print(json.dumps(cleanup_host(session)))
            elif args.action in {"init", "restore"}:
                if args.action == "restore":
                    require(
                        ORCH["HEX"].fullmatch(args.snapshot) is not None,
                        "Restore requires exact snapshot",
                    )
                instance = initialize(session, args, cls, seed)
                if args.action == "restore":
                    NATIVE["restore_instance"](instance, args)
            else:
                path = args.state / "instance"
                instance = cls(path, json.loads(NATIVE["read_private"](path / "config.json")))
                if args.action == "status":
                    print(
                        json.dumps(
                            {
                                "state": instance.config["state"],
                                "phase": instance.config["operation"]["phase"],
                            }
                        )
                    )
                elif args.action == "stop":
                    instance.compose("stop")
                elif args.action == "recover":
                    instance.recover(args.repository, args.password_file)
                elif args.action == "cleanup":
                    print(json.dumps(cleanup(session, instance)))
                else:
                    require(instance.config["state"] in NATIVE["HEALTHY"], "Recovery required")
                    if args.action == "start":
                        instance.start()
                    elif args.action == "verify":
                        instance.verify()
                    elif args.action == "rotate-token":
                        instance.rotate(retire_previous=args.retire_previous)
                    elif args.action == "upgrade":
                        instance.upgrade(args.app_image, args.repository, args.password_file)
                    elif args.action == "backup":
                        if args.init_repository:
                            require(
                                not any(NATIVE["private_directory"](args.repository).iterdir()),
                                "Repository initialization requires a fresh directory",
                            )
                            instance.repository("init", args.repository, args.password_file)
                        print(
                            json.dumps(
                                {
                                    "snapshot": instance.repository(
                                        "backup", args.repository, args.password_file
                                    )
                                }
                            )
                        )
                    elif args.action == "retention":
                        instance.repository("retention", args.repository, args.password_file)
                    elif args.action == "recreate":
                        instance.begin("recreate")
                        try:
                            instance.quiesce()
                            instance.compose("up", "-d", "--force-recreate", "db")
                            instance.start_runtime(migrate=True, recreate=True)
                            instance.complete()
                        except Exception:
                            instance.fail()
                            raise
    except Exception as exc:
        parser.exit(
            1, f"Desktop operation refused ({type(exc).__name__}); private state retained\n"
        )


if __name__ == "__main__":
    main()
