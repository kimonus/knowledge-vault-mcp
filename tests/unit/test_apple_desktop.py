"""Desktop adapter contracts; these do not establish physical Mac acceptance."""

import copy
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def module():
    spec = importlib.util.spec_from_file_location(
        "apple_desktop", ROOT / "deploy/standalone/apple-desktop.py"
    )
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    implementation = module()
    tmp_path.chmod(0o700)
    calls = []
    volumes = {str(uid): f"private-{uid}" for uid in (999, 10001, 101)}
    services = {}
    for service in ("api", "worker", "migrate", "db", "gateway"):
        services[service] = {
            "volumes": [{"type": "bind", "source": "host-secret", "target": "/run/kv-secrets/x"}],
            "environment": {},
        }
    services["api"]["volumes"].append({"type": "bind", "source": "model", "target": "/models/x"})
    document = {"services": services, "volumes": {"database": {}}}

    def effect(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[-3:] == ["config", "--format", "json"]:
            return json.dumps(document).encode()
        if argv[-3:] == ["info", "--format", "{{.ID}}"]:
            return b"desktop-daemon"
        return b""

    child = SimpleNamespace(record={"volumes": volumes}, load=lambda: None, volume=lambda _: {})
    monkeypatch.setitem(implementation.ORCH, "Session", lambda *a, **k: child)
    session = SimpleNamespace(
        directory=tmp_path,
        identity="b" * 64,
        record={"allocation": "a" * 32},
        adapter=SimpleNamespace(selection="desktop-linux"),
        effect=effect,
    )
    cls, _seed = implementation.adapter_class(session)
    config = {
        "context": "desktop-linux",
        "engine_id": "desktop-daemon",
        "project": "kvapple" + "a" * 32,
        "app_image": "app@sha256:" + "a" * 64,
        "gateway_image": "gateway@sha256:" + "b" * 64,
        "credential_generation": "c" * 32,
        "credential_volume": "d" * 32,
        "desktop_generations": {"d" * 32: volumes},
        "database_volume": "new-database",
        "port": 9443,
    }
    secrets = tmp_path / "credentials" / ("c" * 32)
    secrets.mkdir(parents=True, mode=0o700)
    instance = cls(tmp_path, config)
    return implementation, instance, session, child, calls, document


def test_compose_uses_role_volumes_no_secret_binds_and_no_pulls(desktop, monkeypatch):
    implementation, instance, _, _, calls, original = desktop
    monkeypatch.setenv("KV_APP_IMAGE", "ambient-untrusted")
    monkeypatch.setenv("COMPOSE_FILE", "/untrusted")
    instance.compose("up", "-d", "api", "worker")
    rendered = json.loads((instance.path / "desktop-compose.json").read_bytes())
    assert original["services"]["api"]["volumes"][0]["source"] == "host-secret"
    for service, uid in (
        ("api", 10001),
        ("worker", 10001),
        ("migrate", 10001),
        ("db", 999),
        ("gateway", 101),
    ):
        spec = rendered["services"][service]
        assert spec["pull_policy"] == "never"
        assert not any(m.get("source") == "host-secret" for m in spec["volumes"])
        assert spec["volumes"][-1] == {
            "type": "volume",
            "source": "credentials" + str(uid),
            "target": "/run/kv-secrets",
            "read_only": True,
        }
    assert rendered["services"]["gateway"]["ports"][0]["host_ip"] == "127.0.0.1"
    assert rendered["volumes"]["database"] == {"external": True, "name": "new-database"}
    assert all(argv[:3] == ["docker", "--context", "desktop-linux"] for argv, _ in calls)
    assert os.environ["KV_APP_IMAGE"] == "ambient-untrusted"
    assert implementation.NATIVE["Instance"].__init__.__globals__["call"] is not None


def test_compose_refuses_changed_generation_before_service_effect(desktop):
    implementation, instance, _, child, calls, _ = desktop
    child.record = {"volumes": {}}
    before = len(calls)
    with pytest.raises(implementation.ORCH["Refused"]):
        instance.compose("up", "-d")
    assert len(calls) == before


@pytest.mark.parametrize("path", ["/unsafe'path", "/unsafe$path", "/unsafe\npath"])
def test_compose_refuses_interpolation_ambiguous_paths(desktop, path):
    implementation, instance, _, _, calls, _ = desktop
    instance.config["gateway_image"] = path
    before = len(calls)
    with pytest.raises(implementation.ORCH["Refused"]):
        instance.compose("up", "-d")
    assert len(calls) == before


def test_compose_full_profile_verifies_local_model_before_effect(desktop, monkeypatch):
    implementation, instance, _, _, calls, _ = desktop
    instance.config.update(
        model_dir="/model", model_manifest_path="/manifest", model_manifest_sha256="e" * 64
    )
    checked = []
    namespace = implementation.NATIVE["Instance"].check_model.__globals__
    monkeypatch.setitem(namespace, "verify_host_model", lambda *args: checked.append(args))
    instance.compose("config")
    assert checked == [(Path("/model"), Path("/manifest"), "e" * 64)]
    assert "compose.full.yaml" in " ".join(calls[-2][0])


def test_repository_refuses_desktop_numeric_mapping_before_password_read(desktop, tmp_path):
    implementation, instance, session, _, calls, _ = desktop
    instance.config["backup_image"] = "backup@sha256:" + "f" * 64
    before = len(calls)
    with pytest.raises(implementation.ORCH["Refused"]):
        instance.repository("backup", tmp_path, tmp_path / "absent-password")
    assert len(calls) == before + 1
    assert "readonly" in calls[-1][0][calls[-1][0].index("--mount") + 1]
    assert session.identity == "b" * 64


def test_cleanup_refuses_unrelated_service_before_any_deletion(desktop):
    implementation, instance, session, _, _, _ = desktop
    effects = []
    identifier = "f" * 64
    session.effect = lambda argv, **_: effects.append(argv) or identifier.encode()
    instance.inspect = lambda *_: {
        "Id": identifier,
        "Config": {"Labels": {"com.docker.compose.project": instance.config["project"]}},
    }
    with pytest.raises(implementation.ORCH["Refused"]):
        implementation.cleanup(session, instance)
    assert not any("stop" in call or "rm" in call for call in effects)


def test_generation_seed_persists_intent_before_private_transfer(desktop, monkeypatch):
    implementation, instance, session, _, _, _ = desktop
    namespace = implementation.NATIVE["Instance"].__init__.__globals__
    instance.config.update(helper_image="sha256:" + "f" * 64, operation={})
    session.record.update(source="e" * 40, archive_sha256="d" * 64, files={"source": "c" * 64})
    session.observation = {"binding": {"adapter": "docker-desktop"}}
    observed = []

    class Child:
        def __init__(self, path, *_args, **_kwargs):
            self.path = path / "apple-operation.json"
            self.record = {"volumes": {"999": "database-credentials"}}

        def create(self, source):
            assert source["source"] == "e" * 40

        def desktop_credentials(self, image, payload):
            persisted = json.loads((instance.path / "config.json").read_bytes())
            assert persisted["operation"]["desktop_candidate"]
            assert "device-token" not in payload
            observed.append((image, payload))

    monkeypatch.setitem(implementation.ORCH, "Session", Child)
    generation = namespace["seed_credentials"](instance, {"device-token": "private", "x": "y"})
    assert instance.config["desktop_generations"][generation] == {"999": "database-credentials"}
    assert observed == [(instance.config["helper_image"], {"x": "y"})]
    binding = instance.path / "desktop-generations" / generation / "apple-binding.json"
    assert hashlib.sha256(binding.read_bytes()).hexdigest()
    assert copy.deepcopy(instance.config)["operation"]["phase"] == "desktop-credential-intent"


@pytest.mark.parametrize("full", [False, True])
def test_real_compose_parser_accepts_desktop_generated_schema(desktop, monkeypatch, full):
    binary = os.environ.get("KV_COMPOSE_BINARY")
    if not binary:
        pytest.skip("explicit pinned standalone Compose parser required")
    implementation, instance, session, _, _, _ = desktop
    if full:
        instance.config.update(
            model_dir=str(instance.path / "model"),
            model_manifest_path=str(instance.path / "model.json"),
            model_manifest_sha256="e" * 64,
        )
        namespace = implementation.NATIVE["Instance"].check_model.__globals__
        monkeypatch.setitem(
            namespace, "verify_host_model", lambda *_: {"manifest_sha256": "e" * 64}
        )
    observed = []

    def effect(argv, **_kwargs):
        require_prefix = ["docker", "--context", "desktop-linux", "compose"]
        assert argv[:4] == require_prefix
        result = subprocess.run(  # noqa: S603 - explicitly supplied pinned local parser
            [binary, *argv[4:]], capture_output=True, timeout=30, check=True
        )
        observed.append(json.loads(result.stdout))
        return result.stdout

    session.effect = effect
    instance.compose("config", "--format", "json")
    assert len(observed) == 2
    rendered = observed[-1]
    assert rendered["services"]["db"]["volumes"][0]["source"] == "database"
    assert rendered["services"]["gateway"]["ports"][0]["host_ip"] == "127.0.0.1"
    if full:
        mounts = rendered["services"]["api"]["volumes"]
        assert any(m["target"] == "/models/" + "e" * 64 and m["read_only"] is True for m in mounts)
        assert any(m["target"] == "/model-manifest.json" and m["read_only"] is True for m in mounts)


def test_cleanup_resumes_lost_volume_delete_ack_without_requiring_removed_anchor(desktop):
    implementation, instance, session, _, _, _ = desktop
    volume = {"Name": "private-database", "CreatedAt": "fixed-allocation", "Driver": "local"}
    plan = {
        "binding": session.identity,
        "container": {},
        "network": {},
        "volume": {
            volume["Name"]: {
                "fingerprint": implementation.resource_fingerprint("volume", volume),
                "phase": "pending",
            }
        },
    }
    instance.config["desktop_cleanup"] = plan
    present = True

    def effect(argv, **_kwargs):
        nonlocal present
        if "ls" in argv:
            return volume["Name"].encode() if present else b""
        if "rm" in argv:
            present = False
            raise TimeoutError("lost deletion acknowledgment")
        return b""

    session.effect = effect
    instance.inspect = lambda *_args: volume
    with pytest.raises(TimeoutError):
        implementation.cleanup(session, instance)
    assert plan["volume"][volume["Name"]]["phase"] == "removing"
    implementation.cleanup(session, instance)
    assert instance.config["state"] == "cleaned"
    assert plan["volume"][volume["Name"]]["phase"] == "done"


def test_cleanup_refuses_replaced_volume_after_saved_intent(desktop):
    implementation, instance, session, _, _, _ = desktop
    volume = {"Name": "owned", "CreatedAt": "original"}
    instance.config["desktop_cleanup"] = {
        "binding": session.identity,
        "container": {},
        "network": {},
        "volume": {
            "owned": {
                "fingerprint": implementation.resource_fingerprint("volume", volume),
                "phase": "removing",
            }
        },
    }
    calls = []
    session.effect = lambda argv, **_: calls.append(argv) or b"owned"
    instance.inspect = lambda *_: {**volume, "CreatedAt": "replacement"}
    with pytest.raises(implementation.ORCH["Refused"]):
        implementation.cleanup(session, instance)
    assert not any("rm" in row for row in calls)


def test_host_cleanup_is_private_identity_verified_and_repeatable(desktop):
    implementation, instance, session, _, _, _ = desktop
    path = instance.path / "instance"
    path.mkdir(mode=0o700)
    secret = path / "config.json"
    secret.write_text(json.dumps({"state": "cleaned"}))
    secret.chmod(0o600)
    result = implementation.cleanup_host(session)
    assert result["private_controls_removed"] == 2 and not path.exists()
    assert implementation.cleanup_host(session) == result


def test_host_cleanup_refuses_symlink_without_removing_target(desktop):
    implementation, instance, session, _, _, _ = desktop
    path = instance.path / "instance"
    path.mkdir(mode=0o700)
    secret = path / "config.json"
    secret.write_text(json.dumps({"state": "cleaned"}))
    secret.chmod(0o600)
    (path / "link").symlink_to(secret)
    with pytest.raises(implementation.ORCH["Refused"]):
        implementation.cleanup_host(session)
    assert secret.exists()


def test_host_cleanup_preserves_unrelated_private_file(desktop):
    implementation, instance, session, _, _, _ = desktop
    path = instance.path / "instance"
    path.mkdir(mode=0o700)
    for name, value in (
        ("config.json", json.dumps({"state": "cleaned"})),
        ("operator-note", "unrelated"),
    ):
        (path / name).write_text(value)
        (path / name).chmod(0o600)
    with pytest.raises(implementation.ORCH["Refused"]):
        implementation.cleanup_host(session)
    assert (path / "operator-note").read_text() == "unrelated"


def test_cleanup_handles_partial_init_before_any_resource_allocation(desktop):
    implementation, instance, session, _, _, _ = desktop
    instance.config.pop("database_volume")
    instance.config.pop("credential_volume")
    instance.config["state"] = "initializing"
    instance.config["operation"] = {"kind": "init", "phase": "planned"}
    session.effect = lambda *_a, **_k: b""
    result = implementation.cleanup(session, instance)
    assert result["owned_containers_removed"] == 0
    assert instance.config["state"] == "cleaned"
