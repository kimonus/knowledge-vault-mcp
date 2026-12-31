"""Conservative CI routing and a fail-closed required gate (no third-party dependencies)."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

FLAGS = frozenset({"app", "backup", "dashboard", "platform", "apple", "release"})
FULL = FLAGS - {"release"}
ROUTINE = FULL - {"apple"}
PLATFORM_JOBS = frozenset(
    {
        "platform-app-recovery",
        "platform-backup",
        "platform-compose",
        "platform-docker",
        "platform-network",
        "platform-offline",
        "platform-podman",
        "platform-restore",
        "platform-secrets",
    }
)
ALWAYS_JOBS = frozenset({"supply-static", "dashboard", "dashboard-web"})
# These application-only leaves still run quality, Inspector, an app-image scan and full
# verification of the exact main revision before delivery. No broad src/ or tests/ exclusion.
APP_ONLY = frozenset(
    {
        "src/knowledge_vault/ingestion_policy.py",
        "src/knowledge_vault/services/analytics.py",
        "src/knowledge_vault/services/conflicts.py",
        "src/knowledge_vault/services/ingestion.py",
        "src/knowledge_vault/services/search.py",
        "tests/unit/test_analytics_unit.py",
        "tests/unit/test_client_metadata_contract.py",
        "tests/unit/test_ingestion_policy.py",
    }
)
REHEARSAL_FILES = frozenset(
    {
        ".github/workflows/ci.yml",
        "Dockerfile",
        "deploy/kubernetes/schema-downgrade-job.yaml",
        "scripts/ci/test_schema_rollback.py",
        "src/knowledge_vault/schema_command.py",
        "tests/fixtures/schema_images.json",
        "tests/integration/test_schema_compatibility_images.py",
    }
)
BACKUP_ONLY = frozenset({"scripts/backup.sh", "scripts/ci/test_backup_restore.sh"})
APPLE_ONLY = frozenset(
    {
        "deploy/standalone/Dockerfile.apple-handoff",
        "deploy/standalone/Dockerfile.apple-handoff.dockerignore",
        "deploy/standalone/apple-handoff.py",
        "scripts/ci/apple_helper_native.py",
    }
)


def release_sensitive(path: str) -> bool:
    return path in {
        "Dockerfile",
        "Dockerfile.backup",
        ".dockerignore",
        "scripts/ci/rehearse_asset_signing.sh",
        "scripts/ci/load_native_runtime_images.sh",
        "scripts/ci/install_security_tools.sh",
        ".github/workflows/standalone-docker.yml",
        ".github/workflows/standalone-podman.yml",
    } or path.startswith(
        (
            ".github/workflows/release",
            "scripts/ci/release_",
            "scripts/ci/native_",
            "scripts/ci/oci_",
            "tests/unit/test_release_",
            "tests/unit/test_native_",
            "tests/unit/test_oci_",
        )
    )


def classify(paths: Iterable[str]) -> frozenset[str]:
    """Union the affected checks; unknown or empty diffs request the full plan."""
    selected: set[str] = set()
    changed = False
    for path in paths:
        changed = True
        if release_sensitive(path):
            selected.update(FLAGS)
            continue
        if path == "CHANGELOG.md" or (path.startswith("docs/") and path.endswith(".md")):
            continue
        if path in APP_ONLY:
            selected.add("app")
        elif path in BACKUP_ONLY:
            selected.add("backup")
        elif path in APPLE_ONLY:
            selected.add("apple")
        elif path.startswith(("dashboard/", "web/")):
            selected.add("dashboard")
        else:
            # API, auth, schema, charts, base images, locks, CI and unclassified paths fail closed.
            selected.update(FULL)
    return frozenset(selected) if changed else FLAGS


def plan(event: str, event_path: Path) -> frozenset[str]:
    if event != "pull_request":
        # Routine main delivery always runs every runtime platform gate. Weekly/manual full
        # validation also covers the separately distributed Apple helper.
        return ROUTINE if event == "push" else FULL
    try:
        paths = changed_paths(event_path)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return FLAGS
    return classify(paths)


def changed_paths(event_path: Path) -> list[str]:
    """List the paths the tested merge candidate changes against its base; raise if unknown."""
    payload = json.loads(event_path.read_text())
    base = payload["pull_request"]["base"]["sha"]
    if not isinstance(base, str) or re.fullmatch(r"[a-f0-9]{40}", base) is None:
        raise ValueError("unknown pull request base")
    # The PR checkout is the tested merge candidate, not an unmerged head-only snapshot.
    subprocess.run(  # noqa: S603 - fixed git command, validated SHA
        ["/usr/bin/git", "merge-base", "--is-ancestor", base, "HEAD"], check=True
    )
    result = subprocess.run(  # noqa: S603 - fixed git command, validated SHA
        ["/usr/bin/git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"],
        check=True,
        capture_output=True,
    )
    return [path for path in result.stdout.decode("utf-8").split("\0") if path]


def needs_rollback_rehearsal(event: str, event_path: Path) -> bool:
    """Rehearse on every non-PR run, and on PRs that touch what a rollback depends on."""
    if event != "pull_request":
        return True
    try:
        paths = changed_paths(event_path)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return True
    return not paths or any(
        path in REHEARSAL_FILES or path.startswith(("charts/", "migrations/")) for path in paths
    )


def gate(needs: dict, public: bool) -> None:
    """Require every child, with an explicit, exact expected result for each."""
    expected = (
        ALWAYS_JOBS
        | PLATFORM_JOBS
        | {
            "ci-plan",
            "ci-fixture-images",
            "supply-core",
            "supply-backup",
            "platform-apple",
            "platform-release",
        }
    )
    if set(needs) != expected or needs["ci-plan"]["result"] != "success":
        raise ValueError("missing, unexpected or failed CI planner/child")
    outputs = needs["ci-plan"]["outputs"]
    if set(outputs) != FLAGS or any(value not in {"true", "false"} for value in outputs.values()):
        raise ValueError("invalid or incomplete CI plan")
    enabled = {flag for flag, value in outputs.items() if value == "true"}
    required = set(ALWAYS_JOBS) | {"ci-plan"}
    if enabled & {"app", "dashboard"}:
        required.add("supply-core")
    if "backup" in enabled:
        required.add("supply-backup")
    if "platform" in enabled:
        required.add("ci-fixture-images")
        required.update(PLATFORM_JOBS)
        if not public:
            required.remove("platform-podman")
    if "apple" in enabled and public:
        required.add("platform-apple")
    if "release" in enabled and public:
        # The rehearsal executes the same native lifecycle tests against original OCI children.
        required.difference_update({"platform-docker", "platform-podman"})
        required.add("platform-release")
    for name in sorted(expected):
        wanted = "success" if name in required else "skipped"
        actual = needs[name]["result"]
        if actual != wanted:
            raise ValueError(f"{name}: expected {wanted}, got {actual}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "gate", "rehearsal"])
    args = parser.parse_args()
    if args.command == "plan":
        flags = plan(os.environ["GITHUB_EVENT_NAME"], Path(os.environ["GITHUB_EVENT_PATH"]))
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            for flag in sorted(FLAGS):
                output.write(f"{flag}={str(flag in flags).lower()}\n")
        print("CI plan:", ", ".join(sorted(flags)) or "static and core quality only")
    elif args.command == "rehearsal":
        needed = needs_rollback_rehearsal(
            os.environ["GITHUB_EVENT_NAME"], Path(os.environ["GITHUB_EVENT_PATH"])
        )
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            output.write(f"rehearse={str(needed).lower()}\n")
        print("Rollback rehearsal:", "required" if needed else "not affected")
    else:
        visibility = os.environ["PUBLIC_REPOSITORY"]
        if visibility not in {"true", "false"}:
            raise ValueError("unknown repository visibility")
        gate(json.loads(os.environ["NEEDS_JSON"]), visibility == "true")
        print("All planned checks passed; all other children explicitly skipped.")


if __name__ == "__main__":
    main()
