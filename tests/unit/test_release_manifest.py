"""Offline inventory and actual raw-key candidate-signature verification negatives."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.ci import oci_index, release_manifest
from scripts.ci.release_candidate import assemble
from test_release_candidate import native_export

SOURCE = "a" * 40


@pytest.fixture
def candidate(tmp_path):
    for architecture in ("amd64", "arm64"):
        native_export(tmp_path / f"{architecture}.tar", architecture)
    layouts = []
    for kind in ("app", "backup"):
        layout = tmp_path / kind
        assemble(tmp_path / "amd64.tar", tmp_path / "arm64.tar", layout)
        layouts.append(layout)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "standalone.tar.gz").write_bytes(b"bounded synthetic package")
    (assets / "chart.tgz").write_bytes(b"bounded synthetic chart")
    manifest = release_manifest.build(SOURCE, *layouts, assets)
    path = tmp_path / "release-manifest.json"
    data = release_manifest.canonical(manifest)
    path.write_bytes(data)
    return path, oci_index._sha256(data), layouts, assets, manifest


def test_manifest_rehashes_complete_graph_and_records_unverified_trust(candidate):
    path, digest, layouts, assets, manifest = candidate
    assert release_manifest.verify(path, digest, SOURCE, *layouts, assets) == manifest
    assert (
        release_manifest.canonical(release_manifest.build(SOURCE, *layouts, assets))
        == path.read_bytes()
    )
    assert manifest["declared_source"] == SOURCE
    for image in manifest["images"].values():
        for child in image["platforms"].values():
            assert set(child) == {"manifest", "config", "sbom", "provenance"}
            for predicate in ("sbom", "provenance"):
                assert oci_index.DIGEST.fullmatch(child[predicate]["digest"])
    assert not any(manifest["trust"].values())
    plan = release_manifest.promotion_plan(manifest)
    assert plan["executable"] is plan["publication_authorized"] is False
    assert (
        "authenticated_builder_source_and_subject_verification" in plan["required_before_promotion"]
    )
    assert "partial_failure_policy" in plan
    assert plan["manifest_digest"] == digest


@pytest.mark.parametrize(
    "case", ["source", "external_digest", "trust", "extra_field", "duplicate", "noncanonical"]
)
def test_manifest_refuses_changed_trust_source_or_structure(candidate, case):
    path, digest, layouts, assets, manifest = candidate
    source = SOURCE
    if case == "source":
        source = "b" * 40
    elif case == "external_digest":
        digest = "sha256:" + "b" * 64
    elif case == "trust":
        manifest["trust"]["source_binding_verified"] = True
        path.write_bytes(release_manifest.canonical(manifest))
        digest = oci_index._sha256(path.read_bytes())
    elif case == "extra_field":
        manifest["authenticated"] = True
        path.write_bytes(release_manifest.canonical(manifest))
        digest = oci_index._sha256(path.read_bytes())
    elif case == "duplicate":
        data = path.read_bytes().replace(
            b'"schema_version":1', b'"schema_version":1,"schema_version":1'
        )
        path.write_bytes(data)
        digest = oci_index._sha256(data)
    else:
        path.write_text(json.dumps(manifest, indent=2))
        digest = oci_index._sha256(path.read_bytes())
    with pytest.raises(ValueError):
        release_manifest.verify(path, digest, source, *layouts, assets)


@pytest.mark.parametrize(
    "case", ["layer", "statement", "asset", "extra_asset", "missing_asset", "symlink"]
)
def test_verify_rehashes_bytes_instead_of_trusting_candidate_report(candidate, case):
    path, digest, layouts, assets, manifest = candidate
    if case in ("layer", "statement"):
        blobs = layouts[0] / "blobs/sha256"
        child = manifest["images"]["app"]["platforms"]["linux/amd64"]
        if case == "statement":
            target = blobs / child["provenance"]["digest"][7:]
        else:
            runtime = json.loads((blobs / child["manifest"][7:]).read_bytes())
            target = blobs / runtime["layers"][0]["digest"][7:]
        target.write_bytes(b"changed bytes")
    elif case == "asset":
        (assets / "chart.tgz").write_bytes(b"changed")
    elif case == "extra_asset":
        (assets / "extra.txt").write_bytes(b"extra")
    elif case == "missing_asset":
        (assets / "chart.tgz").unlink()
    else:
        (assets / "chart.tgz").unlink()
        (assets / "chart.tgz").symlink_to(path)
    with pytest.raises((ValueError, OSError)):
        release_manifest.verify(path, digest, SOURCE, *layouts, assets)


def _key(root: Path, name: str) -> Path:
    key = root / name
    subprocess.run(  # noqa: S603 - local ephemeral test key only
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
    )
    return key


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "wrong_key",
        "identity",
        "namespace",
        "tampered",
        "unsigned",
        "wildcard_policy",
        "wrong_digest",
    ],
)
def test_actual_offline_operator_signature_verifier(candidate, tmp_path, case):
    path, _, _, _, _ = candidate
    key = _key(tmp_path, "operator-key")
    namespace = "wrong-namespace" if case == "namespace" else release_manifest.NAMESPACE
    result = subprocess.run(  # noqa: S603 - local ephemeral signature, no service or network
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace],
        input=path.read_bytes(),
        capture_output=True,
        check=True,
    )
    signature = tmp_path / "candidate.sig"
    signature.write_bytes(result.stdout if case != "unsigned" else b"")
    identity = "operator@example.invalid"
    public = key.with_suffix(".pub").read_text().split()[:2]
    if case == "wrong_key":
        public = _key(tmp_path, "other-key").with_suffix(".pub").read_text().split()[:2]
    policy = tmp_path / "allowed-signers"
    policy.write_text(" ".join(["*" if case == "wildcard_policy" else identity, *public]) + "\n")
    if case == "tampered":
        path.write_bytes(path.read_bytes() + b" ")
    if case == "identity":
        identity = "different@example.invalid"
    expected_digest = (
        "sha256:" + "b" * 64 if case == "wrong_digest" else oci_index._sha256(path.read_bytes())
    )
    if case == "valid":
        release_manifest.verify_operator_signature(
            path, signature, policy, identity, expected_digest=expected_digest
        )
    else:
        with pytest.raises(ValueError):
            release_manifest.verify_operator_signature(
                path, signature, policy, identity, expected_digest=expected_digest
            )


def test_oversized_and_nonregular_inventory_files_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(release_manifest, "MAX_BLOB_BYTES", 8)
    path = tmp_path / "oversized"
    path.write_bytes(b"a" * 9)
    with pytest.raises(ValueError):
        release_manifest.Inventory().record(path)
    with pytest.raises(ValueError):
        release_manifest.Inventory().record(tmp_path)


def test_total_byte_and_member_limits_are_enforced(tmp_path, monkeypatch):
    path = tmp_path / "file"
    path.write_bytes(b"bounded")
    monkeypatch.setattr(release_manifest, "MAX_TOTAL_BYTES", 8)
    inventory = release_manifest.Inventory()
    inventory.record(path)
    with pytest.raises(ValueError):
        inventory.record(path)
    monkeypatch.setattr(release_manifest.oci_archive, "MAX_MEMBERS", 0)
    with pytest.raises(ValueError):
        release_manifest.Inventory().record(path)


def test_cli_build_verify_and_inert_plan_require_external_digest(candidate, tmp_path):
    path, digest, layouts, assets, _ = candidate
    base = [sys.executable, "-m", "scripts.ci.release_manifest"]
    inputs = [SOURCE, *map(str, layouts), str(assets)]
    root = Path(__file__).resolve().parents[2]

    def run(arguments):
        return subprocess.run(  # noqa: S603 - fixed offline helper, bounded local fixtures
            [*base, *arguments], cwd=root, capture_output=True, check=False
        )

    destination = tmp_path / "new-manifest.json"
    assert run(["build", *inputs, str(destination)]).returncode == 0
    assert destination.read_bytes() == path.read_bytes()
    assert run(["build", *inputs, str(destination)]).returncode != 0
    assert run(["build", *inputs, str(assets / "manifest.json")]).returncode != 0
    assert not (assets / "manifest.json").exists()
    assert run(["verify", *inputs, str(path)]).returncode != 0
    assert run(["verify", *inputs, str(path), "--expected-digest", digest]).returncode == 0
    result = run(["plan", *inputs, str(path), "--expected-digest", digest])
    assert result.returncode == 0
    assert json.loads(result.stdout)["executable"] is False
    assert (
        run(
            [
                "verify",
                *inputs,
                str(path),
                "--expected-digest",
                digest,
                "--signature",
                "incomplete-input.sig",
            ]
        ).returncode
        != 0
    )
