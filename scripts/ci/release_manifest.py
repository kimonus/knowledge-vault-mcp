"""Bind unpublished OCI candidates and assets into an offline operator statement.

No registry, signing service or publication operations exist here. Even a verified operator
signature does not authenticate BuildKit's builder, native execution or source claims.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from scripts.ci import oci_archive, oci_index, release_package

NAMESPACE = "knowledge-vault-release-candidate-v1"
MAX_BYTES = 1024 * 1024
MAX_BLOB_BYTES = 32 * 1024**3
MAX_TOTAL_BYTES = 64 * 1024**3
PLATFORMS = ("linux/amd64", "linux/arm64")
KINDS = ("app", "backup")


def canonical(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


class Inventory:
    """Bound every streamed regular-file read, without following a final symlink."""

    def __init__(self) -> None:
        self.total = 0
        self.count = 0

    def record(self, path: Path) -> dict:
        self.count += 1
        if self.count > 2 * oci_archive.MAX_MEMBERS:
            raise ValueError("inventory has too many files")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BLOB_BYTES:
            os.close(fd)
            raise ValueError("unsafe or oversized inventory file")
        with os.fdopen(fd, "rb") as source:
            digest = hashlib.sha256()
            size = 0
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                self.total += len(chunk)
                if size > MAX_BLOB_BYTES or self.total > MAX_TOTAL_BYTES:
                    raise ValueError("inventory byte limit exceeded")
                digest.update(chunk)
            if size != info.st_size:
                raise ValueError("inventory file changed during read")
        return {"digest": "sha256:" + digest.hexdigest(), "size": size}


def _image(layout: Path, inventory: Inventory) -> dict:
    root = oci_index._parse_json(oci_index._read_regular(str(layout / "index.json"), MAX_BYTES))
    if not isinstance(root, dict) or root.get("schemaVersion") != 2:
        raise ValueError("invalid layout root")
    entries = root.get("manifests")
    if (
        root.get("mediaType") != oci_index.INDEX
        or not isinstance(entries, list)
        or len(entries) != 1
    ):
        raise ValueError("expected exactly one candidate index")
    digest, size = oci_index._descriptor(entries[0], oci_index.INDEX, MAX_BYTES)
    blobs = layout / "blobs/sha256"
    candidate = blobs / digest[7:]
    data = oci_index._read_regular(str(candidate), MAX_BYTES)
    if len(data) != size:
        raise ValueError("index size mismatch")
    images = oci_index.verify_integrity(str(candidate), digest, str(blobs))
    oci_index.verify_attestation_bindings(str(candidate), digest, str(blobs))
    index = oci_index._parse_json(data)
    assert isinstance(index, dict)
    children = {platform: {"manifest": child} for platform, child in images.items()}
    platform_by_child = {child: platform for platform, child in images.items()}
    verified = {digest: {"digest": digest, "size": size}}

    def check(descriptor: dict) -> None:
        blob_digest = oci_index._digest(descriptor.get("digest"))
        size = descriptor.get("size")
        if type(size) is not int or size < 0:
            raise ValueError("invalid referenced blob size")
        expected = {"digest": blob_digest, "size": size}
        if blob_digest not in verified:
            verified[blob_digest] = inventory.record(blobs / blob_digest[7:])
        if verified[blob_digest] != expected:
            raise ValueError("referenced blob bytes or size mismatch")

    for descriptor in index["manifests"]:
        check(descriptor)
        manifest = oci_index._parse_json(
            oci_index._read_regular(
                str(blobs / descriptor["digest"][7:]), oci_index.MAX_MANIFEST_BYTES
            )
        )
        if (
            not isinstance(manifest, dict)
            or type(manifest.get("schemaVersion")) is not int
            or manifest["schemaVersion"] != 2
            or manifest.get("mediaType") != oci_index.MANIFEST
            or not isinstance(manifest.get("layers"), list)
        ):
            raise ValueError("invalid image manifest")
        for item in [manifest.get("config"), *manifest["layers"]]:
            if not isinstance(item, dict):
                raise ValueError("invalid manifest blob descriptor")
            check(item)
        if descriptor["digest"] in platform_by_child:
            platform = platform_by_child[descriptor["digest"]]
            config = oci_index._parse_json(
                oci_index._read_regular(
                    str(blobs / manifest["config"]["digest"][7:]), oci_index.MAX_MANIFEST_BYTES
                )
            )
            if (
                not isinstance(config, dict)
                or f"{config.get('os')}/{config.get('architecture')}" != platform
            ):
                raise ValueError("runtime architecture mismatch")
            children[platform]["config"] = manifest["config"]["digest"]
        else:
            target = descriptor["annotations"][oci_index.REFERENCE_DIGEST]
            child = children[platform_by_child[target]]
            for layer in manifest["layers"]:
                statement = oci_index._parse_json(
                    oci_index._read_regular(
                        str(blobs / layer["digest"][7:]), oci_index.MAX_MANIFEST_BYTES
                    )
                )
                assert isinstance(statement, dict)
                key = (
                    "sbom"
                    if statement["predicateType"] == "https://spdx.dev/Document"
                    else "provenance"
                )
                child[key] = {"digest": layer["digest"], "size": layer["size"]}
    return {"index": {"digest": digest, "size": size}, "platforms": children}


def build(source: str, app: Path, backup: Path, assets: Path) -> dict:
    if not release_package.SHA.fullmatch(source):
        raise ValueError("exact separately declared source SHA required")
    inventory = Inventory()
    artifacts = {}
    paths = sorted(assets.iterdir())
    if not paths or len(paths) > 64:
        raise ValueError("empty or oversized artifact inventory")
    for path in paths:
        if not release_package.ASSET.fullmatch(path.name):
            raise ValueError("unsafe artifact basename")
        artifacts[path.name] = inventory.record(path)
    return {
        "schema_version": 1,
        "declared_source": source,
        "images": {"app": _image(app, inventory), "backup": _image(backup, inventory)},
        "artifacts": artifacts,
        "trust": {
            "builder_authenticated": False,
            "source_binding_verified": False,
            "native_execution_verified": False,
            "publication_authorized": False,
        },
    }


def verify(
    path: Path, expected_digest: str, source: str, app: Path, backup: Path, assets: Path
) -> dict:
    data = oci_index._read_regular(str(path), MAX_BYTES)
    if oci_index._sha256(data) != oci_index._digest(expected_digest):
        raise ValueError("manifest differs from separately supplied digest")
    manifest = oci_index._parse_json(data)
    if canonical(manifest) != data or canonical(build(source, app, backup, assets)) != data:
        raise ValueError("manifest source, structure or inventory mismatch")
    assert isinstance(manifest, dict)
    return manifest


def verify_operator_signature(
    path: Path,
    signature: Path,
    allowed_signers: Path,
    identity: str,
    *,
    expected_digest: str | None = None,
) -> None:
    """Optional raw Ed25519 operator statement; never a production workflow trust path."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9@._+-]{0,253}", identity):
        raise ValueError("invalid exact signer identity")
    data = oci_index._read_regular(str(path), MAX_BYTES)
    if expected_digest is not None and oci_index._sha256(data) != oci_index._digest(
        expected_digest
    ):
        raise ValueError("signed candidate differs from separately supplied digest")
    policy = oci_index._read_regular(str(allowed_signers), 65536)
    if len(policy.decode("ascii").splitlines()) != 1:
        raise ValueError("one operator trust key line required")
    fields = policy.decode("ascii").strip().split()
    if len(fields) != 3 or fields[:2] != [identity, "ssh-ed25519"]:
        raise ValueError("one exact identity and raw Ed25519 trust key required")
    signature_bytes = oci_index._read_regular(str(signature), 16384)
    with tempfile.TemporaryDirectory(prefix="kv-manifest-verification-") as temporary:
        root = Path(temporary)
        (root / "allowed-signers").write_bytes(policy)
        (root / "signature").write_bytes(signature_bytes)
        result = subprocess.run(  # noqa: S603 - fixed verifier and namespace, no shell/network
            [
                "/usr/bin/ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(root / "allowed-signers"),
                "-I",
                identity,
                "-n",
                NAMESPACE,
                "-s",
                str(root / "signature"),
            ],
            input=data,
            capture_output=True,
            timeout=30,
            check=False,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
        if result.returncode:
            raise ValueError("operator candidate signature refused")


def promotion_plan(manifest: dict) -> dict:
    """Return inert review requirements; this function cannot perform promotion."""
    return {
        "manifest_digest": oci_index._sha256(canonical(manifest)),
        "declared_source": manifest["declared_source"],
        "index_digests": {kind: manifest["images"][kind]["index"]["digest"] for kind in KINDS},
        "executable": False,
        "publication_authorized": False,
        "required_before_promotion": [
            "independent_native_producer_and_child_scan_review",
            "authenticated_builder_source_and_subject_verification",
            "expected_keyless_workflow_identity_and_signed_tag_verification",
            "final_index_and_asset_manifest_signature_verification",
            "authorized_registry_exact_digest_copy_rehearsal",
            "immutable_version_conflict_and_partial_promotion_review",
            "operator_publication_authorization",
        ],
        "conflict_policy": "refuse_different_existing_version_digest_never_overwrite",
        "partial_failure_policy": "stop_preserve_evidence_no_tag_deletion_or_automatic_rollback",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "verify", "plan"))
    parser.add_argument("source")
    parser.add_argument("app", type=Path)
    parser.add_argument("backup", type=Path)
    parser.add_argument("assets", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--expected-digest")
    parser.add_argument("--signature", type=Path)
    parser.add_argument("--allowed-signers", type=Path)
    parser.add_argument("--identity")
    args = parser.parse_args()
    try:
        if args.command == "build":
            if args.manifest.resolve().is_relative_to(args.assets.resolve()):
                raise ValueError("manifest must be outside its artifact inventory")
            data = canonical(build(args.source, args.app, args.backup, args.assets))
            with args.manifest.open("xb") as output:
                output.write(data)
            return
        if not args.expected_digest:
            raise ValueError("separately supplied manifest digest required")
        supplied = (args.signature, args.allowed_signers, args.identity)
        if any(supplied):
            if not all(supplied):
                raise ValueError("all operator signature verification inputs required")
            verify_operator_signature(
                args.manifest, *supplied, expected_digest=args.expected_digest
            )
        manifest = verify(
            args.manifest, args.expected_digest, args.source, args.app, args.backup, args.assets
        )
        if args.command == "plan":
            print(canonical(promotion_plan(manifest)).decode(), end="")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        subprocess.SubprocessError,
    ) as exc:
        parser.exit(1, f"release manifest refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
