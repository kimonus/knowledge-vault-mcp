"""Podman reuses the accepted controller while keeping Docker's default path."""

import importlib.util
import json
import os
import shlex
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "podman_controller", ROOT / "deploy/standalone/docker.py"
)
assert spec and spec.loader
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


def instance(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path / "secrets").mkdir(mode=0o700)
    value = object.__new__(c.Instance)
    value.path = tmp_path
    value.docker = ["podman", "--remote=false"]
    value.config = {
        "engine": "podman",
        "podman_socket": "unix:///run/user/1000/podman/podman.sock",
        "project": "kv" + "a" * 24,
        "app_image": "sha256:" + "b" * 64,
        "gateway_image": c.GATEWAY_IMAGE,
        "database_volume": "new-db",
        "credential_volume": "new-credentials",
        "port": 18443,
        "backup_image": "sha256:" + "d" * 64,
    }
    return value


def test_recorded_backend_and_socket_cannot_be_substituted(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    config = {
        "engine": "podman",
        "engine_id": "podman:expected",
        "podman_socket": "unix:///owned.sock",
    }
    identity = Mock(return_value={"engine_id": "podman:expected", "socket": "unix:///owned.sock"})
    monkeypatch.setitem(c.PODMAN, "podman_configuration", identity)
    assert c.Instance(tmp_path, config).docker == ["podman", "--remote=false"]
    for changed in (
        {"engine_id": "podman:unrelated"},
        {"podman_socket": "unix:///unrelated.sock"},
        {"engine": "unknown"},
    ):
        with pytest.raises(c.Failed):
            c.Instance(tmp_path, {**config, **changed})


def test_podman_compose_has_explicit_provider_endpoint_and_clean_environment(tmp_path, monkeypatch):
    value = instance(tmp_path)
    value.config["engine_id"] = "podman:expected"
    monkeypatch.setitem(
        c.PODMAN,
        "podman_configuration",
        Mock(
            return_value={"engine_id": "podman:expected", "socket": value.config["podman_socket"]}
        ),
    )
    monkeypatch.setenv("KV_DATABASE_VOLUME", "unrelated")
    monkeypatch.setenv("COMPOSE_FILE", "/unrelated.yaml")

    def invoke(argv, **kwargs):
        assert argv[:4] == ["docker", "--host", value.config["podman_socket"], "compose"]
        assert str(c.PACKAGE / "compose.docker.yaml") in argv
        assert str(c.PACKAGE / "compose.podman.yaml") in argv
        assert "COMPOSE_FILE" not in os.environ and "KV_DATABASE_VOLUME" not in os.environ
        assert os.environ["DOCKER_HOST"] == value.config["podman_socket"]
        assert os.environ["DOCKER_API_VERSION"] == "1.41"
        return b"fixture result"

    monkeypatch.setattr(c, "call", invoke)
    assert value.compose("config") == b"fixture result"
    assert os.environ["KV_DATABASE_VOLUME"] == "unrelated"
    assert "DOCKER_HOST" not in os.environ


def test_retargeted_provider_is_refused_after_initialization_before_any_mutation(
    tmp_path, monkeypatch
):
    tmp_path.chmod(0o700)
    config = {
        "engine": "podman",
        "engine_id": "podman:expected",
        "podman_socket": "unix:///owned.sock",
    }
    configure = Mock(return_value={"engine_id": "podman:expected", "socket": "unix:///owned.sock"})
    monkeypatch.setitem(c.PODMAN, "podman_configuration", configure)
    value = c.Instance(tmp_path, config)
    configure.side_effect = c.PODMAN["PodmanFailed"](
        "Compose socket and native Podman storage differ"
    )
    invoke = Mock()
    monkeypatch.setattr(c, "call", invoke)
    with pytest.raises(c.Failed, match="storage differ"):
        c.Instance(tmp_path, config)
    with pytest.raises(c.Failed, match="storage differ"):
        value.compose("up", "-d", "db")
    invoke.assert_not_called()
    assert not (tmp_path / "compose.env").exists()


def test_podman_allocates_credential_anchor_as_shared_namespace_root(tmp_path, monkeypatch):
    value = instance(tmp_path)
    invoke = Mock(return_value=b"a" * 64)
    monkeypatch.setattr(c, "call", invoke)
    monkeypatch.setattr(value, "save", Mock())
    monkeypatch.setattr(
        value,
        "inspect",
        Mock(
            return_value={
                "Mounts": [
                    {"Type": "volume", "Name": "allocated", "Destination": "/run/kv-secrets"}
                ]
            }
        ),
    )
    assert value.fresh_volume(value.config["app_image"], "/run/kv-secrets") == "allocated"
    argv = invoke.call_args.args[0]
    assert argv[:3] == ["podman", "--remote=false", "create"]
    assert "--userns=host" in argv
    assert argv[argv.index("--user") + 1] == "0:0"
    assert argv[argv.index("--mount") + 1] == "type=volume,dst=/run/kv-secrets"
    assert value.config["resource_intents"][0]["container_id"] == "a" * 64


@pytest.mark.parametrize("backend", ["podman", "docker"])
def test_repository_keeps_operator_identity_without_reowning_private_host_data(
    tmp_path, monkeypatch, backend
):
    value = instance(tmp_path)
    value.config["engine"] = backend
    value.docker = [backend]
    for name in ("postgres-password", "token-pepper"):
        c.private_file(value.path / "secrets" / name, b"synthetic-fixture-value")
    repository = tmp_path / "repository"
    repository.mkdir(mode=0o700)
    password = tmp_path / "restic-key"
    c.private_file(password, b"synthetic-repository-key")
    invoke = Mock(return_value=b"")
    monkeypatch.setattr(c, "call", invoke)
    assert value.repository("init", repository, password) == ""
    argv = invoke.call_args.args[0]
    assert ("--userns=keep-id" in argv) == (backend == "podman")
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert repository.stat().st_mode & 0o777 == 0o700
    binds = [argv[index + 1] for index, argument in enumerate(argv) if argument == "--mount"]
    assert all(":U" not in arg and ",U" not in arg for arg in binds)
    scratch_owner = "U" if backend == "podman" else f"uid={os.getuid()},gid={os.getgid()}"
    assert f"/scratch:{scratch_owner},mode=0700,size=1073741824" in argv


def test_podman_tmpfs_ownership_conversion_preserves_users_modes_and_persistent_mounts():
    class OverrideLoader(yaml.SafeLoader):
        pass

    OverrideLoader.add_constructor(
        "!override", lambda loader, node: loader.construct_sequence(node)
    )

    def load_override(path):
        loader = OverrideLoader(path.read_text())
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()

    base = yaml.safe_load((c.PACKAGE / "compose.yaml").read_text())
    override = load_override(c.PACKAGE / "compose.podman.yaml")
    for service, uid, mount in (
        ("db", "999", "/var/run/postgresql:U,mode=0770"),
        ("gateway", "101", "/tmp:U,mode=0700"),  # noqa: S108  # Private container tmpfs.
    ):
        assert base["services"][service]["user"] == f"{uid}:{uid}"
        assert "user" not in override["services"][service]
        assert mount in override["services"][service]["tmpfs"]
    assert override["services"]["db"]["tmpfs"] == ["/tmp", "/var/run/postgresql:U,mode=0770"]  # noqa: S108
    assert override["services"]["gateway"]["tmpfs"] == ["/tmp:U,mode=0700"]  # noqa: S108
    # The ownership escape hatch must never reach any existing host bind or
    # durable named volume, including those inherited from other overrides.
    for filename in c.PACKAGE.glob("compose*.yaml"):
        document = load_override(filename)
        for service in document.get("services", {}).values():
            for mount in service.get("volumes", []):
                assert isinstance(mount, str)
                assert "U" not in mount.rsplit(":", 1)[-1].split(",")


def test_network_membership_uses_exact_native_current_users(tmp_path, monkeypatch):
    value = instance(tmp_path)
    identifier = "e" * 64

    def invoke(argv):
        if "inspect" in argv:
            return json.dumps([{"name": "fixture_private", "labels": {}}]).encode()
        assert argv[-2:] == ["--filter", "network=fixture_private"]
        return identifier.encode()

    monkeypatch.setattr(c, "call", invoke)
    assert set(value.inspect("network", "fixture_private")["Containers"]) == {identifier}


def test_podman_healthcheck_preserves_python_argument_through_compat_flattening():
    base = yaml.safe_load((c.PACKAGE / "compose.yaml").read_text())["services"]["api"][
        "healthcheck"
    ]
    # Ignore only Compose's known merge annotation while inspecting values.
    override = yaml.safe_load(
        (c.PACKAGE / "compose.podman.yaml").read_text().replace("!override", "")
    )["services"]["api"]["healthcheck"]
    assert set(override) == {"test"}
    effective = base | override
    assert (effective["interval"], effective["timeout"], effective["retries"]) == ("10s", "5s", 12)
    assert override["test"][0] == "CMD-SHELL"
    # Podman 5.7 compat joins health argv, then Fields-splits CMD but keeps the
    # second CMD-SHELL component intact. The old form produces python -c import.
    broken = " ".join(base["test"]).split()[1:]
    assert broken[:2] == ["python", "-c"]
    with pytest.raises(SyntaxError):
        compile(broken[2], "old-health-command", "exec")
    shell_type, shell_command = " ".join(override["test"]).split(" ", 1)
    assert shell_type == "CMD-SHELL"
    restored = shlex.split(shell_command)
    assert restored == ["python", "-c", base["test"][3]]
    compile(restored[2], "podman-health-command", "exec")
    assert "http://127.0.0.1:8000/health/ready" in restored[2]
    assert "timeout=3" in restored[2]
