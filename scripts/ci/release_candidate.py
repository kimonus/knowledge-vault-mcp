"""Assemble two native OCI exports offline; verify bytes, never authenticate or publish.

The caller supplies trusted local paths. Output must be a fresh private directory. All tar
paths are allowlisted, all blobs are streamed and hashed, and no archive paths are extracted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tarfile
from pathlib import Path

from scripts.ci import oci_archive, oci_index

MAX_EXPORT_BYTES = 32 * 1024**3


def _stage(
    archive_path: Path,
    output: Path,
    expected_arch: str,
    *,
    export_metadata: dict[str, bytes] | None = None,
) -> list[dict]:
    seen: set[str] = set()
    metadata: dict[str, bytes] = {}
    total = 0
    with tarfile.open(archive_path, "r:") as archive:
        for count, member in enumerate(archive, 1):
            name = member.name.removeprefix("./")
            if count > oci_archive.MAX_MEMBERS:
                raise oci_index.IndexError("too many archive members")
            if member.isdir() and name in ("", ".", "blobs", "blobs/sha256"):
                continue
            if not member.isfile() or name in seen:
                raise oci_index.IndexError("unsupported or duplicate archive member")
            seen.add(name)
            total += member.size
            if not 0 <= member.size <= MAX_EXPORT_BYTES or total > MAX_EXPORT_BYTES:
                raise oci_index.IndexError("export exceeds byte limit")
            source = archive.extractfile(member)
            if source is None:
                raise oci_index.IndexError("missing archive member")
            with source:
                if name in ("index.json", "oci-layout"):
                    if member.size > oci_index.MAX_BYTES:
                        raise oci_index.IndexError("export metadata exceeds byte limit")
                    metadata[name] = source.read(oci_index.MAX_BYTES + 1)
                elif oci_archive.BLOB_PATH.fullmatch(name):
                    destination = output / name
                    temporary = output / "incoming"
                    digest = hashlib.sha256()
                    copied = 0
                    with temporary.open("xb") as target:
                        while chunk := source.read(1024 * 1024):
                            copied += len(chunk)
                            if copied > member.size:
                                raise oci_index.IndexError("oversized blob")
                            digest.update(chunk)
                            target.write(chunk)
                    if copied != member.size or digest.hexdigest() != destination.name:
                        raise oci_index.IndexError("blob byte digest mismatch")
                    if destination.exists():
                        temporary.unlink()  # Identical digest, verified before reuse.
                    else:
                        temporary.rename(destination)
                else:
                    raise oci_index.IndexError("unexpected archive path")
    if oci_index._parse_json(metadata.get("oci-layout", b"{}")) != {"imageLayoutVersion": "1.0.0"}:
        raise oci_index.IndexError("invalid OCI layout")
    root = oci_index._parse_json(metadata.get("index.json", b"{}"))
    if not isinstance(root, dict) or root.get("schemaVersion") != 2:
        raise oci_index.IndexError("invalid export index")
    entries = root.get("manifests")
    if (
        root.get("mediaType") != oci_index.INDEX
        or not isinstance(entries, list)
        or len(entries) != 1
    ):
        raise oci_index.IndexError("expected one native candidate index")
    digest, size = oci_index._descriptor(entries[0], oci_index.INDEX, oci_index.MAX_BYTES)
    blobs = output / "blobs/sha256"
    data = oci_index._read_regular(str(blobs / digest[7:]), oci_index.MAX_BYTES)
    if len(data) != size or oci_index._sha256(data) != digest:
        raise oci_index.IndexError("native candidate mismatch")
    index = oci_index._parse_json(data)
    if not isinstance(index, dict) or index.get("schemaVersion") != 2:
        raise oci_index.IndexError("invalid native index")
    descriptors = index.get("manifests")
    if index.get("mediaType") != oci_index.INDEX or not isinstance(descriptors, list):
        raise oci_index.IndexError("invalid native descriptors")
    if any(not isinstance(d, dict) or not isinstance(d.get("platform"), dict) for d in descriptors):
        raise oci_index.IndexError("invalid descriptor")
    runnable = [d for d in descriptors if d.get("platform", {}).get("os") != "unknown"]
    if len(runnable) != 1 or runnable[0].get("platform", {}).get("architecture") != expected_arch:
        raise oci_index.IndexError("native archive architecture mismatch")
    if export_metadata is not None:
        export_metadata.update(metadata)
    return descriptors


def assemble(amd64: Path, arm64: Path, output: Path) -> dict:
    """Produce a complete OCI layout retaining native children and BuildKit attachments."""
    output.mkdir(mode=0o700)
    (output / "blobs/sha256").mkdir(parents=True, mode=0o700)
    descriptors = _stage(amd64, output, "amd64") + _stage(arm64, output, "arm64")
    index = {"schemaVersion": 2, "mediaType": oci_index.INDEX, "manifests": descriptors}
    data = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
    candidate = oci_index._sha256(data)
    candidate_path = output / "blobs/sha256" / candidate[7:]
    candidate_path.write_bytes(data)
    blobs = str(output / "blobs/sha256")
    images = oci_index.verify_integrity(str(candidate_path), candidate, blobs)
    predicates = oci_index.verify_attestation_bindings(str(candidate_path), candidate, blobs)
    for descriptor in descriptors:
        manifest_digest, _ = oci_index._descriptor(
            descriptor, oci_index.MANIFEST, oci_index.MAX_MANIFEST_BYTES
        )
        manifest = oci_index._parse_json(
            oci_index._read_regular(
                str(Path(blobs) / manifest_digest[7:]), oci_index.MAX_MANIFEST_BYTES
            )
        )
        if not isinstance(manifest, dict) or not isinstance(manifest.get("layers"), list):
            raise oci_index.IndexError("invalid manifest graph")
        for item in [manifest.get("config"), *manifest["layers"]]:
            if not isinstance(item, dict):
                raise oci_index.IndexError("invalid blob descriptor")
            blob_digest = oci_index._digest(item.get("digest"))
            size = item.get("size")
            if type(size) is not int or (Path(blobs) / blob_digest[7:]).stat().st_size != size:
                raise oci_index.IndexError("referenced blob size mismatch")
    # Check runtime config architecture independently of descriptor platform labels. All layer
    # and config bytes were hashed while staging; now require every referenced blob and size.
    for platform, digest in images.items():
        manifest = oci_index._parse_json((Path(blobs) / digest[7:]).read_bytes())
        if not isinstance(manifest, dict) or not isinstance(manifest.get("layers"), list):
            raise oci_index.IndexError("invalid runnable manifest")
        config_digest, _ = oci_index._descriptor(
            manifest.get("config"), oci_index.OCI_CONFIG, oci_index.MAX_MANIFEST_BYTES
        )
        config = oci_index._parse_json(
            oci_index._read_regular(
                str(Path(blobs) / config_digest[7:]), oci_index.MAX_MANIFEST_BYTES
            )
        )
        if (
            not isinstance(config, dict)
            or f"{config.get('os')}/{config.get('architecture')}" != platform
        ):
            raise oci_index.IndexError("runtime config architecture mismatch")
        for descriptor in [manifest["config"], *manifest["layers"]]:
            blob_digest = oci_index._digest(descriptor.get("digest"))
            size = descriptor.get("size")
            if type(size) is not int or (Path(blobs) / blob_digest[7:]).stat().st_size != size:
                raise oci_index.IndexError("runtime blob size mismatch")
    (output / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    (output / "index.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": oci_index.INDEX,
                "manifests": [
                    {"mediaType": oci_index.INDEX, "digest": candidate, "size": len(data)}
                ],
            },
            sort_keys=True,
        )
    )
    report = {
        "candidate_index": candidate,
        "images": images,
        "predicates": predicates,
        "authenticated": False,
        "published": False,
    }
    (output / "candidate.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("amd64", type=Path)
    parser.add_argument("arm64", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(assemble(args.amd64, args.arm64, args.output), sort_keys=True))
    except (OSError, ValueError, tarfile.TarError, RecursionError, AttributeError) as exc:
        # A failed directory is deliberately retained for inspection; never resume into it.
        parser.exit(1, f"release candidate refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
