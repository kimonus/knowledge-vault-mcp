"""Bind native runtime test results to exact original OCI child and config digests."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import xml.etree.ElementTree as ET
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
# Docker only: they derive images and rehearse the runbook's manual downgrade.
SCHEMA_TESTS = frozenset(
    {
        "test_rollback_across_a_compatible_migration_keeps_the_database",
        "test_documented_downgrade_returns_to_a_build_without_the_record",
    }
)
HISTORICAL = "test_exact_r2_loses_acknowledged_candidate_write_on_snapshot_recovery"
UPGRADE_TEST = "test_upgrade_recovery_preserves_candidate_writes_at_every_exposure_boundary"
SUITES = {
    "all": REQUIRED_TESTS | SCHEMA_TESTS,
    "upgrade": frozenset({UPGRADE_TEST}),
    "lifecycle": REQUIRED_TESTS - {UPGRADE_TEST},
}


def runtime_matrix():
    """Expected complete publisher receipt inventory, independent of job discovery."""
    for arch in ("amd64", "arm64"):
        yield "docker", arch, "all", f"runtime-docker-{arch}"
        for suite in ("lifecycle", "upgrade"):
            yield "podman", arch, suite, f"runtime-podman-{arch}-{suite}"


def verify_junit(path: Path, suite: str = "all") -> list[str]:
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
    required = SUITES[suite]
    if not required.issubset(passed) or len(passed) != len(set(passed)):
        raise ValueError("required native runtime tests missing or duplicated")
    if set(passed) - required - {HISTORICAL}:
        raise ValueError("unexpected native runtime tests in shard")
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
    root: Path,
    engine: str,
    arch: str,
    source: str,
    tree: str,
    junit: Path,
    env: dict,
    suite: str = "all",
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
        "suite": suite,
        "images": images,
        "tests": verify_junit(junit, suite),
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


def verify_receipt(
    value: dict, policy: dict, native: Path, engine: str, arch: str, suite: str = "all"
) -> None:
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
            "suite",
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
        or value.get("suite") != suite
        or value.get("images") != expected
        or not isinstance(tests, list)
        or not all(isinstance(name, str) for name in tests)
        or not SUITES[suite].issubset(tests)
        or bool(set(tests) - SUITES[suite] - {HISTORICAL})
        or len(tests) != len(set(tests))
        or value.get("backup_restore_retention") != "passed"
    ):
        raise ValueError("native runtime evidence differs from exact release candidate")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    junit = sub.add_parser("verify-junit")
    junit.add_argument("junit", type=Path)
    junit.add_argument("--suite", choices=sorted(SUITES), default="all")
    imported = sub.add_parser("verify-import")
    imported.add_argument("kind", choices=["app", "backup"])
    report = sub.add_parser("receipt")
    report.add_argument("engine", choices=["docker", "podman"])
    report.add_argument("junit", type=Path)
    report.add_argument("--suite", choices=sorted(SUITES), default="all")
    args = parser.parse_args()
    if args.command == "verify-junit":
        print("Native runtime tests passed:", ", ".join(verify_junit(args.junit, args.suite)))
        return
    root = Path(os.environ["RUNNER_TEMP"]) / "release-native"
    arch = os.environ["TARGET_ARCH"]
    if arch not in {"amd64", "arm64"}:
        raise ValueError("unknown runtime architecture")
    source = subprocess.check_output(["/usr/bin/git", "rev-parse", "HEAD"], text=True).strip()
    tree = subprocess.check_output(["/usr/bin/git", "rev-parse", "HEAD^{tree}"], text=True).strip()
    if any(re.fullmatch(r"[a-f0-9]{40}", value) is None for value in (source, tree)):
        raise ValueError("invalid native runtime source")
    if args.command == "verify-import":
        print(verify_import(root, args.kind, arch, source, tree)["config_digest"])
        return
    value = receipt(root, args.engine, arch, source, tree, args.junit, dict(os.environ), args.suite)
    with (root / "runtime.json").open("xb") as output:
        output.write(release_manifest.canonical(value))


if __name__ == "__main__":
    main()
