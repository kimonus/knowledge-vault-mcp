"""Retain and recover original release bytes within the same authenticated workflow run.

No registry or release mutation occurs here. Recovery ZIPs are hash-checked against
authenticated GitHub metadata before bounded extraction. Expired/missing originals
never justify rebuilding or overwriting an already published immutable asset set.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from scripts.ci import (
    release_context,
    release_manifest,
    release_package,
    release_promotion,
    release_trust,
)

MAX_BYTES = 512 * 1024**2
MAX_FILES = 128


def identity(directory: Path, environment: dict) -> dict:
    policy_raw = release_trust.read(directory / "policy.json")
    grant = release_trust.document(release_trust.read(directory / "authorization.json"))
    policy = release_trust.document(policy_raw)
    source, run = environment.get("GITHUB_SHA", ""), environment.get("GITHUB_RUN_ID", "")
    if (
        not re.fullmatch(r"[0-9a-f]{40}", source)
        or not re.fullmatch(r"[1-9][0-9]{0,19}", run)
        or policy["source"] != source
        or environment.get("GITHUB_REF") != "refs/tags/" + policy["tag"]
    ):
        raise ValueError("exact workflow source/run required for recovery")
    # A renewed, independently authenticated grant may extend dates for the same
    # scope; it must never change subjects, assessment, policy or destinations.
    scope = {k: v for k, v in grant.items() if k not in {"reviewed_on", "expires_on"}}
    return {
        "schema_version": 1,
        "source": source,
        "run_id": run,
        "policy_digest": "sha256:" + hashlib.sha256(policy_raw).hexdigest(),
        "grant_scope_digest": "sha256:"
        + hashlib.sha256(release_manifest.canonical(scope)).hexdigest(),
    }


def file_inventory(directory: Path) -> dict:
    result, total = {}, 0
    if directory.resolve() != directory.absolute() or not directory.is_dir():
        raise ValueError("release assets must be a real directory")
    for path in sorted(directory.iterdir()):
        info = path.lstat()
        if (
            not release_package.ASSET.fullmatch(path.name)
            or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > MAX_BYTES
            or len(result) >= MAX_FILES
        ):
            raise ValueError("unsafe release recovery file")
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        after = path.lstat()
        if any(
            getattr(info, field) != getattr(after, field)
            for field in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
        ):
            raise ValueError("release recovery file changed during inventory")
        total += info.st_size
        if total > MAX_BYTES:
            raise ValueError("release recovery bytes exceed bound")
        result[path.name] = {"sha256": digest, "size": info.st_size}
    if not result:
        raise ValueError("release recovery asset inventory is empty")
    return result


def read_record(path: Path) -> dict:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024**2:
        raise ValueError("unsafe recovery record")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("invalid recovery record")
    return value


def check(root: Path, expected: dict) -> dict:
    release_promotion.private_directory(root)
    record = read_record(root / "recovery.json")
    if record.get("identity") != expected or set(record) != {
        "identity",
        "dashboard_digest",
        "dashboard_archive",
        "assets",
    }:
        raise ValueError("release recovery source, scope or workflow differs")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", record["dashboard_digest"]):
        raise ValueError("release recovery dashboard identity missing")
    if record["assets"] is not None and file_inventory(root / "release") != record["assets"]:
        raise ValueError("original sealed release bytes changed")
    if (root / "sealed").exists():
        sealed = check(root / "sealed", expected)
        if sealed["dashboard_digest"] != record["dashboard_digest"] or sealed["assets"] is None:
            raise ValueError("sealed release disagrees with recovery dashboard")
        return sealed
    archive_record = record["dashboard_archive"]
    if archive_record is not None:
        archive = root / "dashboard.oci.tar"
        if (record["assets"] is None or archive.exists()) and file_inventory_item(
            archive
        ) != archive_record:
            raise ValueError("original prepared Dashboard archive changed")
    return record


def file_inventory_item(path: Path) -> dict:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
        raise ValueError("unsafe prepared Dashboard archive")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    after = path.lstat()
    if any(
        getattr(info, field) != getattr(after, field)
        for field in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    ):
        raise ValueError("prepared Dashboard archive changed during inventory")
    return {"sha256": digest, "size": info.st_size}


def capture(root: Path, expected: dict, dashboard: str, archive: Path | None = None) -> dict:
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", dashboard):
        raise ValueError("exact dashboard digest required")
    root.mkdir(mode=0o700, exist_ok=True)
    release_promotion.private_directory(root)
    path = root / "recovery.json"
    if path.exists():
        record = check(root, expected)
        if record["dashboard_digest"] != dashboard:
            raise ValueError("immutable dashboard recovery conflict")
    else:
        record = {
            "identity": expected,
            "dashboard_digest": dashboard,
            "dashboard_archive": None,
            "assets": None,
        }
        release_promotion.atomic_json(path, record)
    if archive is not None:
        original = file_inventory_item(archive)
        if record["dashboard_archive"] not in (None, original):
            raise ValueError("prepared Dashboard archive conflicts with original")
        destination = root / "dashboard.oci.tar"
        if destination.exists():
            if file_inventory_item(destination) != original:
                raise ValueError("prepared Dashboard archive destination conflicts")
        else:
            os.rename(archive, destination)
            fd = os.open(destination, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            release_promotion.sync_directory(root)
        record["dashboard_archive"] = original
        release_promotion.atomic_json(path, record, replace=True)
    return record


def seal(root: Path, expected: dict, assets: Path) -> dict:
    record = check(root, expected)
    if record["assets"] is not None:
        return record
    inventory = file_inventory(assets)
    for path in assets.iterdir():
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    # One directory rename commits the original bytes AND their inventory. A kill
    # before it leaves only uncommitted staging, never a partially sealed asset set.
    staging = root / (".sealing-" + uuid.uuid4().hex)
    staging.mkdir(mode=0o700)
    os.rename(assets, staging / "release")
    release_promotion.sync_directory(staging / "release")
    record["assets"] = inventory
    release_promotion.atomic_json(staging / "recovery.json", record)
    release_promotion.sync_directory(staging)
    os.rename(staging, root / "sealed")
    release_promotion.sync_directory(root)
    return record


def extract(archive: Path, expected_digest: str, destination: Path) -> None:
    with archive.open("rb") as stream:
        if "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() != expected_digest:
            raise ValueError("authenticated recovery ZIP digest differs")
    destination.mkdir(mode=0o700)
    seen, total = set(), 0
    with zipfile.ZipFile(archive) as source:
        if len(source.infolist()) > MAX_FILES + 3:
            raise ValueError("recovery ZIP has too many members")
        for member in source.infolist():
            name, path = member.filename, PurePosixPath(member.filename)
            if member.is_dir() and name in {"sealed/", "sealed/release/"}:
                continue
            if (
                str(path) != name
                or path.is_absolute()
                or ".." in path.parts
                or name in seen
                or stat.S_IFMT(member.external_attr >> 16) not in {0, stat.S_IFREG}
                or not (
                    name in {"recovery.json", "sealed/recovery.json", "dashboard.oci.tar"}
                    or (
                        len(path.parts) == 3
                        and path.parts[:2] == ("sealed", "release")
                        and release_package.ASSET.fullmatch(path.parts[2])
                    )
                )
                or member.file_size > MAX_BYTES
            ):
                raise ValueError("unsafe recovery ZIP member")
            seen.add(name)
            total += member.file_size
            if total > MAX_BYTES:
                raise ValueError("recovery ZIP expansion exceeds bound")
            target = destination / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with source.open(member) as incoming, target.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                count = 0
                while chunk := incoming.read(1024 * 1024):
                    count += len(chunk)
                    if count > member.file_size:
                        raise ValueError("recovery ZIP member exceeds declared size")
                    output.write(chunk)
                if count != member.file_size:
                    raise ValueError("truncated recovery ZIP member")
                output.flush()
                os.fsync(output.fileno())


def existing_release(environment: dict, tag: str) -> dict | None:
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("exact recovery release tag required")
    connection = http.client.HTTPSConnection("api.github.com", timeout=30)
    try:
        connection.request(
            "GET",
            "/repos/kimonus/knowledge-vault-mcp/releases/tags/" + tag,
            headers={
                "Authorization": "Bearer " + environment.get("GH_TOKEN", ""),
                "User-Agent": "kv-release-v1",
                "Accept": "application/vnd.github+json",
            },
        )
        response = connection.getresponse()
        if response.status == 404:
            return None
        raw = response.read(1024**2 + 1)
        if response.status != 200 or len(raw) > 1024**2:
            raise ValueError("existing release recovery state unavailable")
        record = release_trust.document(release_manifest.canonical(json.loads(raw)))
        if record.get("tag_name") != tag or not isinstance(record.get("assets"), list):
            raise ValueError("existing release recovery state differs")
        return record
    finally:
        connection.close()


def restore(directory: Path, environment: dict, *, api=None) -> dict | None:
    expected = identity(directory, environment)
    attempt = int(environment.get("GITHUB_RUN_ATTEMPT", "0"))
    if attempt < 1:
        raise ValueError("workflow attempt required")
    if attempt == 1:
        return None
    api = api or release_context.GitHub(environment.get("GH_TOKEN", ""))
    run = api.get("/actions/runs/" + expected["run_id"])
    if (
        run.get("head_sha") != expected["source"]
        or run.get("event") != "push"
        or run.get("path") != ".github/workflows/release.yml"
        or run.get("repository", {}).get("full_name") != "kimonus/knowledge-vault-mcp"
    ):
        raise ValueError("authenticated recovery workflow differs")
    artifacts = api.pages("/actions/runs/" + expected["run_id"] + "/artifacts", "artifacts")
    choices, sealed_seen = [], False
    for artifact in artifacts:
        match = re.fullmatch(
            "native-release-recovery-" + expected["run_id"] + r"-([1-9][0-9]*)-(dashboard|sealed)",
            artifact.get("name", ""),
        )
        if match and int(match[1]) < attempt:
            sealed_seen = sealed_seen or match[2] == "sealed"
            if artifact.get("expired") is False:
                choices.append((match[2] == "sealed", int(match[1]), artifact))
    if not any(choice[0] for choice in choices):
        tag = release_trust.document(release_trust.read(directory / "policy.json"))["tag"]
        published = existing_release(environment, tag)
        if sealed_seen or (
            published is not None and (published["assets"] or published.get("draft") is not True)
        ):
            raise ValueError(
                "original sealed assets unavailable; rebuilding a published release refused"
            )
    if not choices:
        return None
    artifact = max(choices, key=lambda row: row[:2])[2]
    if (
        type(artifact.get("id")) is not int
        or not 0 < artifact.get("size_in_bytes", 0) <= MAX_BYTES
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact.get("digest", ""))
    ):
        raise ValueError("authenticated recovery artifact metadata missing")
    with tempfile.TemporaryDirectory(prefix="kv-release-recovery-") as temporary:
        archive = Path(temporary) / "original.zip"
        with archive.open("xb") as stream:
            subprocess.run(  # noqa: S603 - fixed CLI/resource; native limit bounds binary output
                [
                    "/usr/bin/prlimit",
                    f"--fsize={MAX_BYTES}:{MAX_BYTES}",
                    "--",
                    "/usr/bin/gh",
                    "api",
                    "--method",
                    "GET",
                    f"/repos/kimonus/knowledge-vault-mcp/actions/artifacts/{artifact['id']}/zip",
                ],
                stdout=stream,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=180,
                env={
                    "PATH": "/usr/bin:/bin",
                    "GH_TOKEN": environment.get("GH_TOKEN", ""),
                    "GH_HOST": "github.com",
                    "GH_PROMPT_DISABLED": "1",
                    "LC_ALL": "C",
                    "GH_CONFIG_DIR": str(Path(temporary) / "gh-config"),
                },
            )
        staging = directory / "recovery-restored"
        extract(archive, artifact["digest"], staging)
        record = check(staging, expected)
        if record["assets"] is None and record["dashboard_archive"] is None:
            raise ValueError("original prepared Dashboard graph unavailable")
        destination = directory / "recovery"
        if destination.exists():
            raise ValueError("recovery destination already exists")
        os.rename(staging, destination)
        release_promotion.sync_directory(directory)
        return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("restore", "capture", "seal", "check"))
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--dashboard-digest")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    try:
        expected = identity(args.directory, dict(os.environ))
        root = args.directory / "recovery"
        if args.command == "restore":
            record = restore(args.directory, dict(os.environ))
        elif args.command == "capture":
            record = capture(root, expected, args.dashboard_digest, args.archive)
        elif args.command == "seal":
            record = seal(root, expected, args.assets)
        else:
            record = check(root, expected)
        result = {
            "dashboard_recovered": record is not None,
            "assets_recovered": record is not None and record["assets"] is not None,
            "dashboard_digest": record["dashboard_digest"] if record else "",
        }
        if os.environ.get("GITHUB_OUTPUT"):
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
                for key, value in result.items():
                    output.write(
                        key
                        + "="
                        + (str(value).lower() if isinstance(value, bool) else value)
                        + "\n"
                    )
        print(json.dumps(result, sort_keys=True))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ):
        parser.exit(1, "exact release recovery refused; preserve original artifacts\n")


if __name__ == "__main__":
    main()
