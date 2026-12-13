"""Bind native runtime test results to exact original OCI child and config digests."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import xml.etree.ElementTree as ET  # noqa: S405 - bounded local JUnit output
import zipfile
from pathlib import Path

from scripts.ci import release_manifest, release_trust

MAX_RECEIPT_BYTES = 1024 * 1024
REQUIRED_TESTS = frozenset(
    {
        "test_local_docker_lifecycle_and_fresh_target_recovery",
        "test_full_offline_profile_concurrent_first_use_and_network_isolation",
        "test_upgrade_recovery_preserves_candidate_writes_at_every_exposure_boundary",
    }
)
HISTORICAL = "test_exact_r2_loses_acknowledged_candidate_write_on_snapshot_recovery"


def verify_junit(path: Path) -> list[str]:
    if not path.is_file() or path.stat().st_size > MAX_RECEIPT_BYTES:
        raise ValueError("native runtime test report missing or oversized")
    root = ET.fromstring(path.read_bytes())  # noqa: S314 - local bounded pytest report
    passed = []
    for case in root.iter("testcase"):
        name = case.attrib.get("name")
        if name == HISTORICAL and case.find("skipped") is not None:
            continue
        if any(case.find(tag) is not None for tag in ("failure", "error", "skipped")):
            raise ValueError("native runtime test did not pass")
        if not isinstance(name, str):
            raise ValueError("missing native runtime test name")
        passed.append(name)
    if not REQUIRED_TESTS.issubset(passed) or len(passed) != len(set(passed)):
        raise ValueError("required native runtime tests missing or duplicated")
    return sorted(passed)


def _read(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECEIPT_BYTES:
        raise ValueError("native runtime metadata unavailable")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("native runtime metadata must be an object")
    return value


def image_identity(layout: dict, arch: str) -> dict[str, str]:
    identity = {key: layout.get(key) for key in ("child_digest", "config_digest")}
    if layout.get("architecture") != "linux/" + arch or not all(
        isinstance(value, str) and release_trust.DIGEST.fullmatch(value)
        for value in identity.values()
    ):
        raise ValueError("native runtime image identity differs")
    return identity


def verify_import(root: Path, kind: str, arch: str, source: str, tree: str) -> dict[str, str]:
    source_receipt = _read(root / kind / "source-receipt.json")
    if any(
        source_receipt.get(key) != value
        for key, value in {"source": source, "tree": tree, "kind": kind, "arch": arch}.items()
    ):
        raise ValueError("native runtime source receipt differs")
    expected = image_identity(_read(root / kind / "native-layout.json"), arch)
    imported = _read(root / f"{kind}-import.json")
    if (
        imported.get("oci_child_digest") != expected["child_digest"]
        or imported.get("config_digest") != expected["config_digest"]
        or imported.get("expected_docker_image_id") != expected["config_digest"]
        or imported.get("architecture") != "linux/" + arch
    ):
        raise ValueError("native runtime imported bytes differ from producer")
    return expected


def receipt(
    root: Path, engine: str, arch: str, source: str, tree: str, junit: Path, env: dict
) -> dict:
    images = {kind: verify_import(root, kind, arch, source, tree) for kind in ("app", "backup")}
    for kind, identity in images.items():
        if env.get(f"KV_DOCKER_TEST_{kind.upper()}_IMAGE") != identity["config_digest"]:
            raise ValueError("runtime test image differs from imported candidate")
    return {
        "schema_version": 1,
        "source": source,
        "run_id": env["GITHUB_RUN_ID"],
        "run_attempt": int(env["GITHUB_RUN_ATTEMPT"]),
        "engine": engine,
        "architecture": arch,
        "images": images,
        "tests": verify_junit(junit),
        "backup_restore_retention": "passed",
    }


def read_zip(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECEIPT_BYTES:
        raise ValueError("authenticated runtime ZIP unavailable")
    with zipfile.ZipFile(path) as incoming:
        entries = incoming.infolist()
        if len(entries) != 1:
            raise ValueError("native runtime ZIP inventory differs")
        item = entries[0]
        if (
            item.filename != "runtime.json"
            or item.file_size > MAX_RECEIPT_BYTES
            or item.flag_bits & 1
            or stat.S_IFMT(item.external_attr >> 16) not in {0, stat.S_IFREG}
        ):
            raise ValueError("unsafe runtime ZIP entry")
        return release_trust.document(incoming.read(item))


def verify_receipt(value: dict, policy: dict, native: Path, engine: str, arch: str) -> None:
    expected = {
        kind: image_identity(_read(native / f"native-{kind}-{arch}" / "native-layout.json"), arch)
        for kind in ("app", "backup")
    }
    tests = value.get("tests")
    attempt = value.get("run_attempt")
    if (
        set(value)
        != {
            "schema_version",
            "source",
            "run_id",
            "run_attempt",
            "engine",
            "architecture",
            "images",
            "tests",
            "backup_restore_retention",
        }
        or type(value.get("schema_version")) is not int
        or value.get("schema_version") != 1
        or value.get("source") != policy["source"]
        or value.get("run_id") != policy["rehearsal"]["run_id"]
        or type(attempt) is not int
        or not 1 <= attempt <= policy["rehearsal"]["attempt"]
        or value.get("engine") != engine
        or value.get("architecture") != arch
        or value.get("images") != expected
        or not isinstance(tests, list)
        or not all(isinstance(name, str) for name in tests)
        or not REQUIRED_TESTS.issubset(tests)
        or len(tests) != len(set(tests))
        or value.get("backup_restore_retention") != "passed"
    ):
        raise ValueError("native runtime evidence differs from exact release candidate")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    junit = sub.add_parser("verify-junit")
    junit.add_argument("junit", type=Path)
    imported = sub.add_parser("verify-import")
    imported.add_argument("kind", choices=["app", "backup"])
    report = sub.add_parser("receipt")
    report.add_argument("engine", choices=["docker", "podman"])
    report.add_argument("junit", type=Path)
    args = parser.parse_args()
    if args.command == "verify-junit":
        print("Native runtime tests passed:", ", ".join(verify_junit(args.junit)))
        return
    root = Path(os.environ["RUNNER_TEMP"]) / "release-native"
    arch = os.environ["TARGET_ARCH"]
    if arch not in {"amd64", "arm64"}:
        raise ValueError("unknown runtime architecture")
    source = subprocess.check_output(  # noqa: S603, S607 - fixed local Git object
        ["git", "rev-parse", "HEAD"], text=True
    ).strip()
    tree = subprocess.check_output(  # noqa: S603, S607 - fixed local Git object
        ["git", "rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    if any(re.fullmatch(r"[a-f0-9]{40}", value) is None for value in (source, tree)):
        raise ValueError("invalid native runtime source")
    if args.command == "verify-import":
        print(verify_import(root, args.kind, arch, source, tree)["config_digest"])
        return
    value = receipt(root, args.engine, arch, source, tree, args.junit, dict(os.environ))
    with (root / "runtime.json").open("xb") as output:
        output.write(release_manifest.canonical(value))


if __name__ == "__main__":
    main()
