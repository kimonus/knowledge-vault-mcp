"""Produce release statements only after authenticated exact-source GitHub validation.

This module reads GitHub; it never creates tags, releases, or registry objects. The
caller signs the returned canonical statements under the tag workflow identity.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
from pathlib import Path

from scripts.ci import native_runtime_evidence, oci_index, release_manifest, release_trust


class ContextError(ValueError):
    """An authenticated release prerequisite was refused."""


class GitHub:
    """Fixed-origin, bounded authenticated API, with redirects and ambient proxies disabled."""

    def __init__(self, token: str):
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise ContextError("GitHub credential unavailable")
        self.token = token

    def get(self, suffix: str) -> dict:
        value = self._get(suffix)
        if not isinstance(value, dict):
            raise ContextError("GitHub object required")
        return value

    def _get(self, suffix: str) -> dict | list:
        if not suffix.startswith("/") or ".." in suffix or "#" in suffix:
            raise ContextError("invalid GitHub resource")
        connection = http.client.HTTPSConnection("api.github.com", timeout=30)
        try:
            connection.request(
                "GET",
                "/repos/" + release_trust.REPOSITORY + suffix,
                headers={
                    "Authorization": "Bearer " + self.token,
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "kv-release-v1",
                },
            )
            response = connection.getresponse()
            raw = response.read(4 * release_trust.MAX_BYTES + 1)
            if response.status != 200 or len(raw) > 4 * release_trust.MAX_BYTES:
                raise ContextError("authenticated GitHub API refused or exceeded bound")
            value = oci_index._parse_json(raw)
            if not isinstance(value, (dict, list)):
                raise ContextError("GitHub JSON container required")
            return value
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise ContextError("authenticated GitHub evidence unavailable") from exc
        finally:
            connection.close()

    def branch_rules(self) -> list:
        result = []
        for page in range(1, 21):
            entries = self._get(f"/rules/branches/main?per_page=100&page={page}")
            if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
                raise ContextError("GitHub branch rules missing")
            result.extend(entries)
            if len(entries) < 100:
                return result
        raise ContextError("GitHub pagination exceeds bound")

    def pages(self, suffix: str, field: str) -> list:
        result = []
        for page in range(1, 21):
            separator = "&" if "?" in suffix else "?"
            value = self.get(f"{suffix}{separator}per_page=100&page={page}")
            entries = value.get(field)
            if not isinstance(entries, list):
                raise ContextError("GitHub paginated evidence missing")
            result.extend(entries)
            if len(entries) < 100:
                return result
        raise ContextError("GitHub pagination exceeds bound")


def produce(policy: dict, api: GitHub, environment: dict) -> tuple[dict, dict]:
    """Validate API facts; no caller-supplied success flags can replace these calls."""
    expected_environment = {
        "GITHUB_REPOSITORY": release_trust.REPOSITORY,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/tags/" + policy["tag"],
        "GITHUB_SHA": policy["source"],
        "GITHUB_WORKFLOW_REF": f"{release_trust.REPOSITORY}/{release_trust.WORKFLOW}@refs/tags/"
        + policy["tag"],
    }
    if any(environment.get(key) != value for key, value in expected_environment.items()):
        raise ContextError("only exact tag publisher context accepted")
    branch = api.get("/branches/main")
    if (
        branch.get("protected") is not True
        or branch.get("commit", {}).get("sha") != policy["source"]
    ):
        raise ContextError("protected main is not the exact release source")
    # The branch summary is readable by the workflow's built-in token. It exposes
    # enforcement and required checks, but not the administrative strict setting.
    # Exact-source checks below independently require successful checks on the
    # current main commit, so publication never relies on stale PR checks.
    protection = branch.get("protection", {})
    required = protection.get("required_status_checks", {})
    contexts = required.get("contexts", [])
    checks = required.get("checks", [])
    names = set(contexts) | {item.get("context") for item in checks if isinstance(item, dict)}
    if protection.get("enabled") is False:
        # This endpoint returns only active rules applicable to main, not evaluate-mode rules.
        # Require a strict rule with every required context bound to GitHub Actions.
        checks = []
        for rule in api.branch_rules():
            if rule.get("type") != "required_status_checks":
                continue
            parameters = rule.get("parameters", {})
            if parameters.get("strict_required_status_checks_policy") is not True:
                continue
            entries = parameters.get("required_status_checks", [])
            if not isinstance(entries, list):
                raise ContextError("invalid required status checks rule")
            candidate = [
                {"context": item.get("context"), "app_id": item.get("integration_id")}
                for item in entries
                if isinstance(item, dict)
            ]
            if set(release_trust.CHECKS).issubset(
                {item["context"] for item in candidate if item["app_id"] == 15368}
            ) and all(
                item["app_id"] == 15368
                for item in candidate
                if item["context"] in release_trust.CHECKS
            ):
                checks = candidate
                break
        if not checks:
            raise ContextError("main rules lack strict GitHub Actions required checks")
    elif (
        not set(release_trust.CHECKS).issubset(names)
        or protection.get("enabled") is not True
        or required.get("enforcement_level") != "everyone"
    ):
        raise ContextError("main protection is missing enforced required checks")
    tag = api.get("/git/ref/tags/" + policy["tag"])
    if tag.get("object") != {
        "sha": policy["tag_object"],
        "type": "tag",
        "url": f"https://api.github.com/repos/{release_trust.REPOSITORY}/git/tags/{policy['tag_object']}",
    }:
        raise ContextError("annotated release tag object differs")
    annotated = api.get("/git/tags/" + policy["tag_object"])
    if (
        annotated.get("tag") != policy["tag"]
        or annotated.get("object", {}).get("type") != "commit"
        or annotated.get("object", {}).get("sha") != policy["source"]
        or annotated.get("verification", {}).get("verified") is not True
    ):
        raise ContextError("release tag signature or source refused")
    runs = api.pages("/commits/" + policy["source"] + "/check-runs?filter=latest", "check_runs")
    for name in release_trust.CHECKS:
        matches = [run for run in runs if run.get("name") == name]
        protected_apps = {
            item.get("app_id")
            for item in checks
            if isinstance(item, dict)
            and item.get("context") == name
            and item.get("app_id") not in {None, -1}
        }
        if (
            len(matches) != 1
            or matches[0].get("head_sha") != policy["source"]
            or matches[0].get("status") != "completed"
            or matches[0].get("conclusion") != "success"
            or matches[0].get("app", {}).get("slug") != "github-actions"
            or (protected_apps and matches[0].get("app", {}).get("id") not in protected_apps)
        ):
            raise ContextError("exact-source required check refused")
    run = api.get("/actions/runs/" + policy["rehearsal"]["run_id"])
    expected = {
        "head_sha": policy["source"],
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        "event": policy["rehearsal"]["event"],
        "run_attempt": policy["rehearsal"]["attempt"],
        "path": release_trust.REHEARSAL,
    }
    if any(run.get(key) != value for key, value in expected.items()):
        raise ContextError("exact successful main rehearsal refused")
    if run.get("repository", {}).get("full_name") != release_trust.REPOSITORY:
        raise ContextError("rehearsal repository differs")
    jobs = api.pages(
        f"/actions/runs/{policy['rehearsal']['run_id']}/attempts/"
        f"{policy['rehearsal']['attempt']}/jobs",
        "jobs",
    )
    gates = [job for job in jobs if job.get("name") == "native-runtime-gate"]
    if len(gates) != 1 or any(
        gates[0].get(key) != value
        for key, value in {
            "head_sha": policy["source"],
            "run_attempt": policy["rehearsal"]["attempt"],
            "status": "completed",
            "conclusion": "success",
        }.items()
    ):
        raise ContextError("exact native runtime gate unavailable")
    artifacts = api.pages(
        "/actions/runs/" + policy["rehearsal"]["run_id"] + "/artifacts", "artifacts"
    )
    names = [f"native-{kind}-{arch}" for kind in ("app", "backup") for arch in ("amd64", "arm64")]
    names.extend(name for _, _, _, name in native_runtime_evidence.runtime_matrix())
    for name in names:
        matches = [item for item in artifacts if item.get("name") == name]
        if (
            len(matches) != 1
            or matches[0].get("expired") is not False
            or matches[0].get("workflow_run", {}).get("head_sha") != policy["source"]
            or not release_trust.DIGEST.fullmatch(matches[0].get("digest", ""))
        ):
            raise ContextError("exact-source native producer artifact unavailable")
    # Repeat main after all remote checks to detect advancement during validation.
    if api.get("/branches/main").get("commit", {}).get("sha") != policy["source"]:
        raise ContextError("main advanced while validating release context")
    return release_trust.statements(
        policy, release_trust.digest(release_manifest.canonical(policy))
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        policy = release_trust.policy_document(release_trust.read(args.policy))
        if not re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", "")):
            raise ContextError("publisher run identity missing")
        release, context = produce(policy, GitHub(os.environ.get("GH_TOKEN", "")), dict(os.environ))
        args.output.mkdir(mode=0o700)
        for name, value in (("release", release), ("context", context)):
            (args.output / (name + ".json")).write_bytes(release_manifest.canonical(value))
        print(json.dumps({"context_produced": True, "publication_authorized": False}))
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(1, "authenticated release context refused\n")


if __name__ == "__main__":
    main()
