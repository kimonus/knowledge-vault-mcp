"""Convert one verified native OCI app or backup child to Docker's local load format.

No registry or daemon is contacted. Original config bytes and uncompressed layer identities
are preserved; OCI manifest/envelope identity is reported separately from the Docker image ID.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import tarfile
import tempfile
from pathlib import Path

from scripts.ci import oci_index, release_candidate

MAX_LAYER_BYTES = 16 * 1024**3
MAX_TOTAL_BYTES = 32 * 1024**3
MAX_LAYERS = 128
LAYERS = {
    "application/vnd.oci.image.layer.v1.tar": False,
    "application/vnd.oci.image.layer.v1.tar+gzip": True,
}


def convert(archive: Path, architecture: str, output: Path, *, kind: str = "backup") -> dict:
    if architecture not in {"amd64", "arm64"}:
        raise ValueError("unsupported native architecture")
    if kind not in {"app", "backup"}:
        raise ValueError("unsupported native image kind")
    user, entrypoint = (
        ("10001:10001", "knowledge-vault-api")
        if kind == "app"
        else ("999:999", "/usr/local/bin/knowledge-vault-backup")
    )
    # The fresh parent is caller-owned; no member paths are extracted from either tar.
    with tempfile.TemporaryDirectory(prefix="kv-native-backup-", dir=output.parent) as temporary:
        directory = Path(temporary)
        (directory / "blobs/sha256").mkdir(parents=True, mode=0o700)
        entries = release_candidate._stage(archive, directory, architecture)
        runnable = [entry for entry in entries if entry.get("platform", {}).get("os") != "unknown"]
        if len(runnable) != 1 or runnable[0].get("platform", {}).get("os") != "linux":
            raise ValueError("expected one native Linux image")
        descriptor = runnable[0]
        digest, size = oci_index._descriptor(descriptor, oci_index.MANIFEST, oci_index.MAX_BYTES)
        blobs = directory / "blobs/sha256"
        raw = oci_index._read_regular(str(blobs / digest[7:]), oci_index.MAX_BYTES)
        if len(raw) != size or oci_index._sha256(raw) != digest:
            raise ValueError("backup manifest identity differs")
        manifest = oci_index._parse_json(raw)
        if (
            not isinstance(manifest, dict)
            or type(manifest.get("schemaVersion")) is not int
            or manifest["schemaVersion"] != 2
            or manifest.get("mediaType") != oci_index.MANIFEST
        ):
            raise ValueError("invalid backup manifest")
        config_digest, config_size = oci_index._descriptor(
            manifest.get("config"), oci_index.OCI_CONFIG, oci_index.MAX_MANIFEST_BYTES
        )
        config_bytes = oci_index._read_regular(
            str(blobs / config_digest[7:]), oci_index.MAX_MANIFEST_BYTES
        )
        if len(config_bytes) != config_size or oci_index._sha256(config_bytes) != config_digest:
            raise ValueError("backup configuration identity differs")
        config = oci_index._parse_json(config_bytes)
        if (
            not isinstance(config, dict)
            or config.get("os") != "linux"
            or config.get("architecture") != architecture
            or not isinstance(config.get("config"), dict)
            or config["config"].get("User") != user
            or config["config"].get("Entrypoint") != [entrypoint]
        ):
            raise ValueError("expected the native non-root image configuration")
        layers = manifest.get("layers")
        rootfs = config.get("rootfs")
        if (
            not isinstance(layers, list)
            or not 1 <= len(layers) <= MAX_LAYERS
            or not isinstance(rootfs, dict)
            or rootfs.get("type") != "layers"
            or not isinstance(rootfs.get("diff_ids"), list)
            or len(rootfs["diff_ids"]) != len(layers)
        ):
            raise ValueError("invalid backup layer inventory")
        paths = []
        total = 0
        for number, (layer, diff_id) in enumerate(zip(layers, rootfs["diff_ids"], strict=True)):
            if not isinstance(layer, dict) or layer.get("mediaType") not in LAYERS:
                raise ValueError("unsupported backup layer encoding")
            layer_digest = oci_index._digest(layer.get("digest"))
            expected_diff = oci_index._digest(diff_id)
            compressed = blobs / layer_digest[7:]
            if type(layer.get("size")) is not int or compressed.stat().st_size != layer["size"]:
                raise ValueError("backup layer size differs")
            target = directory / f"layer-{number}.tar"
            hasher = hashlib.sha256()
            copied = 0
            with compressed.open("rb") as source, target.open("xb") as destination:
                stream = gzip.GzipFile(fileobj=source) if LAYERS[layer["mediaType"]] else source
                try:
                    while chunk := stream.read(1024 * 1024):
                        copied += len(chunk)
                        total += len(chunk)
                        if copied > MAX_LAYER_BYTES or total > MAX_TOTAL_BYTES:
                            raise ValueError("expanded backup layer limit exceeded")
                        hasher.update(chunk)
                        destination.write(chunk)
                finally:
                    if stream is not source:
                        stream.close()
            if "sha256:" + hasher.hexdigest() != expected_diff:
                raise ValueError("uncompressed backup layer identity differs")
            paths.append(target)
        # Exclusive output creation prevents accidental replacement or reuse after interruption.
        with output.open("xb") as stream, tarfile.open(fileobj=stream, mode="w|") as docker:

            def add(name: str, value: bytes) -> None:
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(value), 0o600
                docker.addfile(member, io.BytesIO(value))

            config_name = config_digest[7:] + ".json"
            add(config_name, config_bytes)
            add(
                "manifest.json",
                json.dumps(
                    [
                        {
                            "Config": config_name,
                            "RepoTags": [],
                            "Layers": [path.name for path in paths],
                        }
                    ]
                ).encode(),
            )
            for path in paths:
                member = tarfile.TarInfo(path.name)
                member.size, member.mode = path.stat().st_size, 0o600
                with path.open("rb") as content:
                    docker.addfile(member, content)
    return {
        "oci_child_digest": digest,
        "config_digest": config_digest,
        "expected_docker_image_id": config_digest,
        "architecture": "linux/" + architecture,
        "uncompressed_layer_digests": rootfs["diff_ids"],
        "layer_count": len(paths),
        "published": False,
        "source_authenticated": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("architecture", choices=["amd64", "arm64"])
    parser.add_argument("output", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--kind", choices=["app", "backup"], default="backup")
    args = parser.parse_args()
    try:
        report = convert(args.archive, args.architecture, args.output, kind=args.kind)
        with args.report.open("x") as output:
            json.dump(report, output, sort_keys=True)
            output.write("\n")
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError, EOFError) as exc:
        parser.exit(1, f"native backup import refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
