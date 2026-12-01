#!/usr/bin/env python3
"""Experimental Apple Silicon boundary probes; never start or modify a runtime.

This is deliberately separate from the accepted native Linux lifecycle controller.
Successful preflight establishes identity only, not platform acceptance.
"""

import argparse
import hashlib
import io
import json
import os
import platform
import re
import runpy
import shlex
import socket
import stat
import subprocess
import tarfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

PACKAGE = Path(__file__).resolve().parent
SELECTORS = (
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_API_VERSION",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "CONTAINER_HOST",
    "CONTAINER_CONNECTION",
    "CONTAINER_SSHKEY",
    "DOCKER_DEFAULT_PLATFORM",
    "CONTAINERS_MACHINE_PROVIDER",
)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
HEX = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    """Fixed safe diagnostic; never relay engine output or credential contents."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def call(argv):
    try:
        result = subprocess.run(  # noqa: S603
            argv, capture_output=True, check=False, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("Inspection command unavailable or timed out") from None
    require(result.returncode == 0, "Inspection command failed")
    require(len(result.stdout) <= 1024 * 1024, "Inspection response exceeds limit")
    return result.stdout


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def model_mount_contract(model, manifest, expected_digest, mounts, credentials):
    """Verify local model bytes and explicit guest observations; never repair permissions.

    Host checks alone cannot prove guest mounts. The physical harness must obtain the
    guest observations independently from the selected engine, then repeat after restart.
    Observe the model and manifest bind separately using the unchanged full profile;
    manifest_sha256 is the digest read from the mounted guest manifest.
    """
    require(HEX.fullmatch(expected_digest) is not None, "Pin the trusted model manifest digest")
    verify = runpy.run_path(str(PACKAGE.parents[1] / "src/knowledge_vault/embeddings/manifest.py"))[
        "verify_model_manifest"
    ]
    result = verify(Path(model), Path(manifest), expected_digest=expected_digest)
    require(set(mounts) == {"api", "worker"}, "Observe both model mounts")
    for mount in mounts.values():
        require(
            set(mount)
            == {
                "destination",
                "read_only",
                "manifest_sha256",
                "manifest_destination",
                "manifest_read_only",
            }
            and mount["destination"] == f"/models/{expected_digest}"
            and mount["read_only"] is True
            and mount["manifest_sha256"] == expected_digest,
            "Guest model mount differs from verified read-only model",
        )
        require(
            mount["manifest_destination"] == "/model-manifest.json"
            and mount["manifest_read_only"] is True,
            "Guest manifest mount differs from configured read-only manifest",
        )
    required = {"api": 10001, "worker": 10001, "database": 999, "gateway": 101}
    require(set(credentials) == set(required), "Observe all service credential mappings")
    for service, identity in required.items():
        row = credentials[service]
        require(
            set(row) == {"uid", "gid", "mode", "readable", "read_only"}
            and type(row["uid"]) is int
            and row["uid"] == identity
            and type(row["gid"]) is int
            and row["gid"] == identity
            and row["mode"] == "0600"
            and row["readable"] is True
            and row["read_only"] is True,
            "Guest credential permissions or numeric service mapping differ",
        )
    return result


def inspect_image(adapter, reference, run=call):
    """Inspect a present digest-pinned native image with explicit selection and no pull."""
    require(
        isinstance(reference, str)
        and re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", reference) is not None,
        "An immutable image reference is required",
    )
    if isinstance(adapter, DockerDesktop):
        argv = ["docker", "--context", adapter.selection, "image", "inspect", reference]
    elif isinstance(adapter, PodmanMachine):
        argv = ["podman", "--connection", adapter.connection, "image", "inspect", reference]
    else:
        raise Refused("Unknown Apple adapter")
    records = json.loads(run(argv))
    require(isinstance(records, list) and len(records) == 1, "Expected one local image")
    record = records[0]
    require(
        record["Os"] == "linux"
        and record["Architecture"] == "arm64"
        and reference in record["RepoDigests"],
        "Image is not pinned native Linux ARM64",
    )
    return {"reference": reference, "architecture": "linux/arm64", "id": record["Id"]}


def private_path(path, *, directory=False):
    path = Path(path).absolute()
    require(path.resolve() == path, "Private paths must have no symlink components")
    info = path.stat()
    require(
        info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
        "Private state must belong to the operator and exclude other users",
    )
    require(
        stat.S_ISDIR(info.st_mode)
        if directory
        else stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
        "Private state has an unexpected file type",
    )
    return path


def local_socket(endpoint):
    require(endpoint.startswith("unix:///"), "An explicit local Unix socket is required")
    path = Path(endpoint[7:])
    require(path.resolve() == path, "Engine socket must have no symlink components")
    info = path.stat()
    require(
        stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o007 == 0,
        "Unsafe engine socket",
    )
    # A group-readable socket is acceptable only inside an operator-private ancestor.
    require(
        info.st_mode & 0o070 == 0
        or any(
            p.stat().st_uid == os.getuid() and p.stat().st_mode & 0o077 == 0 for p in path.parents
        ),
        "Engine socket is accessible to other users",
    )
    return str(path)


def host_guard():
    require(
        platform.system() == "Darwin" and platform.machine() == "arm64" and os.getuid() != 0,
        "Requires a native non-root Apple Silicon process",
    )
    require(
        not any(os.environ.get(key) for key in SELECTORS),
        "Ambient engine or architecture selectors are refused",
    )
    require(
        call(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"]).strip() == b"1",
        "Physical ARM64 host capability was not established",
    )


class DockerDesktop:
    def __init__(self, selection, connection=None):
        require(
            selection == "desktop-linux" and connection is None,
            "Docker Desktop requires the explicit desktop-linux context",
        )
        self.selection = selection

    def inspect(self, run=call):
        context = json.loads(run(["docker", "context", "inspect", self.selection]))
        require(
            len(context) == 1 and context[0]["Name"] == self.selection, "Unexpected Docker context"
        )
        endpoint = context[0]["Endpoints"]["docker"]["Host"]
        local_socket(endpoint)
        info = json.loads(
            run(["docker", "--context", self.selection, "info", "--format", "{{json .}}"])
        )
        require(
            info["OSType"] == "linux"
            and info["Architecture"] in {"aarch64", "arm64"}
            and info["OperatingSystem"] == "Docker Desktop",
            "Expected native ARM64 Docker Desktop",
        )
        require(isinstance(info["ID"], str) and bool(info["ID"]), "Missing Docker daemon identity")
        require(info["CgroupVersion"] == "2", "Docker Desktop requires cgroup v2")
        return {
            "binding": {
                "adapter": "docker-desktop",
                "selection": self.selection,
                "endpoint": endpoint,
                "daemon": info["ID"],
                "uid": os.getuid(),
                "gid": os.getgid(),
            },
            "versions": {"server": info["ServerVersion"]},
            "architecture": "arm64",
        }


def guest_probe():
    # The exact accepted Linux guard runs INSIDE the VM without changing its predicates.
    source = (PACKAGE / "podman-engine.py").read_text()
    suffix = """
import subprocess
def invoke(argv):
    return subprocess.check_output(argv, stderr=subprocess.PIPE, timeout=30)
assert platform.machine() == "aarch64"
result = podman_configuration(invoke)
result.update(uid=os.getuid(), gid=os.getgid())
print(json.dumps(result, sort_keys=True))
"""
    return "python3 -c " + shlex.quote(source + suffix)


class PodmanMachine:
    def __init__(self, selection, connection):
        require(
            NAME.fullmatch(selection) is not None
            and isinstance(connection, str)
            and NAME.fullmatch(connection) is not None,
            "Select a named Machine and connection",
        )
        self.selection, self.connection = selection, connection

    def inspect(self, run=call):
        machines = json.loads(run(["podman", "machine", "inspect", self.selection]))
        require(len(machines) == 1, "Expected one named Machine")
        machine = machines[0]
        require(
            machine["Name"] == self.selection
            and machine["State"] == "running"
            and machine["Rootful"] is False,
            "Expected selected running rootless Machine",
        )
        require(
            machine.get("Rosetta") is False, "Disable or establish absence of VM translation first"
        )
        ssh = machine["SSHConfig"]
        private_path(ssh["IdentityPath"])
        connections = json.loads(
            run(["podman", "system", "connection", "list", "--format", "json"])
        )
        selected = [c for c in connections if c["Name"] == self.connection]
        require(len(selected) == 1, "Named Podman connection is unavailable")
        connection = selected[0]
        uri = urlsplit(connection["URI"])
        require(
            uri.scheme == "ssh"
            and uri.hostname in {"localhost", "127.0.0.1", "::1"}
            and uri.port == ssh["Port"]
            and uri.username == ssh["RemoteUsername"]
            and uri.password is None
            and not uri.query
            and not uri.fragment
            and connection["Identity"] == ssh["IdentityPath"],
            "Connection does not match the selected Machine",
        )
        guest = json.loads(run(["podman", "machine", "ssh", self.selection, guest_probe()]))
        require(
            isinstance(guest["uid"], int)
            and guest["uid"] > 0
            and isinstance(guest["gid"], int)
            and guest["gid"] >= 0,
            "Guest requires a numeric non-root identity",
        )
        require(
            uri.path == f"/run/user/{guest['uid']}/podman/podman.sock"
            and unquote(uri.path) == uri.path,
            "Connection must use the guest rootless socket",
        )
        remote = json.loads(
            run(["podman", "--connection", self.connection, "info", "--format", "json"])
        )
        require(
            remote["host"]["arch"] == "arm64"
            and remote["host"]["security"]["rootless"] is True
            and remote["store"]["graphRoot"] == guest["store_root"]
            and remote["version"]["Version"] == guest["engine_version"],
            "Host connection and guest store differ",
        )
        require(
            bool(machine["Created"]) and guest["engine_id"].startswith("podman:"),
            "Missing durable Machine or store identity",
        )
        return {
            "binding": {
                "adapter": "podman-machine",
                "selection": self.selection,
                "connection": self.connection,
                "uri": connection["URI"],
                "identity_path": ssh["IdentityPath"],
                "created": machine["Created"],
                "config_dir": machine["ConfigDir"]["Path"],
                "guest_engine": guest["engine_id"],
                "guest_uid": guest["uid"],
                "guest_gid": guest["gid"],
                "uid": os.getuid(),
                "gid": os.getgid(),
            },
            "versions": {"server": guest["engine_version"], "compose": guest["compose_version"]},
            "architecture": "arm64",
        }


def bind_state(directory, observation, *, enroll=False):
    directory = private_path(directory, directory=True)
    path = directory / "apple-binding.json"
    record = {
        "schema_version": 1,
        "identity": fingerprint(observation["binding"]),
        "binding": observation["binding"],
    }
    if enroll:
        # Exclusive creation; neither an old binding nor a partial interrupted one is overwritten.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(record, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    else:
        previous = json.loads(private_path(path).read_bytes())
        require(previous == record, "Host, VM, connection or store changed; refusing reconnection")
    return record["identity"]


def transfer_archive(files, *, maximum=16 * 1024 * 1024):
    """Prepare private control-file transfer bytes, never host bind/chown or broad tar extraction.

    Receiver must allocate a fresh 0700 guest directory and use receive_archive.
    Models use separate manifest verification, not this bounded credential channel.
    """
    require(0 < len(files) <= 128, "Transfer file count exceeds limit")
    output = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, path in sorted(files.items()):
            require(NAME.fullmatch(name) is not None, "Transfer names must be plain basenames")
            path = private_path(path)
            total += path.stat().st_size
            require(total <= maximum, "Private transfer exceeds limit")
            with path.open("rb") as source:
                item = tarfile.TarInfo(name)
                item.size = path.stat().st_size
                item.mode, item.uid, item.gid, item.mtime = 0o600, 0, 0, 0
                archive.addfile(item, source)
    return output.getvalue()


def receive_archive(payload, directory, expected_digest):
    """Extract fresh private files in a new guest directory without changing ownership."""
    require(
        HEX.fullmatch(expected_digest) is not None
        and hashlib.sha256(payload).hexdigest() == expected_digest,
        "Transfer checksum mismatch",
    )
    require(len(payload) <= 17 * 1024 * 1024, "Transfer exceeds limit")
    directory = Path(directory).absolute()
    require(
        directory.parent.resolve() == directory.parent, "Guest parent must not contain symlinks"
    )
    private_path(directory.parent, directory=True)
    # Validate the complete archive before allocation; never extract links or tar-provided owners.
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        members = archive.getmembers()
        require(
            0 < len(members) <= 128
            and len({m.name for m in members}) == len(members)
            and sum(m.size for m in members) <= 16 * 1024 * 1024
            and all(
                NAME.fullmatch(m.name) and m.isfile() and m.mode == 0o600 and m.size >= 0
                for m in members
            ),
            "Unsafe private transfer archive",
        )
        directory.mkdir(mode=0o700)
        for member in members:
            source = archive.extractfile(member)
            require(source is not None, "Missing transferred file")
            with source, (directory / member.name).open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(source.read())
                output.flush()
                os.fsync(output.fileno())
    return {"directory": str(directory), "sha256": expected_digest, "files": len(members)}


def cleanup_inventory(binding, current, expected, observed):
    """Authorize exact cleanup IDs from matching identity and ownership receipts."""
    require(binding == current, "Cleanup engine identity changed")
    require(bool(expected) and set(expected) == set(observed), "Cleanup inventory is incomplete")
    for identifier, receipt in expected.items():
        require(
            HEX.fullmatch(identifier) is not None
            and receipt == observed[identifier]
            and set(receipt) == {"instance", "kind", "allocation"}
            and NAME.fullmatch(receipt["instance"]) is not None
            and receipt["kind"] in {"container", "network", "volume", "image"}
            and HEX.fullmatch(receipt["allocation"]) is not None,
            "Cleanup ownership receipt mismatch",
        )
    return sorted(expected)


def host_exposure(port, run=call, dial=socket.create_connection):
    """Observe macOS listeners and exercise every discovered host address, including IPv6."""
    require(1024 <= port <= 65535, "Expected an unprivileged TLS port")
    import ipaddress

    addresses = set()
    for line in run(["/sbin/ifconfig", "-a"]).decode().splitlines():
        fields = line.split()
        if fields and fields[0] in {"inet", "inet6"}:
            address = ipaddress.ip_address(fields[1].split("%", 1)[0])
            if not (address.is_loopback or address.is_unspecified or address.is_multicast):
                addresses.add(fields[1])
    require(bool(addresses), "No non-loopback Mac address was observed")
    names = run(["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fn"]).decode()
    listeners = {line[1:] for line in names.splitlines() if line.startswith("n")}
    require(listeners == {f"127.0.0.1:{port}"}, "Mac TLS listener is not exclusively IPv4 loopback")
    with dial(("127.0.0.1", port), timeout=3):
        pass
    for address in sorted(addresses):
        try:
            connection = dial((address, port), timeout=3)
        except OSError:
            continue
        connection.close()
        raise Refused("TLS port is reachable on a non-loopback Mac address")
    return {
        "host_loopback_tcp": True,
        "host_addresses_refused": len(addresses),
        "tls_mcp": "not-tested",
        "guest_isolation": "not-tested",
        "lan_peer": "not-tested",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--engine", choices=["docker-desktop", "podman-machine"], required=True)
    parser.add_argument("--selection", required=True)
    parser.add_argument("--connection")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument(
        "--enroll", action="store_true", help="Create a new private identity binding only"
    )
    parser.add_argument("--tls-port", type=int)
    args = parser.parse_args()
    try:
        host_guard()
        adapter = DockerDesktop if args.engine == "docker-desktop" else PodmanMachine
        observation = adapter(args.selection, args.connection).inspect()
        identity = bind_state(args.state, observation, enroll=args.enroll)
        result = {
            "identity": identity,
            "versions": observation["versions"],
            "architecture": observation["architecture"],
            "runtime_acceptance": "unverified",
        }
        if args.tls_port is not None:
            result["exposure"] = host_exposure(args.tls_port)
        print(json.dumps(result, sort_keys=True))
    except Exception as exc:
        # Inspect output and paths may be private. No subprocess output or exception text.
        print(f"Apple boundary preflight refused ({type(exc).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
