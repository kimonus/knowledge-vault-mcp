"""Download exact-run native artifacts, verify authenticated ZIP digests, then safely extract.

Unlike download-action warnings, a digest mismatch is fatal. Original ZIPs and OCI exports
remain unmodified. Only the producer's fixed native files may be extracted.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from scripts.ci import (
    native_runtime_evidence,
    oci_index,
    release_context,
    release_manifest,
    release_package,
    release_trust,
)

MAX_ARCHIVE = 40 * 1024**3
MAX_TOTAL = 64 * 1024**3


def archive(api, artifact, output, *, max_bytes: int = MAX_ARCHIVE):
    identifier = artifact.get("id")
    expected = artifact.get("digest", "")
    if (
        type(identifier) is not int
        or identifier <= 0
        or not release_trust.DIGEST.fullmatch(expected)
    ):
        raise ValueError("authenticated native artifact identity unavailable")
    connection = http.client.HTTPSConnection("api.github.com", timeout=60)
    try:
        connection.request(
            "GET",
            f"/repos/{release_trust.REPOSITORY}/actions/artifacts/{identifier}/zip",
            headers={"Authorization": "Bearer " + api.token, "User-Agent": "kv-release-v1"},
        )
        response = connection.getresponse()
        if response.status == 302:
            parsed = urlsplit(response.getheader("Location", ""))
            host = parsed.hostname or ""
            if (
                parsed.scheme != "https"
                or parsed.username
                or parsed.password
                or parsed.port not in {None, 443}
                or parsed.fragment
                or not (
                    host.endswith(".blob.core.windows.net")
                    or host.endswith(".githubusercontent.com")
                )
            ):
                raise ValueError("native artifact signed storage redirect refused")
            connection.close()
            connection = http.client.HTTPSConnection(host, timeout=60)
            connection.request(
                "GET",
                parsed.path + ("?" + parsed.query if parsed.query else ""),
                headers={"User-Agent": "kv-release-v1"},
            )
            response = connection.getresponse()
        if response.status != 200:
            raise ValueError("native artifact download refused")
        digest, size = hashlib.sha256(), 0
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > max_bytes:
                raise ValueError("native artifact ZIP exceeds bound")
            digest.update(chunk)
            output.write(chunk)
        if "sha256:" + digest.hexdigest() != expected:
            raise ValueError("native artifact differs from authenticated GitHub ZIP digest")
    finally:
        connection.close()


def members(incoming, kind: str, arch: str):
    allowed = {
        f"{kind}-{arch}.tar",
        "advisories.json",
        "sbom.cdx.json",
        "job-outcomes.json",
        "native-layout.json",
        "source-receipt.json",
    }
    if kind == "backup":
        allowed.add("backup-import.json")
    entries = incoming.infolist()
    names = [item.filename for item in entries]
    if (
        not entries
        or len(names) != len(set(names))
        or not set(names).issubset(allowed)
        or not {
            f"{kind}-{arch}.tar",
            "advisories.json",
            "sbom.cdx.json",
            "job-outcomes.json",
            "native-layout.json",
            "source-receipt.json",
        }.issubset(names)
        or sum(item.file_size for item in entries) > MAX_TOTAL
    ):
        raise ValueError("native artifact exact file inventory differs")
    for item in entries:
        mode = item.external_attr >> 16
        bound = 32 * 1024**3 if item.filename.endswith(".tar") else 64 * release_trust.MAX_BYTES
        if (
            item.flag_bits & 1
            or item.is_dir()
            or item.file_size > bound
            or (stat.S_IFMT(mode) not in {0, stat.S_IFREG})
        ):
            raise ValueError("unsafe native ZIP entry")
    return entries


def extract(stream, output: Path, kind: str, arch: str):
    with zipfile.ZipFile(stream) as incoming:
        entries = members(incoming, kind, arch)
        output.mkdir(mode=0o700)
        for item in entries:
            with incoming.open(item) as source, (output / item.filename).open("xb") as destination:
                size = 0
                while chunk := source.read(1024 * 1024):
                    size += len(chunk)
                    if size > item.file_size:
                        raise ValueError("native ZIP expansion exceeds declared size")
                    destination.write(chunk)
                if size != item.file_size:
                    raise ValueError("truncated native ZIP entry")


def download(policy, api, output):
    entries = api.pages(
        "/actions/runs/" + policy["rehearsal"]["run_id"] + "/artifacts", "artifacts"
    )
    output.mkdir(mode=0o700)
    zips = output.parent / "native-zips"
    zips.mkdir(mode=0o700)
    receipts = []
    for kind in ("app", "backup"):
        for arch in ("amd64", "arm64"):
            name = f"native-{kind}-{arch}"
            matches = [item for item in entries if item.get("name") == name]
            if (
                len(matches) != 1
                or matches[0].get("expired") is not False
                or matches[0].get("workflow_run", {}).get("head_sha") != policy["source"]
            ):
                raise ValueError("native artifact run/source/expiry differs")
            with (zips / (name + ".zip")).open("xb+") as stream:
                archive(api, matches[0], stream)
                stream.seek(0)
                extract(stream, output / name, kind, arch)
            receipts.append(
                {
                    "artifact_id": matches[0]["id"],
                    "name": name,
                    "zip_digest": matches[0]["digest"],
                    "source": policy["source"],
                    "run_id": policy["rehearsal"]["run_id"],
                }
            )
    for engine in ("docker", "podman"):
        for arch in ("amd64", "arm64"):
            name = f"runtime-{engine}-{arch}"
            artifact = runtime_artifact(entries, name, policy["source"])
            size = artifact.get("size_in_bytes")
            if type(size) is not int or not 0 < size <= native_runtime_evidence.MAX_RECEIPT_BYTES:
                raise ValueError("native runtime ZIP exceeds bound")
            path = zips / (name + ".zip")
            with path.open("xb") as stream:
                archive(api, artifact, stream, max_bytes=native_runtime_evidence.MAX_RECEIPT_BYTES)
            native_runtime_evidence.verify_receipt(
                native_runtime_evidence.read_zip(path), policy, output, engine, arch
            )
            receipts.append(
                {
                    "artifact_id": artifact["id"],
                    "name": name,
                    "zip_digest": artifact["digest"],
                    "source": policy["source"],
                    "run_id": policy["rehearsal"]["run_id"],
                }
            )
    (output / "authenticated-inputs.json").write_bytes(
        release_manifest.canonical({"artifacts": receipts})
    )


def runtime_artifact(entries, name: str, source: str):
    matches = [item for item in entries if item.get("name") == name]
    if (
        len(matches) != 1
        or matches[0].get("expired") is not False
        or matches[0].get("workflow_run", {}).get("head_sha") != source
        or not release_trust.DIGEST.fullmatch(matches[0].get("digest", ""))
    ):
        raise ValueError("native runtime artifact run/source/expiry differs")
    return matches[0]


def verify_runtime_producer(policy, entries, native: Path) -> None:
    for engine in ("docker", "podman"):
        for arch in ("amd64", "arm64"):
            name = f"runtime-{engine}-{arch}"
            artifact = runtime_artifact(entries, name, policy["source"])
            path = native.parent / "native-zips" / (name + ".zip")
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size > native_runtime_evidence.MAX_RECEIPT_BYTES
                or "sha256:" + release_package.checksum(path) != artifact["digest"]
            ):
                raise ValueError("native runtime ZIP differs from authenticated GitHub digest")
            native_runtime_evidence.verify_receipt(
                native_runtime_evidence.read_zip(path), policy, native, engine, arch
            )


def verify_producer(policy, api, native: Path, app: Path, backup: Path, assets: Path):
    """Re-establish authenticated ZIP-to-candidate binding immediately before effects."""
    entries = api.pages(
        "/actions/runs/" + policy["rehearsal"]["run_id"] + "/artifacts", "artifacts"
    )
    for kind, layout in (("app", app), ("backup", backup)):
        descriptors = []
        for arch in ("amd64", "arm64"):
            name = f"native-{kind}-{arch}"
            matches = [item for item in entries if item.get("name") == name]
            if (
                len(matches) != 1
                or matches[0].get("expired") is not False
                or matches[0].get("workflow_run", {}).get("head_sha") != policy["source"]
            ):
                raise ValueError("native artifact producer source differs")
            path = native.parent / "native-zips" / (name + ".zip")
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ARCHIVE:
                raise ValueError("original authenticated ZIP is unavailable")
            if "sha256:" + release_package.checksum(path) != matches[0].get("digest"):
                raise ValueError("producer ZIP differs from authenticated GitHub digest")
            with zipfile.ZipFile(path) as incoming:
                zip_members = members(incoming, kind, arch)
                if {item.filename for item in zip_members} != {
                    item.name for item in (native / name).iterdir()
                }:
                    raise ValueError("native extracted file inventory differs from original ZIP")
                for item in zip_members:
                    if not release_package.ASSET.fullmatch(item.filename):
                        raise ValueError("producer ZIP member path is unsafe")
                    local = native / name / item.filename
                    if (
                        local.is_symlink()
                        or not local.is_file()
                        or local.stat().st_size != item.file_size
                    ):
                        raise ValueError(
                            "native extracted file inventory differs from original ZIP"
                        )
                    with incoming.open(item) as source:
                        original = hashlib.file_digest(source, "sha256").hexdigest()
                    if release_package.checksum(local) != original:
                        raise ValueError("native extracted bytes differ from authenticated ZIP")
                    copied = {
                        "advisories.json": f"{kind}-{arch}.advisories.json",
                        "sbom.cdx.json": f"{kind}-{arch}.sbom.cdx.json",
                    }.get(item.filename)
                    if copied and release_package.checksum(assets / copied) != original:
                        raise ValueError(
                            "candidate report differs from authenticated native report"
                        )
            # Original index descriptors bind every child and attestation to the final graph.
            with tarfile.open(native / name / f"{kind}-{arch}.tar", "r:") as incoming:

                def metadata(member_name):
                    member = incoming.getmember(member_name)
                    if not member.isfile() or member.size > release_trust.MAX_BYTES:
                        raise ValueError("unsafe native OCI metadata")
                    stream = incoming.extractfile(member)
                    if stream is None:
                        raise ValueError("native OCI metadata missing")
                    with stream:
                        return oci_index._parse_json(stream.read(release_trust.MAX_BYTES + 1))

                root = metadata("index.json")
                digest = oci_index._digest(root["manifests"][0]["digest"])
                index = metadata("blobs/sha256/" + digest[7:])
                descriptors.extend(index["manifests"])
        combined = json.dumps(
            {"schemaVersion": 2, "mediaType": oci_index.INDEX, "manifests": descriptors},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        root = oci_index._parse_json(release_trust.read(layout / "index.json"))
        if root["manifests"][0]["digest"] != release_trust.digest(combined):
            raise ValueError("combined candidate differs from authenticated native graph")
    verify_runtime_producer(policy, entries, native)


def verify_receipts(policy, root: Path, repository: Path):
    tree = (
        subprocess.check_output(  # noqa: S603 - fixed Git read of exact policy SHA
            [
                "/usr/bin/git",
                "--no-replace-objects",
                "-C",
                str(repository),
                "rev-parse",
                policy["source"] + "^{tree}",
            ],
            timeout=15,
        )
        .decode()
        .strip()
    )
    for kind in ("app", "backup"):
        for arch in ("amd64", "arm64"):
            receipt = release_trust.document(
                release_trust.read(root / f"native-{kind}-{arch}" / "source-receipt.json")
            )
            paths = [
                release_trust.REHEARSAL,
                ".dockerignore",
                "pyproject.toml",
                "uv.lock",
                "Dockerfile.backup" if kind == "backup" else "Dockerfile",
            ]
            hashes = {}
            for path in paths:
                raw = subprocess.check_output(  # noqa: S603 - fixed Git object reads
                    [
                        "/usr/bin/git",
                        "--no-replace-objects",
                        "-C",
                        str(repository),
                        "show",
                        policy["source"] + ":" + path,
                    ],
                    timeout=15,
                )
                hashes[path] = release_trust.digest(raw)
            if receipt != {
                "source": policy["source"],
                "tree": tree,
                "kind": kind,
                "arch": arch,
                "inputs": hashes,
            }:
                raise ValueError("native source/tree/workflow/build-input receipt differs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        policy = release_trust.policy_document(release_trust.read(args.policy))
        download(policy, release_context.GitHub(os.environ.get("GH_TOKEN", "")), args.output)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        zipfile.BadZipFile,
        http.client.HTTPException,
    ):
        parser.exit(1, "authenticated native artifact retrieval refused\n")


if __name__ == "__main__":
    main()
