"""Fail-closed local rootless Podman selection; no engine mutation or shell."""

import contextlib
import hashlib
import json
import os
import platform
import re
import stat
from pathlib import Path

SELECTORS = (
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_API_VERSION",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "CONTAINER_HOST",
    "CONTAINER_CONNECTION",
    "CONTAINER_SSHKEY",
)


class PodmanFailed(Exception):
    """Fixed diagnostics only; engine responses are never echoed."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise PodmanFailed(message)


def version(value: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:\+[A-Za-z0-9.-]+)?", value)
    require(match is not None, "Unrecognized engine or Compose version")
    assert match is not None
    return tuple(int(part) for part in match.groups())


def podman_identity(call) -> dict:
    require(
        platform.system() == "Linux" and os.getuid() != 0, "Podman requires native non-root Linux"
    )
    require(
        not any(os.environ.get(name) for name in SELECTORS), "Ambient engine selectors are refused"
    )
    info = json.loads(call(["podman", "--remote=false", "info", "--format", "json"]))
    host, store = info["host"], info["store"]
    require(host["os"] == "linux" and not host.get("serviceIsRemote"), "Remote Podman is refused")
    require(host["security"]["rootless"] is True, "Podman must be rootless")
    require(host["security"]["seccompEnabled"] is True, "Podman requires seccomp")
    require(host["cgroupVersion"] == "v2", "Podman requires cgroup v2 resource controls")
    require(
        {"memory", "pids"} <= set(host["cgroupControllers"]),
        "Podman requires delegated memory and process controls",
    )
    require(host["networkBackend"] == "netavark", "Podman requires the verified netavark backend")
    architecture = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    require(
        architecture is not None and host["arch"] == architecture,
        "Podman must match the native host architecture",
    )
    engine_version = info["version"]["Version"]
    require(version(engine_version) >= (5, 7, 0), "Podman 5.7 or later is required")
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    require(
        runtime.is_absolute() and runtime.resolve() == runtime, "Unsafe Podman runtime directory"
    )
    metadata = runtime.stat()
    require(
        runtime.is_dir() and metadata.st_uid == os.getuid() and metadata.st_mode & 0o077 == 0,
        "Podman runtime directory must be operator-private",
    )
    socket = runtime / "podman/podman.sock"
    require(socket.resolve() == socket, "Podman socket must not contain symlinks")
    metadata = socket.stat()
    require(
        stat.S_ISSOCK(metadata.st_mode)
        and metadata.st_uid == os.getuid()
        and metadata.st_mode & 0o007 == 0,
        "Podman socket must belong to the operator and exclude other users",
    )
    require(
        host["remoteSocket"]["path"] == str(socket), "Podman socket differs from the local store"
    )
    graph = Path(store["graphRoot"])
    require(graph.is_absolute() and graph.resolve() == graph, "Unsafe Podman storage path")
    metadata = graph.stat()
    require(
        graph.is_dir() and metadata.st_uid == os.getuid() and metadata.st_mode & 0o022 == 0,
        "Podman store must belong to the operator",
    )
    mappings = host["idMappings"]
    for key, identity in (("uidmap", os.getuid()), ("gidmap", os.getgid())):
        require(
            any(
                row["container_id"] == 0 and row["host_id"] == identity and row["size"] == 1
                for row in mappings[key]
            ),
            "Podman rootless identity mapping differs",
        )
        require(
            all(
                any(
                    row["container_id"] <= service_id < row["container_id"] + row["size"]
                    for row in mappings[key]
                )
                for service_id in (101, 999, 10001)
            ),
            "Podman subordinate identity range does not cover service users",
        )
    machine = Path("/etc/machine-id").read_text().strip()
    require(
        re.fullmatch(r"[0-9a-f]{32}", machine) is not None, "Local machine identity is unavailable"
    )
    identity = {
        "uid": os.getuid(),
        "gid": os.getgid(),
        "graph_root": str(graph),
        "graph_device": metadata.st_dev,
        "graph_inode": metadata.st_ino,
        "socket": "unix://" + str(socket),
        "mappings": mappings,
        "machine": machine,
        "driver": store["graphDriverName"],
        "run_root": store["runRoot"],
        "volume_path": store["volumePath"],
    }
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return {
        "engine_id": "podman:" + fingerprint,
        "engine_version": engine_version,
        "socket": identity["socket"],
        "store_root": str(graph),
    }


@contextlib.contextmanager
def podman_api(socket: str):
    # Explicit local endpoint and compatible API; restore ambient state on failure.
    previous = {key: os.environ.get(key) for key in SELECTORS}
    for key in SELECTORS:
        os.environ.pop(key, None)
    os.environ["DOCKER_HOST"] = socket
    os.environ["DOCKER_API_VERSION"] = "1.41"
    try:
        yield
    finally:
        for key, value in previous.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value


def podman_configuration(call) -> dict:
    result = podman_identity(call)
    with podman_api(result["socket"]):
        provider = call(["docker", "--host", result["socket"], "compose", "version", "--short"])
        compose_version = (
            provider.decode().strip() if isinstance(provider, bytes) else provider.strip()
        )
        require(
            version(compose_version) >= (2, 24, 4), "Docker Compose 2.24.4 or later is required"
        )
        compatible = json.loads(
            call(["docker", "--host", result["socket"], "info", "--format", "{{json .}} "])
        )
        require(
            compatible["DockerRootDir"] == result["store_root"],
            "Compose socket and native Podman storage differ",
        )
    return {**result, "compose_version": compose_version}
