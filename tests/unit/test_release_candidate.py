import hashlib
import io
import json
import posixpath
import re
import tarfile
from pathlib import Path

import pytest
from scripts.ci import oci_index
from scripts.ci.release_candidate import assemble
from scripts.ci.release_package import package, verify


def native_export(
    path: Path, arch: str, *, case: str = "valid", labels: dict | None = None
) -> None:
    blobs = {}

    def store(value):
        data = json.dumps(value).encode() if isinstance(value, dict) else value
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        blobs[digest[7:]] = data
        return {"digest": digest, "size": len(data)}

    configuration = {"os": "linux", "architecture": "amd64" if case == "config" else arch}
    if labels is not None:
        configuration["config"] = {"Labels": labels}
    config = store(configuration)
    layer = store(f"synthetic layer {arch}".encode())
    runtime = store(
        {
            "schemaVersion": 2,
            "mediaType": oci_index.MANIFEST,
            "config": {"mediaType": oci_index.OCI_CONFIG, **config},
            "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar", **layer}],
        }
    )
    predicates = ["https://slsa.dev/provenance/v0.2", "https://spdx.dev/Document"]
    layers = []
    for predicate in predicates[:1] if case == "sbom" else predicates:
        statement = store(
            {
                "_type": "https://in-toto.io/Statement/v1",
                "subject": [{"digest": {"sha256": runtime["digest"][7:]}}],
                "predicateType": predicate,
                "predicate": {},
            }
        )
        layers.append({"mediaType": oci_index.INTOTO, **statement})
    attachment_config = store({})
    attachment = store(
        {
            "schemaVersion": 2,
            "mediaType": oci_index.MANIFEST,
            "config": {"mediaType": oci_index.OCI_CONFIG, **attachment_config},
            "layers": layers,
        }
    )
    candidate = store(
        {
            "schemaVersion": 2,
            "mediaType": oci_index.INDEX,
            "manifests": [
                {
                    "mediaType": oci_index.MANIFEST,
                    **runtime,
                    "platform": {"os": "linux", "architecture": arch},
                },
                {
                    "mediaType": oci_index.MANIFEST,
                    **attachment,
                    "platform": {"os": "unknown", "architecture": "unknown"},
                    "annotations": {
                        oci_index.REFERENCE_TYPE: "attestation-manifest",
                        oci_index.REFERENCE_DIGEST: runtime["digest"],
                    },
                },
            ],
        }
    )
    if case == "missing_layer":
        del blobs[layer["digest"][7:]]
    if case == "corrupt":
        blobs[layer["digest"][7:]] += b"bad"
    with tarfile.open(path, "w") as archive:
        files = {
            "oci-layout": b'{"imageLayoutVersion":"1.0.0"}',
            "index.json": json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": oci_index.INDEX,
                    "manifests": [{"mediaType": oci_index.INDEX, **candidate}],
                }
            ).encode(),
            **{"blobs/sha256/" + key: value for key, value in blobs.items()},
        }
        if case == "traversal":
            files["../escape"] = b"bad"
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))


def test_native_exports_assemble_complete_unpublished_index(tmp_path):
    for arch in ("amd64", "arm64"):
        native_export(tmp_path / f"{arch}.tar", arch)
    result = assemble(tmp_path / "amd64.tar", tmp_path / "arm64.tar", tmp_path / "layout")
    assert set(result["images"]) == {"linux/amd64", "linux/arm64"}
    assert result["published"] is result["authenticated"] is False
    assert len(result["predicates"]["linux/arm64"]) == 2
    with pytest.raises(FileExistsError):
        assemble(tmp_path / "amd64.tar", tmp_path / "arm64.tar", tmp_path / "layout")


@pytest.mark.parametrize("case", ["config", "sbom", "missing_layer", "corrupt", "traversal"])
def test_native_exports_reject_incomplete_or_forged_bytes(tmp_path, case):
    native_export(tmp_path / "amd64.tar", "amd64")
    native_export(tmp_path / "arm64.tar", "arm64", case=case)
    with pytest.raises((oci_index.IndexError, OSError)):
        assemble(tmp_path / "amd64.tar", tmp_path / "arm64.tar", tmp_path / "layout")
    assert not (tmp_path / "escape").exists()


def test_wrong_native_architecture_is_refused(tmp_path):
    native_export(tmp_path / "one.tar", "amd64")
    with pytest.raises(oci_index.IndexError):
        assemble(tmp_path / "one.tar", tmp_path / "one.tar", tmp_path / "layout")


def test_standalone_package_is_reproducible_and_inventory_is_exact(tmp_path):
    import subprocess

    root = Path(__file__).resolve().parents[2]
    source = (
        subprocess.check_output(  # noqa: S603 - fixed read-only command
            ["/usr/bin/git", "-C", str(root), "rev-parse", "HEAD"]
        )
        .decode()
        .strip()
    )
    package(root, source, tmp_path / "one")
    package(root, source, tmp_path / "two")
    verify(tmp_path / "one")
    with tarfile.open(tmp_path / "one/knowledge-vault-standalone.tar.gz") as archive:
        guide = "knowledge-vault-standalone/docs/runbooks/release-candidate.md"
        content = archive.extractfile(guide).read().decode()
        members = set(archive.getnames())
        releasing = "knowledge-vault-standalone/RELEASING.md"
        trust_guide = "docs/reviews/task-0018-release-trust-policy.md"
        assert f"]({trust_guide})" in archive.extractfile(releasing).read().decode()
        assert f"knowledge-vault-standalone/{trust_guide}" in members
        for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", content):
            target = target.split("#", 1)[0]
            if target and "://" not in target:
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(guide), target))
                assert resolved in members, f"Packaged candidate guide has missing target: {target}"
    assert (tmp_path / "one/knowledge-vault-standalone.tar.gz").read_bytes() == (
        tmp_path / "two/knowledge-vault-standalone.tar.gz"
    ).read_bytes()
    (tmp_path / "one/extra").write_text("unlisted")
    with pytest.raises(ValueError):
        verify(tmp_path / "one")


@pytest.mark.parametrize("case", ["corrupt", "duplicate", "traversal", "symlink"])
def test_release_asset_verification_refuses_tampering(tmp_path, case):
    asset = tmp_path / "asset.tgz"
    asset.write_bytes(b"valid")
    checksum = hashlib.sha256(b"valid").hexdigest()
    manifest = f"{checksum}  asset.tgz\n"
    if case == "corrupt":
        asset.write_bytes(b"changed")
    elif case == "duplicate":
        manifest += manifest
    elif case == "traversal":
        manifest = f"{checksum}  ../asset.tgz\n"
    else:
        asset.unlink()
        asset.symlink_to(tmp_path / "target")
    (tmp_path / "SHA256SUMS").write_text(manifest)
    with pytest.raises(ValueError):
        verify(tmp_path)
