"""Materialize one verified native OCI export for scanners that require a directory.

No arbitrary tar paths are extracted. The caller supplies quiescent local inputs and a fresh
output directory beneath a trusted parent. Original root/index/config/layer bytes are preserved.
Directory materialization verifies byte/subject consistency, never producer/source authenticity.
"""

from __future__ import annotations

import argparse
import json
import tarfile
from pathlib import Path

from scripts.ci import oci_index, release_candidate


def materialize(archive: Path, architecture: str, output: Path) -> dict:
    if architecture not in {"amd64", "arm64"}:
        raise ValueError("unsupported native architecture")
    output.mkdir(mode=0o700)
    (output / "blobs/sha256").mkdir(parents=True, mode=0o700)
    metadata: dict[str, bytes] = {}
    descriptors = release_candidate._stage(archive, output, architecture, export_metadata=metadata)
    root = oci_index._parse_json(metadata["index.json"])
    assert isinstance(root, dict)
    index_digest, _ = oci_index._descriptor(
        root["manifests"][0], oci_index.INDEX, oci_index.MAX_BYTES
    )
    blobs = output / "blobs/sha256"
    candidate = blobs / index_digest[7:]
    required = frozenset({"linux/" + architecture})
    images = oci_index.verify_integrity(
        str(candidate), index_digest, str(blobs), expected_platforms=required
    )
    predicates = oci_index.verify_attestation_bindings(
        str(candidate), index_digest, str(blobs), expected_platforms=required
    )
    # Staging streamed and hashed every blob. Verify all graph references and sizes too;
    # a missing runtime layer must not survive merely because its manifest was valid.
    config_digest = None
    for descriptor in descriptors:
        manifest_digest, manifest_size = oci_index._descriptor(
            descriptor, oci_index.MANIFEST, oci_index.MAX_MANIFEST_BYTES
        )
        raw = oci_index._read_regular(
            str(blobs / manifest_digest[7:]), oci_index.MAX_MANIFEST_BYTES
        )
        if len(raw) != manifest_size or oci_index._sha256(raw) != manifest_digest:
            raise ValueError("native manifest identity differs")
        manifest = oci_index._parse_json(raw)
        if (
            not isinstance(manifest, dict)
            or type(manifest.get("schemaVersion")) is not int
            or manifest["schemaVersion"] != 2
            or manifest.get("mediaType") != oci_index.MANIFEST
            or not isinstance(manifest.get("layers"), list)
        ):
            raise ValueError("invalid native manifest")
        for item in [manifest.get("config"), *manifest["layers"]]:
            if not isinstance(item, dict):
                raise ValueError("invalid native blob descriptor")
            blob_digest = oci_index._digest(item.get("digest"))
            size = item.get("size")
            if (
                type(size) is not int
                or size < 0
                or (blobs / blob_digest[7:]).stat().st_size != size
            ):
                raise ValueError("native referenced blob size differs")
        if manifest_digest in images.values():
            config_digest, _ = oci_index._descriptor(
                manifest["config"], oci_index.OCI_CONFIG, oci_index.MAX_MANIFEST_BYTES
            )
            config = oci_index._parse_json(
                oci_index._read_regular(
                    str(blobs / config_digest[7:]), oci_index.MAX_MANIFEST_BYTES
                )
            )
            if (
                not isinstance(config, dict)
                or config.get("os") != "linux"
                or config.get("architecture") != architecture
            ):
                raise ValueError("native configuration architecture differs")
    # Publish scanner entry points only after the entire graph passed. These exact bytes
    # preserve the exported OCI envelope and child identities, including all attestations.
    for name in ("oci-layout", "index.json"):
        (output / name).write_bytes(metadata[name])
    return {
        "index_digest": index_digest,
        "child_digest": images["linux/" + architecture],
        "config_digest": config_digest,
        "architecture": "linux/" + architecture,
        "predicates": predicates["linux/" + architecture],
        "source_authenticated": False,
        "published": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("architecture", choices=["amd64", "arm64"])
    parser.add_argument("output", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        result = materialize(args.archive, args.architecture, args.output)
        with args.report.open("x") as report:
            json.dump(result, report, sort_keys=True)
            report.write("\n")
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError, RecursionError) as exc:
        parser.exit(1, f"native OCI scanner layout refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
