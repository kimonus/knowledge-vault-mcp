"""Create or resume an immutable exact-byte GitHub release; never clobber assets.

Used only after the tag publisher has authenticated its explicit operator grant. Existing
assets are read back before missing uploads; name/content conflicts are permanent refusals.
An interrupted draft remains a draft until every expected asset has been read back.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from scripts.ci import oci_index, release_package, release_publish, release_trust


def command(arguments, *, output=False):
    result = subprocess.run(  # noqa: S603 - fixed CLI, bounded arguments, no shell
        ["/usr/bin/gh", *arguments],
        stdout=subprocess.PIPE if output else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=300,
        env={
            "PATH": "/usr/bin:/bin",
            "GH_TOKEN": os.environ.get("GH_TOKEN", ""),
            "GH_HOST": "github.com",
            "GH_PROMPT_DISABLED": "1",
            "LC_ALL": "C",
        },
    )
    if result.returncode or (output and len(result.stdout) > release_trust.MAX_BYTES):
        raise ValueError("GitHub release operation refused")
    return result.stdout if output else None


def existing(tag):
    connection = http.client.HTTPSConnection("api.github.com", timeout=30)
    try:
        connection.request(
            "GET",
            f"/repos/{release_trust.REPOSITORY}/releases/tags/{tag}",
            headers={
                "Authorization": "Bearer " + os.environ.get("GH_TOKEN", ""),
                "User-Agent": "kv-release-v1",
                "Accept": "application/vnd.github+json",
            },
        )
        response = connection.getresponse()
        if response.status == 404:
            return None
        raw = response.read(release_trust.MAX_BYTES + 1)
        if response.status != 200 or len(raw) > release_trust.MAX_BYTES:
            raise ValueError("GitHub release inventory unavailable")
        value = oci_index._parse_json(raw)
        if (
            not isinstance(value, dict)
            or value.get("tag_name") != tag
            or not isinstance(value.get("assets"), list)
            or len(value["assets"]) > 64
        ):
            raise ValueError("GitHub release inventory differs")
        return value
    finally:
        connection.close()


def inventory(directory: Path) -> dict:
    result = {}
    for path in directory.iterdir():
        if (
            not release_package.ASSET.fullmatch(path.name)
            or path.is_symlink()
            or not path.is_file()
        ):
            raise ValueError("unsafe release asset")
        if path.stat().st_size > 512 * release_trust.MAX_BYTES:
            raise ValueError("release asset exceeds bound")
        result[path.name] = {"size": path.stat().st_size, "digest": release_package.checksum(path)}
    if not 1 <= len(result) <= 64:
        raise ValueError("bounded nonempty release asset inventory required")
    return result


def verify_authorized_assets(directory: Path, policy: dict, authority):
    """Authenticate the actual final directory, not a different native asset directory."""
    actual = inventory(directory)
    version = policy["tag"][1:]
    supplemental = {
        "release-candidate.manifest.json",
        "release.json",
        "context.json",
        "release.sigstore.json",
        "context.sigstore.json",
        "RELEASE.SHA256SUMS",
        "RELEASE.SHA256SUMS.sigstore.json",
        f"knowledge-vault-{version}.tgz",
        f"knowledge-vault-{version}.sbom.cdx.json",
        f"knowledge-vault-backup-{version}.sbom.cdx.json",
        f"knowledge-vault-dashboard-{version}.sbom.cdx.json",
        f"knowledge-vault-dashboard-frontend-{version}.sbom.cdx.json",
    }
    if set(actual) != set(policy["subjects"]["assets"]) | supplemental:
        raise ValueError("final release assets differ from exact authorized inventory")
    for name, digest in policy["subjects"]["assets"].items():
        if "sha256:" + actual[name]["digest"] != digest:
            raise ValueError("final release substituted an approved native candidate asset")
    if (
        "sha256:" + actual["release-candidate.manifest.json"]["digest"]
        != policy["candidate_manifest"]
    ):
        raise ValueError("final release candidate manifest differs")
    for name in ("release.json", "context.json", "release.sigstore.json", "context.sigstore.json"):
        if release_trust.read(directory / name, 4 * release_trust.MAX_BYTES) != release_trust.read(
            authority.statements / name, 4 * release_trust.MAX_BYTES
        ):
            raise ValueError("final release statement or signature differs from verified authority")
    checksums = release_trust.read(directory / "RELEASE.SHA256SUMS", 20000).decode("ascii")
    names = set()
    for line in checksums.splitlines():
        if "  " not in line:
            raise ValueError("invalid outer checksum line")
        digest, name = line.split("  ", 1)
        if name in names or name not in actual or digest != actual[name]["digest"]:
            raise ValueError("outer release checksum differs")
        names.add(name)
    if names != set(actual) - {"RELEASE.SHA256SUMS", "RELEASE.SHA256SUMS.sigstore.json"}:
        raise ValueError("outer release checksum inventory differs")
    with tempfile.TemporaryDirectory(prefix="kv-release-asset-trust-") as temporary:
        release_trust.OfflineVerifier().cosign(
            policy,
            directory / "RELEASE.SHA256SUMS",
            directory / "RELEASE.SHA256SUMS.sigstore.json",
            authority.trusted_root,
            Path(temporary),
        )


def publish(tag: str, directory: Path) -> dict:
    if not re.fullmatch(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", tag):
        raise ValueError("exact release version required")
    expected = inventory(directory)
    remote = existing(tag)
    repo = ["--repo", release_trust.REPOSITORY]
    if remote is None:
        # A conflicting concurrent create fails. Authentication/network errors never mean 404.
        command(
            [
                "release",
                "create",
                tag,
                *repo,
                "--verify-tag",
                "--draft",
                "--generate-notes",
                "--title",
                "Knowledge Vault " + tag,
            ]
        )
        remote = existing(tag)
        if remote is None:
            raise ValueError("created release is unavailable")
    names = [item.get("name") for item in remote["assets"]]
    if len(set(names)) != len(names) or not set(names).issubset(expected):
        raise ValueError("immutable release contains duplicate or unexpected assets")
    if not remote.get("draft") and set(names) != set(expected):
        raise ValueError("published release cannot be expanded during recovery")

    # Read back actual bytes; metadata's caller-supplied filename or digest alone is insufficient.
    def readback(name):
        with tempfile.TemporaryDirectory(prefix="kv-release-readback-") as temporary:
            command(["release", "download", tag, *repo, "--pattern", name, "--dir", temporary])
            paths = list(Path(temporary).iterdir())
            if (
                len(paths) != 1
                or paths[0].name != name
                or inventory(Path(temporary))[name] != expected[name]
            ):
                raise ValueError("immutable release asset readback differs")

    for name in sorted(names):
        readback(name)
    for name in sorted(set(expected) - set(names)):
        if inventory(directory) != expected:
            raise ValueError("local release assets changed during publication")
        command(["release", "upload", tag, *repo, str(directory / name)])
        readback(name)
    final = existing(tag)
    if final is None or {item["name"] for item in final["assets"]} != set(expected):
        raise ValueError("release completion inventory differs")
    if remote.get("draft"):
        command(["release", "edit", tag, *repo, "--draft=false"])
    return {"release": tag, "assets": len(expected), "exact_asset_readback_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--authority", required=True, type=Path)
    parser.add_argument("--allowed-signers-digest", required=True)
    args = parser.parse_args()
    try:
        authority = release_publish.configured(args.authority, args.allowed_signers_digest)
        policy, _ = release_publish.verify_authority(authority)
        if args.tag != policy["tag"]:
            raise ValueError("asset release tag differs from exact authorized source")
        verify_authorized_assets(args.directory, policy, authority)
        print(json.dumps(publish(args.tag, args.directory), sort_keys=True))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ):
        parser.exit(
            1, "immutable release asset publication refused; preserve draft and exact inputs\n"
        )


if __name__ == "__main__":
    main()
