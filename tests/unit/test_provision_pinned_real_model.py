"""Provisioning is checksum-bound; unit tests never access the network."""

import hashlib
import io
import json
from pathlib import Path

import pytest
from scripts.ci import provision_pinned_real_model as provisioning


def test_existing_trusted_manifest_has_the_authorized_identity():
    manifest = Path(__file__).resolve().parents[2] / "scripts/ci/fixtures/arm64-real-model.json"
    assert hashlib.sha256(manifest.read_bytes().removesuffix(b"\n")).hexdigest() == (
        provisioning.MANIFEST_SHA256
    )


def test_changed_manifest_is_refused_before_network_or_filesystem_mutation(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}")

    def forbidden(*args, **kwargs):
        pytest.fail("network attempted before trusted manifest verification")

    root = tmp_path / "fixture"
    with pytest.raises(RuntimeError, match="manifest identity"):
        provisioning.provision(root, manifest, open_url=forbidden)
    assert not root.exists()


def test_existing_provisioning_root_is_refused_without_network(tmp_path):
    manifest = Path(__file__).resolve().parents[2] / "scripts/ci/fixtures/arm64-real-model.json"

    def forbidden(*args, **kwargs):
        pytest.fail("existing provisioning directory must never be reused")

    with pytest.raises(FileExistsError):
        provisioning.provision(tmp_path, manifest, open_url=forbidden)


@pytest.mark.parametrize("corrupt", [False, True])
def test_only_pinned_files_are_provisioned_and_checksums_enforced(tmp_path, monkeypatch, corrupt):
    content = b"offline model test fixture"
    names = ["modules.json", "tokenizer_config.json", "model.safetensors"]
    document = {
        "model_id": provisioning.MODEL_ID,
        "revision": provisioning.REVISION,
        "dimensions": 384,
        "files": {n: hashlib.sha256(content).hexdigest() for n in names},
    }
    raw = json.dumps(document).encode()
    manifest = tmp_path / "trusted.json"
    manifest.write_bytes(raw + b"\n")
    monkeypatch.setattr(provisioning, "MANIFEST_SHA256", hashlib.sha256(raw).hexdigest())
    requests = []

    def open_fixture(url, *, timeout):
        assert timeout == 90
        requests.append(url)
        return io.BytesIO(b"tampered" if corrupt else content)

    root = tmp_path / "fixture"
    if corrupt:
        with pytest.raises(RuntimeError, match="checksum differs"):
            provisioning.provision(root, manifest, open_url=open_fixture)
        assert len(requests) == 1
    else:
        result = provisioning.provision(root, manifest, open_url=open_fixture)
        assert result["file_count"] == 3
        assert (root / "model.json").read_bytes() == raw
        assert requests == [
            f"https://huggingface.co/{provisioning.MODEL_ID}/resolve/{provisioning.REVISION}/{name}"
            for name in names
        ]
