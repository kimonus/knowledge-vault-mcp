"""Synthetic host/VM boundary contracts; these never establish Mac runtime acceptance."""

import hashlib
import importlib.util
import io
import json
import os
import tarfile
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("apple_boundary", ROOT / "deploy/standalone/apple.py")
assert SPEC and SPEC.loader
apple = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(apple)


@pytest.fixture
def private(tmp_path):
    tmp_path.chmod(0o700)
    return tmp_path


def test_linux_and_translated_hosts_are_refused(monkeypatch):
    monkeypatch.setattr(apple.platform, "system", lambda: "Linux")
    with pytest.raises(apple.Refused):
        apple.host_guard()
    monkeypatch.setattr(apple.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(apple.platform, "machine", lambda: "x86_64")
    with pytest.raises(apple.Refused):
        apple.host_guard()


@pytest.mark.parametrize("selector", apple.SELECTORS)
def test_ambient_selectors_are_refused(monkeypatch, selector):
    monkeypatch.setattr(apple.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(apple.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(apple.os, "getuid", lambda: 501)
    monkeypatch.setenv(selector, "unexpected")
    with pytest.raises(apple.Refused):
        apple.host_guard()


def test_durable_binding_survives_reconnect_but_rejects_replaced_vm(private):
    observation = {"binding": {"adapter": "podman-machine", "guest_engine": "original"}}
    identity = apple.bind_state(private, observation, enroll=True)
    assert apple.bind_state(private, observation) == identity
    assert (private / "apple-binding.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        apple.bind_state(private, observation, enroll=True)
    with pytest.raises(apple.Refused):
        apple.bind_state(private, {"binding": {"guest_engine": "replacement"}})


@pytest.mark.parametrize("case", ["public", "symlink", "hardlink"])
def test_private_transfer_rejects_unsafe_sources(private, case):
    source = private / "credential"
    source.write_bytes(b"synthetic-private-marker")
    source.chmod(0o600)
    if case == "public":
        source.chmod(0o644)
    elif case == "symlink":
        link = private / "link"
        link.symlink_to(source)
        source = link
    else:
        os.link(source, private / "hardlink")
    with pytest.raises(apple.Refused):
        apple.transfer_archive({"marker": source})


def test_transfer_is_checksum_verified_private_and_exclusive(private):
    source = private / "marker"
    source.write_bytes(b"synthetic")
    source.chmod(0o600)
    payload = apple.transfer_archive({"marker": source})
    digest = hashlib.sha256(payload).hexdigest()
    with pytest.raises(apple.Refused):
        apple.receive_archive(payload, private / "guest", "0" * 64)
    receipt = apple.receive_archive(payload, private / "guest", digest)
    assert receipt["files"] == 1
    assert (private / "guest/marker").read_bytes() == b"synthetic"
    assert (private / "guest").stat().st_mode & 0o777 == 0o700
    assert (private / "guest/marker").stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        apple.receive_archive(payload, private / "guest", digest)


@pytest.mark.parametrize("case", ["traversal", "symlink", "duplicate", "mode"])
def test_guest_receiver_rejects_unsafe_archive_before_allocation(private, case):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        item = tarfile.TarInfo("../escape" if case == "traversal" else "marker")
        item.mode = 0o644 if case == "mode" else 0o600
        if case == "symlink":
            item.type, item.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archive.addfile(item)
        if case == "duplicate":
            archive.addfile(item)
    payload = buffer.getvalue()
    with pytest.raises(apple.Refused):
        apple.receive_archive(payload, private / "guest", hashlib.sha256(payload).hexdigest())
    assert not (private / "guest").exists()


def test_docker_desktop_inspection_binds_explicit_context(monkeypatch):
    monkeypatch.setattr(apple, "local_socket", lambda endpoint: endpoint)
    calls = []

    def run(argv):
        calls.append(argv)
        if argv[1:3] == ["context", "inspect"]:
            return json.dumps(
                [
                    {
                        "Name": "desktop-linux",
                        "Endpoints": {"docker": {"Host": "unix:///private/desktop.sock"}},
                    }
                ]
            ).encode()
        return json.dumps(
            {
                "OSType": "linux",
                "Architecture": "aarch64",
                "OperatingSystem": "Docker Desktop",
                "ID": "daemon-id",
                "CgroupVersion": "2",
                "ServerVersion": "synthetic",
            }
        ).encode()

    result = apple.DockerDesktop("desktop-linux").inspect(run)
    assert result["architecture"] == "arm64"
    assert result["binding"]["daemon"] == "daemon-id"
    assert calls[-1][:3] == ["docker", "--context", "desktop-linux"]
    with pytest.raises(apple.Refused):
        apple.DockerDesktop("default")


def test_podman_machine_matches_named_connection_and_guest_store(private):
    key = private / "identity"
    key.write_text("synthetic marker")
    key.chmod(0o600)
    calls = []
    responses = [
        [
            {
                "Name": "fixture",
                "State": "running",
                "Rootful": False,
                "Rosetta": False,
                "SSHConfig": {"IdentityPath": str(key), "Port": 12345, "RemoteUsername": "core"},
                "Created": "fixture-creation",
                "ConfigDir": {"Path": str(private)},
            }
        ],
        [
            {
                "Name": "fixture",
                "URI": "ssh://core@127.0.0.1:12345/run/user/1000/podman/podman.sock",
                "Identity": str(key),
            }
        ],
        {
            "uid": 1000,
            "gid": 1000,
            "store_root": "/private/store",
            "engine_id": "podman:fixture",
            "engine_version": "5.7.0",
            "compose_version": "2.24.4",
        },
        {
            "host": {"arch": "arm64", "security": {"rootless": True}},
            "store": {"graphRoot": "/private/store"},
            "version": {"Version": "5.7.0"},
        },
    ]

    def run(argv):
        calls.append(argv)
        return json.dumps(responses[len(calls) - 1]).encode()

    result = apple.PodmanMachine("fixture", "fixture").inspect(run)
    assert result["binding"]["guest_uid"] == 1000
    assert calls[2][:4] == ["podman", "machine", "ssh", "fixture"]
    assert "native non-root Linux" in calls[2][4]
    assert calls[3][:3] == ["podman", "--connection", "fixture"]
    responses[1][0]["URI"] = "ssh://core@remote.invalid:12345/run/user/1000/podman/podman.sock"
    calls.clear()
    with pytest.raises(apple.Refused):
        apple.PodmanMachine("fixture", "fixture").inspect(run)


def test_cleanup_requires_same_engine_and_complete_owned_inventory():
    receipt = {"a" * 64: {"instance": "fixture", "kind": "container", "allocation": "b" * 64}}
    assert apple.cleanup_inventory("binding", "binding", receipt, receipt) == ["a" * 64]
    for current, observed in [("changed", receipt), ("binding", {}), ("binding", {"c" * 64: {}})]:
        with pytest.raises(apple.Refused):
            apple.cleanup_inventory("binding", current, receipt, observed)


def test_host_exposure_tests_all_interfaces_and_refuses_wildcard():
    run = Mock(
        side_effect=[
            b" inet 127.0.0.1\n inet 192.0.2.1\n inet6 2001:db8::1\n",
            b"p123\nn127.0.0.1:8443\n",
        ]
    )
    local = Mock()
    local.__enter__ = Mock()
    local.__exit__ = Mock()
    dial = Mock(side_effect=[local, OSError(), OSError()])
    result = apple.host_exposure(8443, run, dial)
    assert result["host_addresses_refused"] == 2
    assert result["tls_mcp"] == "not-tested"
    run = Mock(side_effect=[b" inet 192.0.2.1\n", b"p123\nn*:8443\n"])
    with pytest.raises(apple.Refused):
        apple.host_exposure(8443, run, dial)


def test_native_image_inspection_requires_digest_architecture_and_explicit_engine():
    reference = "example.invalid/app@sha256:" + "a" * 64
    run = Mock(
        return_value=json.dumps(
            [
                {
                    "Os": "linux",
                    "Architecture": "arm64",
                    "RepoDigests": [reference],
                    "Id": "sha256:" + "b" * 64,
                }
            ]
        )
    )
    result = apple.inspect_image(apple.DockerDesktop("desktop-linux"), reference, run)
    assert result["architecture"] == "linux/arm64"
    assert run.call_args.args[0][:3] == ["docker", "--context", "desktop-linux"]
    run.return_value = json.dumps(
        [{"Os": "linux", "Architecture": "amd64", "RepoDigests": [reference]}]
    )
    with pytest.raises(apple.Refused):
        apple.inspect_image(apple.DockerDesktop("desktop-linux"), reference, run)
    with pytest.raises(apple.Refused):
        apple.inspect_image(apple.DockerDesktop("desktop-linux"), "image:tag", run)


@pytest.fixture
def model_observations():
    # Derive the observations from the accepted full profile rather than assuming a
    # model-root mount. Each service mounts the digest directory and manifest separately.
    profile = yaml.safe_load((ROOT / "deploy/standalone/compose.full.yaml").read_text())
    mounts = {}
    for service in ("api", "worker"):
        config = profile["services"][service]
        model, manifest = (volume.rsplit(":", 2) for volume in config["volumes"])
        destination = model[1].replace("${KV_MODEL_ID}", "a" * 64)
        assert destination == config["environment"]["KNOWLEDGE_VAULT_EMBEDDING_MODEL"].replace(
            "${KV_MODEL_ID:?Set the verified manifest digest}", "a" * 64
        )
        assert manifest[1] == config["environment"]["KNOWLEDGE_VAULT_EMBEDDING_MANIFEST_PATH"]
        mounts[service] = {
            "destination": destination,
            "read_only": model[2] == "ro",
            "manifest_sha256": "a" * 64,
            "manifest_destination": manifest[1],
            "manifest_read_only": manifest[2] == "ro",
        }
    credentials = {
        service: {"uid": uid, "gid": uid, "mode": "0600", "readable": True, "read_only": True}
        for service, uid in {"api": 10001, "worker": 10001, "database": 999, "gateway": 101}.items()
    }
    return mounts, credentials


def test_model_mount_contract_reuses_verifier_and_full_profile(
    monkeypatch, private, model_observations
):
    verifier = Mock(return_value={"manifest_sha256": "a" * 64})
    monkeypatch.setattr(apple.runpy, "run_path", lambda _: {"verify_model_manifest": verifier})
    mounts, credentials = model_observations
    apple.model_mount_contract(private, private / "manifest", "a" * 64, mounts, credentials)
    verifier.assert_called_once_with(private, private / "manifest", expected_digest="a" * 64)
    credentials["gateway"]["mode"] = "0644"
    with pytest.raises(apple.Refused):
        apple.model_mount_contract(private, private / "manifest", "a" * 64, mounts, credentials)


@pytest.mark.parametrize("service", ["api", "worker"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("destination", "/models"),
        ("destination", "/models/" + "b" * 64),
        ("read_only", False),
        ("manifest_sha256", "b" * 64),
        ("manifest_destination", "/wrong-manifest.json"),
        ("manifest_read_only", False),
    ],
)
def test_model_mount_contract_refuses_mount_drift(
    monkeypatch, private, model_observations, service, field, value
):
    monkeypatch.setattr(
        apple.runpy,
        "run_path",
        lambda _: {"verify_model_manifest": Mock(return_value={"manifest_sha256": "a" * 64})},
    )
    mounts, credentials = model_observations
    mounts[service][field] = value
    with pytest.raises(apple.Refused):
        apple.model_mount_contract(private, private / "manifest", "a" * 64, mounts, credentials)


def acceptance_module():
    spec = importlib.util.spec_from_file_location(
        "apple_acceptance", ROOT / "deploy/standalone/apple-acceptance.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def completed_packet(private):
    harness = acceptance_module()
    packet = harness.plan("a" * 40, "podman-machine", "b" * 64)
    packet["environment"] = dict.fromkeys(harness.ENVIRONMENT, "synthetic")
    packet["environment"].update(
        {
            "physical_personal_host": True,
            "native_process_arm64": True,
            "translation_disabled": True,
            "vm_cpus": 4,
            "vm_memory_bytes": 8 * 1024**3,
            "free_disk_bytes": 100 * 1024**3,
            "host_uid": 501,
            "host_gid": 20,
            "guest_uid": 1000,
            "guest_gid": 1000,
            "model_manifest_sha256": "a" * 64,
            "image_digests": {
                name: "fixture@sha256:" + "c" * 64
                for name in ("app", "backup", "database", "gateway")
            },
        }
    )
    receipt = private / "receipt.json"
    receipt.write_text('{"synthetic": true}')
    digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
    packet["gates"] = {
        gate: {"status": "PASSED", "artifact": receipt.name, "sha256": digest}
        for gate in harness.GATES
    }
    return harness, packet, receipt


def test_acceptance_harness_requires_all_receipts_and_never_grants_acceptance(private):
    harness, packet, receipt = completed_packet(private)
    with pytest.raises(ValueError):
        harness.verify(harness.plan("a" * 40, "podman-machine", "b" * 64), private)
    result = harness.verify(packet, private)
    assert result["runtime_acceptance"] == "PENDING INDEPENDENT REVIEW"
    assert result["observations_authenticated"] is False
    receipt.write_text("changed")
    with pytest.raises(ValueError):
        harness.verify(packet, private)


@pytest.mark.parametrize("case", ["skipped", "missing", "translated", "remote", "unsafe"])
def test_acceptance_packet_refuses_incomplete_environment(private, case):
    harness, packet, _ = completed_packet(private)
    if case == "skipped":
        packet["gates"][harness.GATES[0]]["status"] = "SKIPPED"
    elif case == "missing":
        del packet["gates"][harness.GATES[0]]
    elif case == "translated":
        packet["environment"]["native_process_arm64"] = False
    elif case == "remote":
        packet["environment"]["physical_personal_host"] = False
    else:
        packet["gates"][harness.GATES[0]]["artifact"] = "../escape"
    with pytest.raises(ValueError):
        harness.verify(packet, private)
