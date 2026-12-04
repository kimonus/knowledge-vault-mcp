"""Package tracked standalone sources reproducibly; verify exact asset bytes offline.

Checksums establish byte integrity, never publisher identity. A signed release manifest and
trusted image signatures are still necessary before installing a future published package.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}\Z")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z")
PACKAGE_PATHS = (
    "deploy/standalone",
    "scripts/ci",
    "src/knowledge_vault/embeddings/manifest.py",
    "docs/runbooks/docker-standalone.md",
    "docs/runbooks/podman-linux-standalone.md",
    "docs/runbooks/standalone-secret-files.md",
    "docs/runbooks/embeddings.md",
    "docs/runbooks/backup-restore.md",
    "docs/runbooks/migrations.md",
    "docs/runbooks/release-candidate.md",
    "docs/runbooks/offline-release-manifest.md",
    "docs/runbooks/offline-release-promotion.md",
    "docs/runbooks/release-assessments.md",
    "docs/runbooks/native-release-publisher.md",
    "docs/reviews/task-0018-release-trust-policy.md",
    "RELEASING.md",
    "SECURITY.md",
    "LICENSE",
)
APPLE_GUIDES = (
    "docs/runbooks/apple-orchestration.md",
    "docs/runbooks/apple-silicon-acceptance.md",
    "docs/runbooks/apple-physical-acceptance.md",
    "docs/runbooks/apple-machine-data.md",
    "docs/runbooks/podman-macos-image-test.md",
    "docs/runbooks/podman-macos-standalone-preflight.md",
)


def checksum(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def package(root: Path, source: str, output: Path) -> None:
    if not SHA.fullmatch(source):
        raise ValueError("exact source SHA required")
    # Historical Linux-only commits lack Apple guides. Include guides available in this
    # exact immutable commit, never working files from another stacked candidate.
    available = (
        subprocess.run(  # noqa: S603 - fixed read-only command and SHA
            [
                "/usr/bin/git",
                "--no-replace-objects",
                "-C",
                str(root),
                "ls-tree",
                "-r",
                "--name-only",
                source,
                "--",
                *APPLE_GUIDES,
            ],
            capture_output=True,
            check=True,
            timeout=30,
        )
        .stdout.decode()
        .splitlines()
    )
    # git archive reads the immutable commit, never untracked state, operator files or secrets.
    archive = subprocess.run(  # noqa: S603 - exact SHA and fixed path allowlist, no shell
        [
            "/usr/bin/git",
            "--no-replace-objects",
            "-C",
            str(root),
            "archive",
            "--format=tar",
            source,
            *PACKAGE_PATHS,
            *available,
        ],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    output.mkdir(mode=0o700)
    destination = output / "knowledge-vault-standalone.tar.gz"
    manifest = {"source": source, "kind": "standalone-source", "signed_release": False, "files": {}}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as incoming:  # noqa: SIM117
        with (
            destination.open("xb") as raw,
            gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as compressed,
        ):
            with tarfile.open(fileobj=compressed, mode="w|") as outgoing:
                for member in sorted(incoming.getmembers(), key=lambda item: item.name):
                    if member.isdir():
                        continue
                    if not member.isfile():
                        raise ValueError("package source must contain only regular files")
                    stream = incoming.extractfile(member)
                    assert stream is not None
                    with stream:
                        content = stream.read()
                    manifest["files"][member.name] = hashlib.sha256(content).hexdigest()
                    info = tarfile.TarInfo("knowledge-vault-standalone/" + member.name)
                    info.size, info.mode = len(content), member.mode & 0o777
                    outgoing.addfile(info, io.BytesIO(content))
                content = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
                info = tarfile.TarInfo("knowledge-vault-standalone/SOURCE.json")
                info.size, info.mode = len(content), 0o644
                outgoing.addfile(info, io.BytesIO(content))
    (output / "SOURCE.json").write_bytes(content)
    (output / "SHA256SUMS").write_text(
        "".join(
            f"{checksum(path)}  {path.name}\n"
            for path in sorted(output.iterdir())
            if path.is_file()
        )
    )


def verify(directory: Path) -> None:
    manifest = directory / "SHA256SUMS"
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 20000:
        raise ValueError("unsafe checksum manifest")
    lines = manifest.read_text().splitlines()
    if not lines or len(lines) > 64:
        raise ValueError("empty or oversized checksum manifest")
    seen = set()
    for line in lines:
        if len(line) > 270 or "  " not in line:
            raise ValueError("invalid checksum line")
        digest, name = line.split("  ", 1)
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not ASSET.fullmatch(name) or name in seen:
            raise ValueError("invalid or duplicate asset")
        seen.add(name)
        path = directory / name
        if path.is_symlink() or not path.is_file() or checksum(path) != digest:
            raise ValueError("release asset integrity mismatch")
    actual = {p.name for p in directory.iterdir()}
    if actual != seen | {"SHA256SUMS"}:
        raise ValueError("release asset inventory mismatch")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("root", type=Path)
    build.add_argument("source")
    build.add_argument("output", type=Path)
    check = sub.add_parser("verify")
    check.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "build":
            package(args.root, args.source, args.output)
        else:
            verify(args.directory)
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
        parser.exit(1, f"release package refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
