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
from scripts import helm_upgrade_check as check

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


def fake_helm(tmp_path: Path, status: str, revisions: tuple[int, int] = (7, 7)) -> str:
    """Stand in for the release commands; rendering goes to the real Helm."""
    script = tmp_path / "helm"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        f"here = pathlib.Path({str(tmp_path)!r})\n"
        "if sys.argv[1] == 'template':\n"
        f"    os.execv({HELM!r}, [{HELM!r}, *sys.argv[1:]])\n"
        "if sys.argv[1] == 'status':\n"
        "    seen = here / 'status-calls'\n"
        "    calls = int(seen.read_text()) if seen.exists() else 0\n"
        "    seen.write_text(str(calls + 1))\n"
        f"    revision = {revisions!r}[min(calls, 1)]\n"
        f'    info = {{"status": "{status}"}}\n'
        "    print(json.dumps({'info': info, 'version': revision}))\n"
        "elif sys.argv[-2:] != ['--revision', '7']:\n"
        "    sys.exit(1)\n"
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
    if not expected:
        assert "compared with revision 7" in result.stdout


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


def test_revision_changing_underneath_is_refused(upgrade: Upgrade) -> None:
    stub = fake_helm(upgrade.tmp_path, "deployed", (7, 8))
    result = upgrade.check(None, "--helm", stub, baseline=False)
    assert result.returncode == 2
    assert "changed during the comparison" in result.stderr


def config_map(data: str) -> str:
    return f"apiVersion: v1\nkind: ConfigMap\nmetadata: {{name: x}}\ndata: {data}\n"


def compared(old: str, new: str) -> Any:
    return check.compare(
        check.objects(old, "n"), check.objects(new, "n"), {}, "knowledge-vault", "n"
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("2026-12-28T10:00:00+01:00", "2026-12-28T09:00:00Z"),
        ("1:20", "80"),
        ("0x10", "16"),
        ("1", "1.0"),
        ("1", "'1'"),
        ("yes", "true"),
        ("y", "'y'"),
        ("!!timestamp 2026-12-28T10:00:00+01:00", "!!timestamp 2026-12-28T09:00:00Z"),
        ("~", "'~'"),
    ],
)
def test_different_spellings_are_never_equal(old: str, new: str) -> None:
    assert compared(config_map(f"{{a: {old}}}"), config_map(f"{{a: {new}}}")).lines


def test_quoting_of_unambiguous_text_is_not_a_difference() -> None:
    assert not compared(config_map("{a: text}"), config_map('{a: "text"}')).lines


def test_date_difference_in_a_saved_baseline_is_refused(upgrade: Upgrade) -> None:
    def extra(value: str) -> str:
        return (
            f"---\napiVersion: v1\nkind: ConfigMap\nmetadata: {{name: t}}\ndata: {{t: {value}}}\n"
        )

    chart = shutil.copytree(CHART, upgrade.tmp_path / "chart")
    write(chart / "templates" / "zz.yaml", extra("2026-12-28T09:00:00Z"))
    write(upgrade.baseline, upgrade.baseline.read_text() + extra("2026-12-28T10:00:00+01:00"))
    assert upgrade.check(chart=chart).returncode == 1


def test_add_remove_and_null_have_their_own_fingerprints() -> None:
    absent, null, one = (config_map(d) for d in ("{a: x}", "{a: x, b: null}", "{a: x, b: '1'}"))
    pairs = [(absent, null), (null, absent), (absent, one), (null, one)]
    assert len({compared(*pair).fingerprint for pair in pairs}) == len(pairs)


def test_old_acceptance_does_not_cover_a_new_baseline(upgrade: Upgrade) -> None:
    reviewed = changed(upgrade.values, "resources.api.limits.memory", "3Gi")
    fingerprint = upgrade.check(reviewed).stderr.split("fingerprint ")[1].strip()
    write(upgrade.baseline, upgrade.baseline.read_text().replace("memory: 2Gi", "memory: 5Gi"))
    assert upgrade.check(reviewed, "--accept", fingerprint).returncode == 1


@pytest.mark.parametrize(
    "document",
    [
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: x}\nbinaryData: {MARK: VALUE}\n",
        "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: x}\nspec: {template: {spec: "
        "{containers: [{resources: {limits: {MARK/gpu: VALUE}}}]}}}\n",
        "apiVersion: example.invalid/v1\nkind: MARKKind\nmetadata: {name: x}\n"
        "spec: {MARK: VALUE, env: {name: VALUE}}\n",
        "apiVersion: v1\nkind: Service\nmetadata: {name: x}\nspec: {selector: {MARK: VALUE}}\n",
    ],
)
def test_operator_chosen_keys_are_never_listed(document: str) -> None:
    old = document.replace("MARK", SENTINEL).replace("VALUE", "one")
    new = document.replace("MARK", SENTINEL).replace("VALUE", "two")
    lines = compared(old, new).lines
    assert lines
    assert SENTINEL not in "".join(lines)


def test_details_are_written_privately_and_never_over_a_file(upgrade: Upgrade) -> None:
    values = changed(upgrade.values, "config.ingestionPolicy", f"{SENTINEL} other")
    details = upgrade.tmp_path / "details.json"
    assert upgrade.check(values, "--details", str(details)).returncode == 1
    assert f"{SENTINEL} other" in details.read_text()
    assert stat.S_IMODE(details.stat().st_mode) == 0o600
    assert upgrade.check(values, "--details", str(details)).returncode == 2


IMAGES = {
    "image": "r.invalid/one@sha256:app",
    "backupImage": "r.invalid/one@sha256:backup",
    "dashboard.image": "r.invalid/one@sha256:dash",
}


def workload(kind: str, name: str, container: str, image: str, api: str = "batch/v1") -> str:
    pod = f"{{template: {{spec: {{containers: [{{name: {container}, image: {image}}}]}}}}}}"
    spec = f"{{jobTemplate: {{spec: {pod}}}}}" if kind == "CronJob" else pod
    return (
        f"apiVersion: {api}\nkind: {kind}\nmetadata:\n  name: knowledge-vault-{name}\n"
        f"  labels: {{app.kubernetes.io/instance: knowledge-vault}}\nspec: {spec}\n"
    )


@pytest.mark.parametrize(
    ("kind", "name", "container", "role", "api"),
    [
        ("Job", "migration", "migrate", "image", "batch/v1"),
        ("CronJob", "backup", "backup", "backupImage", "batch/v1"),
        ("Deployment", "dashboard", "dashboard", "dashboard.image", "apps/v1"),
    ],
)
def test_each_container_takes_only_its_own_image(
    kind: str, name: str, container: str, role: str, api: str
) -> None:
    before = workload(kind, name, container, "r.invalid/one@sha256:old", api)
    for candidate, reference in IMAGES.items():
        result = check.compare(
            check.objects(before, "n"),
            check.objects(workload(kind, name, container, reference, api), "n"),
            IMAGES,
            "knowledge-vault",
            "n",
        )
        assert result.updated == (candidate == role)
        assert bool(result.lines) == (candidate != role)


def test_a_look_alike_path_in_a_custom_object_is_refused() -> None:
    rule = (
        "apiVersion: example.invalid/v1\nkind: Policy\nmetadata: {name: knowledge-vault-api}\n"
        "spec: {policy: {containers: {worker: {image: IMAGE}}}}\n"
    )
    result = check.compare(
        check.objects(rule.replace("IMAGE", "r.invalid/one@sha256:old"), "n"),
        check.objects(rule.replace("IMAGE", IMAGES["image"]), "n"),
        IMAGES,
        "knowledge-vault",
        "n",
    )
    assert result.updated == 0
    assert result.lines


def test_every_bundle_image_in_the_chart_is_recognised(tmp_path: Path) -> None:
    """A renamed or new container would show here, not on the next real upgrade."""
    values = operator_values()
    example = yaml.safe_load((CHART / "values-dashboard-private.yaml").read_text())
    del example["dashboard"]["image"]
    values["dashboard"] = example["dashboard"]
    values["watchdog"] = {"enabled": True}
    values["dashboard"]["coreHost"] = f"{SENTINEL}.private.invalid"
    upgrade = Upgrade(tmp_path)
    upgrade.values = values
    write(upgrade.baseline, template(tmp_path, values, images("a")))
    result = upgrade.check()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "expected image updates: 8" in result.stdout


@pytest.mark.parametrize(
    ("builtin", "path", "shown"),
    [
        (True, ("data", "env"), "data.*"),
        (True, ("metadata", "annotations", "name"), "metadata.annotations.*"),
        (True, ("spec", "operatorChosen", "name"), "spec.*"),
        (False, ("spec", "env"), "spec.*"),
        (True, ("spec", "containers", 0, "image"), "spec.containers.0.image"),
    ],
)
def test_only_structural_names_are_printed(
    builtin: bool, path: tuple[Any, ...], shown: str
) -> None:
    assert check.safe_path(path, builtin) == shown


def test_fingerprint_depends_on_what_was_there_before() -> None:
    after = config_map("{a: new}")
    assert (
        compared(config_map("{a: one}"), after).fingerprint
        != compared(config_map("{a: two}"), after).fingerprint
    )


def test_an_unknown_container_does_not_take_a_bundle_image() -> None:
    before = workload("Deployment", "api", "sidecar", "r.invalid/one@sha256:old", "apps/v1")
    after = workload("Deployment", "api", "sidecar", IMAGES["image"], "apps/v1")
    result = check.compare(
        check.objects(before, "n"), check.objects(after, "n"), IMAGES, "knowledge-vault", "n"
    )
    assert result.updated == 0
    assert result.lines


def test_only_the_pod_spec_takes_a_bundle_image() -> None:
    container = {"name": "api", "image": IMAGES["image"]}
    pod = {"template": {"spec": {"containers": [container]}}}
    item = {
        "metadata": {"labels": {"app.kubernetes.io/instance": "knowledge-vault"}},
        "spec": {**pod, "other": pod},
    }
    key = ("apps/v1", "Deployment", "n", "knowledge-vault-api")
    old = "r.invalid/one@sha256:old"
    for path, expected in (
        (("spec", "template", "spec", "containers", 0, "image"), True),
        (("spec", "other", "template", "spec", "containers", 0, "image"), False),
        (("spec", "other", "spec", "containers", 0, "image"), False),
    ):
        arguments = (key, item, path, old, IMAGES["image"], IMAGES, "knowledge-vault", "n")
        assert check.is_image_update(*arguments) is expected, path


@pytest.mark.parametrize(
    "word", ["yes", "Y", "n", "True", "0x10", "1:20", "null", "~", "2026-12-28", "1.0"]
)
def test_an_unquoted_key_is_not_the_quoted_string(word: str) -> None:
    plain = config_map(f"{{? {word} : abc}}")
    quoted = config_map(f"{{'{word}': abc}}")
    for old, new in ((plain, quoted), (quoted, plain)):
        result = compared(old, new)
        assert result.lines
        assert word not in "".join(result.lines).split("data")[-1]


@pytest.mark.parametrize("key", ["yes", "0x10"])
def test_key_typing_between_baseline_and_render_is_refused(upgrade: Upgrade, key: str) -> None:
    def extra(entry: str) -> str:
        return f"---\napiVersion: v1\nkind: ConfigMap\nmetadata: {{name: t}}\ndata: {{{entry}}}\n"

    chart = shutil.copytree(CHART, upgrade.tmp_path / "chart")
    write(chart / "templates" / "zz.yaml", extra(f'"{key}": {SENTINEL}'))
    write(upgrade.baseline, upgrade.baseline.read_text() + extra(f"{key}: {SENTINEL}"))
    result = upgrade.check(chart=chart)
    assert result.returncode == 1, result.stderr
    assert key not in result.stdout.split("data")[-1]


@pytest.mark.parametrize(
    "data",
    [
        "{flag: ! yes}",
        "{flag: ! 1}",
        "{flag: ! ~}",
        '{flag: ! "yes"}',
        "{! yes: abc}",
        "{! <<: {a: b}}",
        "{<<: {a: b}}",
        "{a: one, <<: {a: two}}",
        "{1: a, '1': b}",
        "{'1': a, 1: b}",
        "{true: a, yes: b}",
        "{'true': a, yes: b}",
        "{0x10: a, 16: b}",
        "{010: a, '8': b}",
        "{1.0: a, 1: b}",
        "{1000000.0: a, '1e+06': b}",
        "{.inf: a, '.Inf': b}",
        "{!!int 1: a, '1': b}",
        "{0.1: a, '0.100000001': b}",
        "{16777216: a, '16777217': b}",
        "{!!binary eWVz: a, yes: b}",
        "{!!binary YQ==: a, a: b}",
    ],
)
def test_a_manifest_open_to_two_readings_is_refused(data: str) -> None:
    with pytest.raises(check.CheckError):
        check.objects(config_map(data), "n")


@pytest.mark.parametrize(
    "data",
    [
        "{'1': a, '1.0': b}",
        "{'yes': a, 'true': b}",
        "{1: a, 2: b}",
        "{.env: a, .htpasswd: b}",
        "{'<<': a}",
        "{a: '!', b: '<<', c: <<}",
        "{a: !!str yes}",
    ],
)
def test_distinct_keys_and_quoted_text_are_read(data: str) -> None:
    assert check.objects(config_map(data), "n")


@pytest.mark.parametrize("data", ["{MARK: ! yes}", "{<<: {MARK: a}}", "{1: MARK, '1': MARK}"])
def test_an_ambiguous_render_is_refused_without_quoting_it(upgrade: Upgrade, data: str) -> None:
    body = data.replace("MARK", SENTINEL)
    write(upgrade.baseline, f"{upgrade.baseline.read_text()}---\n{config_map(body)}")
    result = upgrade.check()  # asserts the marker reaches neither stream
    assert result.returncode == 2
    assert "cannot compare" in result.stderr


@pytest.mark.parametrize(
    "document",
    [
        "apiVersion: test/v1\nkind: MARK\nmetadata: {name: MARK}\n",
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: x}\ndata: {MARK: a, MARK: b}\n",
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: x}\ndata: !MARK {}\n",
        "MARK: [unclosed\n",
        "- MARK\n",
    ],
)
def test_refusing_a_manifest_does_not_quote_it(upgrade: Upgrade, document: str) -> None:
    broken = document.replace("MARK", SENTINEL)
    write(upgrade.baseline, f"{broken}---\n{broken}")
    result = upgrade.check()  # asserts the marker reaches neither stream
    assert result.returncode == 2
    assert "cannot compare" in result.stderr


def test_a_workload_outside_the_release_namespace_keeps_no_image_exception() -> None:
    before = workload("Job", "migration", "migrate", "r.invalid/one@sha256:old")
    after = workload("Job", "migration", "migrate", IMAGES["image"])
    result = check.compare(
        check.objects(before, "elsewhere"),
        check.objects(after, "elsewhere"),
        IMAGES,
        "knowledge-vault",
        "n",
    )
    assert result.updated == 0
    assert result.lines
