import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from scripts.ci import native_backup_archive as converter
from scripts.ci import oci_index


def backup_export(
    path: Path,
    architecture: str = "amd64",
    case: str = "valid",
    count: int = 1,
    kind: str = "backup",
) -> dict:
    objects = {}

    def store(value):
        raw = json.dumps(value).encode() if isinstance(value, dict) else value
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        objects[digest[7:]] = raw
        return {"digest": digest, "size": len(raw)}

    raw_layers, layers, diff_ids = [], [], []
    for number in range(count):
        layer_data = io.BytesIO()
        with tarfile.open(fileobj=layer_data, mode="w") as layer_archive:
            item = tarfile.TarInfo(f"synthetic-marker-{number}")
            value = f"synthetic-{number}".encode()
            item.size = len(value)
            layer_archive.addfile(item, io.BytesIO(value))
        uncompressed = layer_data.getvalue()
        raw_layers.append(uncompressed)
        layers.append(store(gzip.compress(uncompressed, mtime=0)))
        diff_ids.append("sha256:" + hashlib.sha256(uncompressed).hexdigest())
    user, entrypoint = (
        ("10001:10001", "knowledge-vault-api")
        if kind == "app"
        else ("999:999", "/usr/local/bin/knowledge-vault-backup")
    )
    config = store(
        {
            "os": "linux",
            "architecture": architecture,
            "config": {
                "User": "0:0" if case == "root" else user,
                "Entrypoint": [entrypoint],
            },
            "rootfs": {
                "type": "layers",
                "diff_ids": ["sha256:" + "a" * 64] if case == "diff_id" else diff_ids,
            },
        }
    )
    manifest = store(
        {
            "schemaVersion": 2,
            "mediaType": oci_index.MANIFEST,
            "config": {"mediaType": oci_index.OCI_CONFIG, **config},
            "layers": [
                {
                    "mediaType": "application/vnd.oci.image.layer.v1.tar+"
                    + ("zstd" if case == "encoding" else "gzip"),
                    **layer,
                }
                for layer in layers
            ],
        }
    )
    entry = {
        "mediaType": oci_index.MANIFEST,
        **manifest,
        "platform": {"os": "linux", "architecture": architecture},
    }
    candidate = store(
        {
            "schemaVersion": 2,
            "mediaType": oci_index.INDEX,
            "manifests": [entry, entry] if case == "duplicate" else [entry],
        }
    )
    if case == "corrupt":
        objects[layers[0]["digest"][7:]] += b"bad"
    files = {
        "oci-layout": b'{"imageLayoutVersion":"1.0.0"}',
        "index.json": json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": oci_index.INDEX,
                "manifests": [{"mediaType": oci_index.INDEX, **candidate}],
            }
        ).encode(),
        **{"blobs/sha256/" + key: value for key, value in objects.items()},
    }
    if case == "traversal":
        files["../escaped"] = b"bad"
    with tarfile.open(path, "w") as archive:
        for name, value in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(value)
            archive.addfile(item, io.BytesIO(value))
    return {
        "config": objects[config["digest"][7:]],
        "config_digest": config["digest"],
        "manifest_digest": manifest["digest"],
        "layer": raw_layers[0],
        "layers": raw_layers,
        "diff_id": diff_ids[0],
        "diff_ids": diff_ids,
    }


@pytest.mark.parametrize("architecture", ["amd64", "arm64"])
def test_conversion_preserves_exact_config_and_uncompressed_layer_identity(tmp_path, architecture):
    expected = backup_export(tmp_path / "native.tar", architecture)
    output = tmp_path / "docker.tar"
    report = converter.convert(tmp_path / "native.tar", architecture, output)
    assert report["expected_docker_image_id"] == expected["config_digest"]
    assert report["oci_child_digest"] == expected["manifest_digest"]
    assert report["uncompressed_layer_digests"] == [expected["diff_id"]]
    assert report["published"] is report["source_authenticated"] is False
    with tarfile.open(output) as archive:
        manifest = json.load(archive.extractfile("manifest.json"))[0]
        assert manifest["RepoTags"] == []
        assert archive.extractfile(manifest["Config"]).read() == expected["config"]
        assert archive.extractfile(manifest["Layers"][0]).read() == expected["layer"]
    with pytest.raises(FileExistsError):
        converter.convert(tmp_path / "native.tar", architecture, output)


@pytest.mark.parametrize(
    "case", ["root", "diff_id", "encoding", "duplicate", "corrupt", "traversal"]
)
def test_wrong_or_unsafe_image_never_creates_docker_output(tmp_path, case):
    backup_export(tmp_path / "native.tar", case=case)
    with pytest.raises((ValueError, OSError)):
        converter.convert(tmp_path / "native.tar", "amd64", tmp_path / "docker.tar")
    assert not (tmp_path / "docker.tar").exists()
    assert not (tmp_path / "escaped").exists()
    assert not list(tmp_path.glob("kv-native-backup-*"))


def test_wrong_native_architecture_and_expansion_limit_refuse_before_output(tmp_path, monkeypatch):
    backup_export(tmp_path / "native.tar")
    with pytest.raises(ValueError):
        converter.convert(tmp_path / "native.tar", "arm64", tmp_path / "docker.tar")
    monkeypatch.setattr(converter, "MAX_LAYER_BYTES", 4)
    with pytest.raises(ValueError, match="limit"):
        converter.convert(tmp_path / "native.tar", "amd64", tmp_path / "docker.tar")
    assert not (tmp_path / "docker.tar").exists()


def test_multiple_layers_keep_order_and_enforce_aggregate_expansion_limit(tmp_path, monkeypatch):
    expected = backup_export(tmp_path / "native.tar", count=2)
    report = converter.convert(tmp_path / "native.tar", "amd64", tmp_path / "docker.tar")
    assert report["uncompressed_layer_digests"] == expected["diff_ids"]
    with tarfile.open(tmp_path / "docker.tar") as archive:
        manifest = json.load(archive.extractfile("manifest.json"))[0]
        assert [archive.extractfile(name).read() for name in manifest["Layers"]] == expected[
            "layers"
        ]
        assert (
            json.load(archive.extractfile(manifest["Config"]))["rootfs"]["diff_ids"]
            == expected["diff_ids"]
        )
    monkeypatch.setattr(converter, "MAX_TOTAL_BYTES", len(expected["layers"][0]) + 1)
    with pytest.raises(ValueError, match="limit"):
        converter.convert(tmp_path / "native.tar", "amd64", tmp_path / "second.tar")
    assert not (tmp_path / "second.tar").exists()


def test_exact_app_import_cannot_be_substituted_for_backup(tmp_path):
    source = tmp_path / "app.tar"
    expected = backup_export(source, kind="app")
    output = tmp_path / "app-load.tar"
    report = converter.convert(source, "amd64", output, kind="app")
    assert report["oci_child_digest"] == expected["manifest_digest"]
    assert report["config_digest"] == expected["config_digest"]
    with pytest.raises(ValueError):
        converter.convert(source, "amd64", tmp_path / "wrong.tar")
    with pytest.raises(ValueError):
        converter.convert(source, "amd64", tmp_path / "wrong.tar", kind="other")
