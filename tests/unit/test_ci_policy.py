"""Change routing and fail-closed gate regressions."""

from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from scripts.ci.ci_policy import (
    ALWAYS_JOBS,
    FLAGS,
    FULL,
    PLATFORM_JOBS,
    ROUTINE,
    classify,
    gate,
    needs_rollback_rehearsal,
    plan,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["docs/runbooks/monitoring.md", "CHANGELOG.md"], set()),
        (["src/knowledge_vault/services/ingestion.py"], {"app"}),
        (["scripts/backup.sh"], {"backup"}),
        (["web/src/App.tsx", "dashboard/Dockerfile"], {"dashboard"}),
        (["deploy/standalone/apple-handoff.py"], {"apple"}),
        (["scripts/backup.sh", "web/src/App.tsx"], {"backup", "dashboard"}),
        (["src/knowledge_vault/auth/tokens.py"], FULL),
        (["src/knowledge_vault/domain/models.py"], FULL),
        (["src/knowledge_vault/api/app.py"], FULL),
        (["charts/knowledge-vault/values.yaml"], FULL),
        (["uv.lock"], FULL),
        (["Dockerfile.backup"], FLAGS),
        (["unknown.txt", "scripts/ci/release_context.py"], FLAGS),
        (["scripts/ci/native_runtime_evidence.py"], FLAGS),
        (["scripts/ci/load_native_runtime_images.sh"], FLAGS),
        ([".github/workflows/ci.yml"], FULL),
        (["deploy/standalone/docker.py"], FULL),
        (["unknown.txt"], FULL),
        ([], FLAGS),
    ],
)
def test_routing(paths, expected):
    assert classify(paths) == expected


def fixture(enabled, public=True):
    names = (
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
    needs = {name: {"result": "skipped", "outputs": {}} for name in names}
    required = set(ALWAYS_JOBS) | {"ci-plan"}
    if {"app", "dashboard"} & enabled:
        required.add("supply-core")
    if "backup" in enabled:
        required.add("supply-backup")
    if "platform" in enabled:
        required.add("ci-fixture-images")
        required.update(PLATFORM_JOBS - (set() if public else {"platform-podman"}))
    if "apple" in enabled and public:
        required.add("platform-apple")
    if "release" in enabled and public:
        required.difference_update({"platform-docker", "platform-podman"})
        required.add("platform-release")
    for name in required:
        needs[name]["result"] = "success"
    needs["ci-plan"]["outputs"] = {flag: str(flag in enabled).lower() for flag in FLAGS}
    return needs


@pytest.mark.parametrize("enabled", [set(), {"app"}, {"backup"}, {"dashboard"}, FLAGS, ROUTINE])
@pytest.mark.parametrize("public", [True, False])
def test_gate_accepts_exact_plans(enabled, public):
    gate(fixture(enabled, public), public)


@pytest.mark.parametrize("result", ["skipped", "cancelled", "failure", "pending"])
def test_required_failure_never_passes(result):
    needs = fixture(FULL)
    needs["platform-podman"]["result"] = result
    with pytest.raises(ValueError, match="platform-podman"):
        gate(needs, True)


def test_missing_plan_and_unexpected_skip_fail_closed():
    original = fixture({"backup"})
    for name in ("supply-static", "ci-plan", "platform-docker", "ci-fixture-images"):
        needs = deepcopy(original)
        del needs[name]
        with pytest.raises(ValueError):
            gate(needs, True)
    needs = deepcopy(original)
    del needs["ci-plan"]["outputs"]["platform"]
    with pytest.raises(ValueError):
        gate(needs, True)
    original["supply-core"]["result"] = "failure"
    with pytest.raises(ValueError, match="supply-core"):
        gate(original, True)


def test_non_pr_is_full_and_bad_pr_metadata_fails_closed(tmp_path):
    missing = tmp_path / "missing.json"
    assert plan("push", missing) == ROUTINE
    assert plan("schedule", missing) == FULL
    assert plan("workflow_dispatch", missing) == FULL
    assert plan("pull_request", missing) == FLAGS
    missing.write_text('{"pull_request":{"base":{"sha":"bad"}}}')
    assert plan("pull_request", missing) == FLAGS
    missing.write_text('{"pull_request":{"base":{"sha":"' + "a" * 40 + '"}}}')
    with patch("scripts.ci.ci_policy.subprocess.run", side_effect=OSError):
        assert plan("pull_request", missing) == FLAGS


def test_workflow_gate_covers_every_child_and_delivery():
    workflow = yaml.load(
        (ROOT / ".github/workflows/ci.yml").read_text(),
        Loader=yaml.BaseLoader,  # noqa: S506 - BaseLoader creates only scalars
    )
    jobs = workflow["jobs"]
    gate_job = jobs["supply-chain"]
    assert gate_job["if"].startswith("always() &&")
    assert set(gate_job["needs"]) == set(fixture(FLAGS))
    assert "supply-chain" in jobs["delivery"]["needs"]
    assert all("continue-on-error" not in jobs[name] for name in gate_job["needs"])
    assert "paths" not in (workflow["on"]["pull_request"] or {})
    assert "platform-release" in gate_job["needs"]
    expensive = PLATFORM_JOBS | {
        "platform-apple",
        "platform-release",
        "supply-core",
        "supply-backup",
    }
    shared = (PLATFORM_JOBS - {"platform-docker", "platform-podman"}) | {
        "supply-core",
        "supply-backup",
    }
    for name in expensive:
        expected = {"ci-plan", "supply-static"}
        if name in shared:
            expected.add("ci-fixture-images")
        assert set(jobs[name]["needs"]) == expected
    assert set(jobs["ci-fixture-images"]["needs"]) == {"ci-plan", "supply-static"}
    for name in PLATFORM_JOBS:
        called = ROOT / jobs[name]["uses"].removeprefix("./")
        reusable = yaml.load(called.read_text(), Loader=yaml.BaseLoader)  # noqa: S506
        assert "workflow_call" in reusable["on"]
        assert "pull_request" not in reusable["on"] and "push" not in reusable["on"]
        if name in shared:
            assert jobs[name]["with"]["shared_images"] == "true"
            assert reusable["on"]["workflow_call"]["inputs"]["shared_images"]["default"] == "false"


def test_shared_candidate_gate_never_accepts_missing_or_failed_build():
    for result in ("skipped", "failure", "cancelled"):
        needs = fixture(FULL)
        needs["ci-fixture-images"]["result"] = result
        with pytest.raises(ValueError, match="ci-fixture-images"):
            gate(needs, True)


def test_main_delivery_explicitly_checks_direct_dependencies_and_completion():
    workflow = yaml.load(
        (ROOT / ".github/workflows/ci.yml").read_text(),
        Loader=yaml.BaseLoader,  # noqa: S506 - BaseLoader creates only scalars
    )
    jobs = workflow["jobs"]
    delivery = jobs["delivery"]
    main = "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    expected = ["quality", "dashboard", "dashboard-web", "supply-chain", "kubernetes", "inspector"]
    assert delivery["needs"] == expected
    assert delivery["if"] == " && ".join(
        ["!cancelled()", main, *(f"needs.{name}.result == 'success'" for name in expected)]
    )
    assert jobs["delivery-bundle"]["if"] == (
        "!cancelled() && " + main + " && needs.delivery.result == 'success'"
    )
    completion = jobs["delivery-verified"]
    assert completion["if"] == "always() && " + main
    assert completion["needs"] == ["delivery", "delivery-bundle"]
    step = completion["steps"][0]
    assert step["env"] == {
        "DELIVERY": "${{ needs.delivery.result }}",
        "BUNDLE": "${{ needs.delivery-bundle.result }}",
    }
    assert step["run"].splitlines() == ['test "$DELIVERY" = success', 'test "$BUNDLE" = success']


@pytest.mark.parametrize(
    ("paths", "needed"),
    [
        (["charts/knowledge-vault/values.yaml"], True),
        (["migrations/versions/0010_synthetic.py"], True),
        (["Dockerfile"], True),
        (["src/knowledge_vault/schema_command.py"], True),
        (["docs/runbooks/migrations.md", "src/knowledge_vault/services/search.py"], False),
        ([], True),
    ],
)
def test_rollback_rehearsal_follows_what_a_rollback_depends_on(paths, needed) -> None:
    with patch("scripts.ci.ci_policy.changed_paths", return_value=paths):
        assert needs_rollback_rehearsal("pull_request", Path("unused")) is needed


def test_rollback_rehearsal_always_runs_outside_pull_requests_and_when_in_doubt() -> None:
    assert needs_rollback_rehearsal("push", Path("unused"))
    with patch("scripts.ci.ci_policy.changed_paths", side_effect=OSError):
        assert needs_rollback_rehearsal("pull_request", Path("unused"))
