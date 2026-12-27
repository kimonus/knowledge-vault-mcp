"""Drift check scenarios, rendered from the real chart with synthetic configuration only."""

import copy
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]
CHART = ROOT / "charts" / "knowledge-vault"
SCRIPT = ROOT / "scripts" / "helm_upgrade_check.py"
HELM = shutil.which("helm")
SENTINEL = "synthetic-private-marker"

# CI must run these; a workstation without Helm may skip them.
pytestmark = pytest.mark.skipif(HELM is None and not os.environ.get("CI"), reason="needs helm")


def images(seed: str) -> dict[str, Any]:
    def pin(name: str) -> dict[str, str]:
        return {
            "repository": f"registry.invalid/{name}",
            "digest": f"sha256:{seed * 64}",
            "tag": "",
        }

    return {
        "image": pin("app"),
        "backupImage": pin("backup"),
        "dashboard": {"image": pin("dashboard")},
    }


def operator_values() -> dict[str, Any]:
    return {
        "auth": {"existingSecret": f"{SENTINEL}-auth"},
        "database": {"existingSecret": f"{SENTINEL}-database"},
        "internalPostgresql": {
            "enabled": True,
            "existingSecret": f"{SENTINEL}-postgres",
            "storage": "20Gi",
        },
        "backup": {"enabled": True, "existingSecret": f"{SENTINEL}-backup", "keepDaily": 14},
        "cloudflareAccess": {
            "enabled": True,
            "existingSecret": f"{SENTINEL}-access",
            "publicHosts": [f"{SENTINEL}.public.invalid"],
            "privateHosts": [f"{SENTINEL}.private.invalid"],
        },
        "ingress": {
            "enabled": True,
            "host": f"{SENTINEL}.private.invalid",
            "tlsSecret": f"{SENTINEL}-tls",
            "className": "synthetic",
            "annotations": {f"{SENTINEL}.invalid/key": "one"},
        },
        "resources": {"api": {"limits": {"memory": "2Gi"}}},
        "config": {
            "publicBaseUrl": f"https://{SENTINEL}.public.invalid",
            "authIssuerUrl": f"https://{SENTINEL}.issuer.invalid",
            "ingestionPolicy": f"{SENTINEL} guidance",
        },
        "extraObjects": [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": f"{SENTINEL}-extra"},
                "data": {f"{SENTINEL}-key": "one"},
            }
        ],
    }


def write(path: Path, content: Any) -> Path:
    path.write_text(content if isinstance(content, str) else yaml.safe_dump(content))
    return path


def template(tmp_path: Path, values: dict[str, Any], pinned: dict[str, Any]) -> str:
    assert HELM
    command = [HELM, "template", "knowledge-vault", str(CHART), "-n", "kv", "--is-upgrade"]
    command += ["-f", str(write(tmp_path / "base-values.yaml", values))]
    command += ["-f", str(write(tmp_path / "base-images.yaml", pinned))]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603


class Upgrade:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.values = operator_values()
        self.baseline = write(
            tmp_path / "baseline.yaml", template(tmp_path, self.values, images("a"))
        )

    def check(
        self,
        values: Any = None,
        *extra: str,
        pinned: Any = None,
        chart: Path = CHART,
        baseline: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        target = self.tmp_path / "values.yaml"
        target.unlink(missing_ok=True)
        if values != "missing":
            write(target, self.values if values is None else values)
        command = [sys.executable, str(SCRIPT), "--release", "knowledge-vault"]
        command += ["--namespace", "kv"]
        command += ["--chart", str(chart), "-f", str(target)]
        command += ["--images", str(write(self.tmp_path / "images.yaml", pinned or images("b")))]
        if baseline:
            command += ["--baseline", str(self.baseline)]
        result = subprocess.run([*command, *extra], capture_output=True, text=True, check=False)  # noqa: S603
        assert SENTINEL not in result.stdout + result.stderr
        return result


@pytest.fixture
def upgrade(tmp_path: Path) -> Upgrade:
    return Upgrade(tmp_path)


def changed(values: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    result = copy.deepcopy(values)
    *parents, last = path.split(".")
    node = result
    for key in parents:
        node = node.setdefault(key, {})
    if value is None:
        del node[last]
    else:
        node[last] = value
    return result


def test_new_digests_change_nothing_else(upgrade: Upgrade) -> None:
    result = upgrade.check()
    assert result.returncode == 0, result.stderr
    assert "no other differences" in result.stdout
    assert "expected image updates: 0" not in result.stdout


@pytest.mark.parametrize(
    ("path", "value"),
    [
        # runtime
        ("resources.api.limits.memory", "1Gi"),
        ("config.embeddingsEnabled", False),
        ("config.ingestionPolicy", None),
        ("backup.keepDaily", None),
        ("service.port", 9000),
        ("internalPostgresql.image.digest", "sha256:" + "d" * 64),
        # security boundaries
        ("cloudflareAccess.enabled", False),
        ("networkPolicy.enabled", False),
        ("auth.existingSecret", "other-secret"),
        ("extraObjects", None),
        # storage
        ("internalPostgresql.storage", "10Gi"),
        ("internalPostgresql.enabled", None),
        ("internalPostgresql.storageClass", "other-class"),
        ("internalPostgresql.existingClaim", "other-claim"),
    ],
)
def test_other_changes_are_refused(upgrade: Upgrade, path: str, value: Any) -> None:
    result = upgrade.check(changed(upgrade.values, path, value))
    assert result.returncode == 1, result.stderr
    assert "REFUSED" in result.stderr


@pytest.mark.parametrize("path", ["cloudflareAccess.privateHosts", "ingress.tlsSecret"])
def test_removing_a_required_boundary_stops_the_render(upgrade: Upgrade, path: str) -> None:
    result = upgrade.check(changed(upgrade.values, path, None))
    assert result.returncode == 2
    assert "helm template failed" in result.stderr


@pytest.mark.parametrize("values", ["missing", "", "{}", "- a list", "a: [unclosed"])
def test_unusable_values_file_is_not_replaced_by_defaults(upgrade: Upgrade, values: str) -> None:
    result = upgrade.check(values)
    assert result.returncode == 2
    assert "values file" in result.stderr


def test_incomplete_values_fail_to_render(upgrade: Upgrade) -> None:
    assert upgrade.check({"replicaCount": 1}).returncode == 2


@pytest.mark.parametrize(
    "path", ["obsoleteSetting", "auth.tokenPeperKey", "database.urlkey", "config.removedSetting"]
)
def test_unknown_settings_are_not_masked(upgrade: Upgrade, path: str) -> None:
    result = upgrade.check(changed(upgrade.values, path, SENTINEL))
    assert result.returncode == 2
    assert "helm template failed" in result.stderr


def test_changed_chart_default_is_reported(upgrade: Upgrade, tmp_path: Path) -> None:
    chart = shutil.copytree(CHART, tmp_path / "chart")
    defaults = yaml.safe_load((chart / "values.yaml").read_text())
    defaults["backup"]["schedule"] = "1 2 * * *"
    write(chart / "values.yaml", defaults)
    result = upgrade.check(chart=chart)
    assert result.returncode == 1
    assert "spec.schedule" in result.stdout


def test_differences_in_hooks_are_reported(upgrade: Upgrade) -> None:
    result = upgrade.check(changed(upgrade.values, "resources.migration.limits.memory", "3Gi"))
    assert result.returncode == 1
    assert "CHANGED Job " in result.stdout


def test_private_names_and_map_keys_are_redacted(upgrade: Upgrade) -> None:
    values = changed(upgrade.values, "ingress.annotations", {f"{SENTINEL}.invalid/key": "two"})
    values["extraObjects"][0]["data"] = {f"{SENTINEL}-key": "two"}
    result = upgrade.check(values)
    assert result.returncode == 1
    assert "metadata.annotations.*" in result.stdout
    assert "data.*" in result.stdout


def test_accepting_covers_only_the_reviewed_difference(upgrade: Upgrade) -> None:
    reviewed = changed(upgrade.values, "resources.api.limits.memory", "3Gi")
    fingerprint = upgrade.check(reviewed).stderr.split("fingerprint ")[1].strip()
    assert upgrade.check(reviewed, "--accept", fingerprint).returncode == 0
    other = changed(upgrade.values, "resources.api.limits.memory", "4Gi")
    assert upgrade.check(other, "--accept", fingerprint).returncode == 1


def test_images_file_cannot_carry_settings(upgrade: Upgrade) -> None:
    result = upgrade.check(pinned={**images("b"), "service": {"port": 9000}})
    assert result.returncode == 2
    assert "other than the three images" in result.stderr
    unpinned = images("b")
    unpinned["backupImage"]["digest"] = ""
    assert upgrade.check(pinned=unpinned).returncode == 2


def test_backup_image_comes_from_the_bundle(upgrade: Upgrade) -> None:
    """An upgrade moves the backup CronJob to the new image, the only change to it."""
    assert upgrade.check().returncode == 0
    old = yaml.safe_load_all(upgrade.baseline.read_text())
    cron = next(
        o for o in old if o and o["kind"] == "CronJob" and "backup" in o["metadata"]["name"]
    )
    assert "registry.invalid/backup@sha256:" + "a" * 64 in yaml.safe_dump(cron)
    stale = images("b")
    stale["backupImage"]["repository"] = "registry.invalid/other"
    assert upgrade.check(pinned=stale).returncode == 1


def fake_helm(tmp_path: Path, status: str) -> str:
    """Stand in for the release commands; rendering goes to the real Helm."""
    script = tmp_path / "helm"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, pathlib, sys\n"
        f"here = pathlib.Path({str(tmp_path)!r})\n"
        "if sys.argv[1] == 'template':\n"
        f"    os.execv({HELM!r}, [{HELM!r}, *sys.argv[1:]])\n"
        "if sys.argv[1] == 'status':\n"
        f'    print(\'{{"info": {{"status": "{status}"}}}}\')\n'
        "else:\n"
        "    print((here / f'{sys.argv[2]}.yaml').read_text())\n"
    )
    documents = (tmp_path / "baseline.yaml").read_text().split("\n---\n")
    hooks = [d for d in documents if "helm.sh/hook" in d]
    assert hooks
    write(tmp_path / "hooks.yaml", "\n---\n".join(hooks))
    write(tmp_path / "manifest.yaml", "\n---\n".join(d for d in documents if d not in hooks))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


@pytest.mark.parametrize(("status", "expected"), [("deployed", 0), ("failed", 2)])
def test_live_release_must_be_deployed(upgrade: Upgrade, status: str, expected: int) -> None:
    result = upgrade.check(None, "--helm", fake_helm(upgrade.tmp_path, status), baseline=False)
    assert result.returncode == expected, result.stderr


def test_image_outside_the_bundle_is_refused(upgrade: Upgrade) -> None:
    upgrade.baseline.write_text(
        upgrade.baseline.read_text().replace(
            "registry.invalid/app@sha256:" + "a" * 64, "registry.invalid/app@sha256:" + "c" * 64
        )
    )
    assert upgrade.check().returncode == 0
    stale = upgrade.baseline.read_text().replace("pgvector/pgvector", "registry.invalid/database")
    upgrade.baseline.write_text(stale)
    result = upgrade.check()
    assert result.returncode == 1
    assert "containers.0.image" in result.stdout


def test_helm_errors_are_quoted_only_on_request(upgrade: Upgrade) -> None:
    values = changed(upgrade.values, "extraEnv", {SENTINEL: "value"})
    assert upgrade.check(values).returncode == 2
    command = [sys.executable, str(SCRIPT), "--release", "r", "--namespace", "kv"]
    command += ["--chart", str(CHART), "-f", str(upgrade.tmp_path / "values.yaml")]
    command += ["--images", str(upgrade.tmp_path / "images.yaml")]
    command += ["--baseline", str(upgrade.baseline), "--show-helm-errors"]
    shown = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    assert SENTINEL in shown.stderr
