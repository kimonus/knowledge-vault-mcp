"""Producer verification refuses mismatched source, run and subject bytes."""

import json

import pytest
import yaml
from scripts.ci import native_producer_verify as producer
from scripts.ci import release_manifest
from scripts.ci import release_trust as trust


def test_workflow_fences_the_oidc_producer_to_manual_main():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    workflow = yaml.load(
        (root / ".github/workflows/native-authenticated-producer.yml").read_text(),
        Loader=yaml.BaseLoader,  # noqa: S506 - BaseLoader accepts scalar data only
    )
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"native"}
    job = workflow["jobs"]["native"]
    assert job["permissions"] == {"contents": "read"}
    assert job["environment"] == "native-producer-signing"
    assert "refs/heads/main" in job["if"]
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    assert set(job["strategy"]["matrix"]["arch"]) == {"amd64", "arm64"}
    assert set(job["strategy"]["matrix"]["kind"]) == {"app", "backup"}
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "cosign sign-blob" in commands
    assert ".github/workflows/native-authenticated-producer.yml" in commands
    assert ".github/workflows/release-rehearsal.yml" not in commands
    assert "docker push" not in commands
    assert "gh release" not in commands


class FakeVerifier:
    def __init__(self):
        self.calls = []

    def run(self, args, home):
        self.calls.append(args)
        return b'{"gitVersion":"v3.1.3"}' if "version" in args else b"verified"


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(trust, "binary_digest", lambda _: "sha256:" + "a" * 64)
    files = tmp_path / "subjects"
    files.mkdir()
    names = [
        "app-amd64.tar",
        "source-receipt.json",
        "native-layout.json",
        "job-outcomes.json",
        "advisories.json",
        "sbom.cdx.json",
    ]
    for name in names:
        (files / name).write_bytes(name.encode())
    (files / "source-receipt.json").write_text(
        json.dumps(
            {
                "source": "b" * 40,
                "tree": "c" * 40,
                "kind": "app",
                "arch": "amd64",
                "inputs": {producer.WORKFLOW: "sha256:" + "d" * 64},
            }
        )
    )
    (files / "job-outcomes.json").write_text(
        json.dumps(
            {
                "source_commit": "b" * 40,
                "image_kind": "app",
                "target_arch": "amd64",
                "published": False,
                "export_outcome": "success",
                "layout_outcome": "success",
                "scan_outcome": "success",
                "critical_outcome": "success",
                "recovery_outcome": "skipped",
            }
        )
    )
    record = {
        "schema": "knowledge-vault-native-producer-v1",
        "repository": trust.REPOSITORY,
        "workflow": producer.WORKFLOW,
        "source": "b" * 40,
        "ref": "refs/heads/main",
        "run_id": "42",
        "run_attempt": "1",
        "kind": "app",
        "arch": "amd64",
        "subjects": {name: producer.file_digest(files / name) for name in names},
    }
    statement, bundle, root = (tmp_path / name for name in ("statement", "bundle", "root"))
    statement.write_bytes(release_manifest.canonical(record))
    bundle.write_bytes(b"mock bundle")
    root.write_bytes(b"mock root")
    verifier = FakeVerifier()
    args = [
        statement,
        bundle,
        root,
        files,
        "b" * 40,
        "42",
        "1",
        "app",
        "amd64",
        trust.digest(b"mock root"),
        "sha256:" + "a" * 64,
        verifier,
    ]
    return args, record


def test_mocked_signature_requires_exact_workflow_and_does_not_authorize_release(evidence):
    args, _ = evidence
    result = producer.verify(*args)
    assert result["producer_signature_verified"] is True
    assert result["release_authorized"] is False
    command = args[-1].calls[-1]
    assert "--key" in command
    assert "--insecure-ignore-tlog" in command


@pytest.mark.parametrize("mutation", ["source", "run", "subject", "root", "symlink"])
def test_refuses_substitution(evidence, mutation, tmp_path):
    args, _ = evidence
    if mutation == "source":
        args[4] = "c" * 40
    elif mutation == "run":
        args[5] = "43"
    elif mutation == "subject":
        (args[3] / "app-amd64.tar").write_bytes(b"different")
    elif mutation == "root":
        args[2].write_bytes(b"different")
    else:
        target = args[3] / "app-amd64.tar"
        target.unlink()
        target.symlink_to(tmp_path / "other")
    with pytest.raises(trust.TrustError):
        producer.verify(*args)


@pytest.mark.parametrize(
    "name,field",
    [
        ("source-receipt.json", "source"),
        ("job-outcomes.json", "critical_outcome"),
    ],
)
def test_refuses_signed_but_contradictory_receipt(evidence, name, field):
    args, record = evidence
    path = args[3] / name
    value = json.loads(path.read_bytes())
    value[field] = "different"
    path.write_text(json.dumps(value))
    record["subjects"][name] = producer.file_digest(path)
    args[0].write_bytes(release_manifest.canonical(record))
    with pytest.raises(trust.TrustError):
        producer.verify(*args)
