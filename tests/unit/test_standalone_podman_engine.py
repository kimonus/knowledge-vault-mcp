"""Rootless engine/provider identity must be proved before lifecycle mutations."""

import importlib.util
import json
import os
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "podman_engine", ROOT / "deploy/standalone/podman-engine.py"
)
assert spec and spec.loader
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


@pytest.fixture
def local_engine(tmp_path, monkeypatch):
    for name in engine.SELECTORS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(engine.platform, "system", lambda: "Linux")
    monkeypatch.setattr(engine.platform, "machine", lambda: "x86_64")
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    (runtime / "podman").mkdir(mode=0o700)
    endpoint = runtime / "podman/podman.sock"
    # Synthetic socket metadata avoids binding a service or imposing AF_UNIX's
    # short pathname limit on pytest's deliberately long isolated worktree paths.
    endpoint.touch()
    endpoint.chmod(0o600)
    original_stat = Path.stat

    def socket_stat(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == endpoint:
            return os.stat_result((stat.S_IFSOCK | stat.S_IMODE(result.st_mode), *result[1:]))
        return result

    monkeypatch.setattr(Path, "stat", socket_stat)
    original_read_text = Path.read_text

    def machine_text(path, *args, **kwargs):
        if path == Path("/etc/machine-id"):
            return "1" * 32
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", machine_text)
    graph = tmp_path / "storage"
    graph.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    info = {
        "host": {
            "os": "linux",
            "serviceIsRemote": False,
            "arch": "amd64",
            "cgroupVersion": "v2",
            "cgroupControllers": ["memory", "pids"],
            "networkBackend": "netavark",
            "security": {"rootless": True, "seccompEnabled": True},
            "remoteSocket": {"path": str(endpoint)},
            "idMappings": {
                "uidmap": [
                    {"container_id": 0, "host_id": os.getuid(), "size": 1},
                    {"container_id": 1, "host_id": 100000, "size": 65536},
                ],
                "gidmap": [
                    {"container_id": 0, "host_id": os.getgid(), "size": 1},
                    {"container_id": 1, "host_id": 100000, "size": 65536},
                ],
            },
        },
        "store": {
            "graphRoot": str(graph),
            "graphDriverName": "overlay",
            "runRoot": str(runtime / "containers"),
            "volumePath": str(graph / "volumes"),
        },
        "version": {"Version": "5.7.0"},
    }

    def invoke(argv):
        if argv[0] == "podman":
            assert argv == ["podman", "--remote=false", "info", "--format", "json"]
            return json.dumps(info).encode()
        assert os.environ["DOCKER_HOST"] == "unix://" + str(endpoint)
        assert os.environ["DOCKER_API_VERSION"] == "1.41"
        assert argv[:3] == ["docker", "--host", "unix://" + str(endpoint)]
        if argv[3] == "compose":
            return b"2.40.0\n"
        return json.dumps({"DockerRootDir": str(graph)}).encode()

    return info, Mock(side_effect=invoke), runtime, endpoint, graph


def test_identity_is_stable_but_binds_operator_store_and_mapping(local_engine):
    info, invoke, _, _, graph = local_engine
    first = engine.podman_identity(invoke)
    info["host"]["uptime"] = "a later invocation"
    assert engine.podman_identity(invoke) == first
    replacement = graph.with_name("other-storage")
    replacement.mkdir(mode=0o700)
    info["store"]["graphRoot"] = str(replacement)
    assert engine.podman_identity(invoke)["engine_id"] != first["engine_id"]


@pytest.mark.parametrize("selector", engine.SELECTORS)
def test_ambient_engine_selection_is_refused_before_query(local_engine, monkeypatch, selector):
    _, invoke, *_ = local_engine
    monkeypatch.setenv(selector, "unrelated-endpoint")
    with pytest.raises(engine.PodmanFailed, match="Ambient engine"):
        engine.podman_identity(invoke)
    invoke.assert_not_called()


@pytest.mark.parametrize(
    "fault",
    [
        "rootful",
        "remote",
        "cgroup",
        "delegation",
        "network",
        "architecture",
        "seccomp",
        "version",
        "prerelease",
        "mapping",
    ],
)
def test_unverified_engine_capabilities_fail_closed(local_engine, fault):
    info, invoke, *_ = local_engine
    if fault == "rootful":
        info["host"]["security"]["rootless"] = False
    elif fault == "remote":
        info["host"]["serviceIsRemote"] = True
    elif fault == "cgroup":
        info["host"]["cgroupVersion"] = "v1"
    elif fault == "delegation":
        info["host"]["cgroupControllers"] = []
    elif fault == "network":
        info["host"]["networkBackend"] = "cni"
    elif fault == "architecture":
        info["host"]["arch"] = "arm64"
    elif fault == "seccomp":
        info["host"]["security"]["seccompEnabled"] = False
    elif fault == "version":
        info["version"]["Version"] = "4.9.3"
    elif fault == "prerelease":
        info["version"]["Version"] = "5.7.0-rc1"
    else:
        info["host"]["idMappings"]["uidmap"][0]["host_id"] += 1
    with pytest.raises(engine.PodmanFailed):
        engine.podman_identity(invoke)
    assert invoke.call_count == 1


@pytest.mark.parametrize("target", ["runtime", "socket", "storage"])
def test_unowned_or_exposed_host_resources_are_refused(local_engine, target):
    _, invoke, runtime, endpoint, graph = local_engine
    {"runtime": runtime, "socket": endpoint, "storage": graph}[target].chmod(0o777)
    with pytest.raises(engine.PodmanFailed):
        engine.podman_identity(invoke)


def test_provider_uses_the_same_local_store_and_explicit_api(local_engine):
    _, invoke, *_ = local_engine
    result = engine.podman_configuration(invoke)
    assert result["compose_version"] == "2.40.0"
    assert result["engine_id"].startswith("podman:")
    assert "DOCKER_HOST" not in os.environ and "DOCKER_API_VERSION" not in os.environ


def test_provider_store_mismatch_and_old_compose_are_refused(local_engine):
    _, invoke, *_ = local_engine
    for result in (b"2.24.3", b"2.40.0"):

        def provider(argv, result=result):
            if argv[0] == "podman":
                return invoke(argv)
            return result if argv[3] == "compose" else b'{"DockerRootDir":"/unrelated"}'

        with pytest.raises(engine.PodmanFailed):
            engine.podman_configuration(provider)
        assert "DOCKER_HOST" not in os.environ


def test_provider_environment_is_restored_even_on_failure(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "original-private-selector")
    monkeypatch.setenv("CONTAINER_CONNECTION", "original-connection")
    with pytest.raises(RuntimeError), engine.podman_api("unix:///fixture.sock"):
        assert os.environ["DOCKER_HOST"] == "unix:///fixture.sock"
        assert "CONTAINER_CONNECTION" not in os.environ
        raise RuntimeError
    assert os.environ["DOCKER_HOST"] == "original-private-selector"
    assert os.environ["CONTAINER_CONNECTION"] == "original-connection"
