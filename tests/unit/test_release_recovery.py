import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from scripts.ci import release_manifest, release_recovery


@pytest.fixture
def context(tmp_path: Path):
    tmp_path.chmod(0o700)
    (tmp_path / "policy.json").write_bytes(
        release_manifest.canonical({"source": "a" * 40, "tag": "v0.0.0"})
    )
    (tmp_path / "authorization.json").write_bytes(
        release_manifest.canonical({"scope": "synthetic", "reviewed_on": "2026-12-03"})
    )
    environment = {"GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "123", "GITHUB_REF": "refs/tags/v0.0.0"}
    return tmp_path, environment, release_recovery.identity(tmp_path, environment)


def test_original_asset_set_is_atomically_sealed_and_reused(context):
    directory, _, identity = context
    root = directory / "recovery"
    release_recovery.capture(root, identity, "sha256:" + "b" * 64)
    assets = directory / "built"
    assets.mkdir(mode=0o700)
    original = b"synthetic nondeterministic signature bytes must remain identical"
    (assets / "bundle.json").write_bytes(original)
    sealed = release_recovery.seal(root, identity, assets)
    assert sealed["assets"]["bundle.json"]["sha256"] == hashlib.sha256(original).hexdigest()
    assert not assets.exists()
    assert release_recovery.seal(root, identity, assets) == sealed
    assert (root / "sealed/release/bundle.json").read_bytes() == original
    (root / "sealed/release/bundle.json").write_bytes(b"changed")
    with pytest.raises(ValueError, match="original sealed"):
        release_recovery.check(root, identity)


def test_renewal_changes_dates_but_never_subject_scope(context):
    directory, environment, expected = context
    grant = json.loads((directory / "authorization.json").read_bytes())
    grant["expires_on"] = "2026-12-10"
    (directory / "authorization.json").write_bytes(release_manifest.canonical(grant))
    assert release_recovery.identity(directory, environment) == expected
    grant["scope"] = "different-candidate"
    (directory / "authorization.json").write_bytes(release_manifest.canonical(grant))
    assert release_recovery.identity(directory, environment) != expected


def test_dashboard_conflict_and_recovery_source_change_refused(context):
    directory, _, identity = context
    root = directory / "recovery"
    release_recovery.capture(root, identity, "sha256:" + "b" * 64)
    with pytest.raises(ValueError, match="dashboard recovery conflict"):
        release_recovery.capture(root, identity, "sha256:" + "c" * 64)
    with pytest.raises(ValueError, match="scope or workflow"):
        release_recovery.check(root, identity | {"source": "d" * 40})


def test_recovery_refuses_symlink_asset(context):
    directory, _, identity = context
    root = directory / "recovery"
    release_recovery.capture(root, identity, "sha256:" + "b" * 64)
    assets = directory / "assets"
    assets.mkdir()
    (assets / "substitution").symlink_to(directory / "policy.json")
    with pytest.raises(ValueError, match="unsafe release"):
        release_recovery.seal(root, identity, assets)


def test_authenticated_zip_hash_and_paths_required_before_restore(tmp_path: Path):
    archive = tmp_path / "original.zip"
    with zipfile.ZipFile(archive, "w") as source:
        source.writestr("../escaped", "synthetic")
    with pytest.raises(ValueError, match="ZIP digest differs"):
        release_recovery.extract(archive, "sha256:" + "0" * 64, tmp_path / "wrong")
    assert not (tmp_path / "wrong").exists()
    digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="unsafe recovery ZIP"):
        release_recovery.extract(archive, digest, tmp_path / "unsafe")
    assert not (tmp_path / "escaped").exists()


def test_complete_sealed_zip_restores_original_bytes(context):
    directory, _, identity = context
    root = directory / "recovery"
    release_recovery.capture(root, identity, "sha256:" + "b" * 64)
    assets = directory / "built"
    assets.mkdir()
    (assets / "asset.tgz").write_bytes(b"unchanged original archive")
    original = release_recovery.seal(root, identity, assets)
    archive = directory / "recovery.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for path in root.rglob("*"):
            if path.is_file():
                output.write(path, path.relative_to(root))
    destination = directory / "recovered"
    release_recovery.extract(
        archive, "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest(), destination
    )
    assert release_recovery.check(destination, identity) == original
    assert (destination / "sealed/release/asset.tgz").read_bytes() == b"unchanged original archive"
