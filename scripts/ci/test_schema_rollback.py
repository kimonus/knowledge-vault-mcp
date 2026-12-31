#!/usr/bin/env python3
"""Rehearse application rollback across a migration through the chart (#234, ADR 0016).

Runs only against a disposable Minikube profile with synthetic data. The migrations of the derived
images are synthetic: one declares the previous head compatible and one declares nothing older.
"""

import argparse
import json
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

PROFILE = "kv-rollback"
CHART = "charts/knowledge-vault"
NAME = "kv"
DEPLOYMENTS = ("api", "worker")
INCOMPATIBLE = "This image cannot run on this database."
DOWNGRADE_JOB = Path("deploy/kubernetes/schema-downgrade-job.yaml")


def run(args: list[str], data: str | None = None, *, check: bool = True, timeout: int = 420):
    result = subprocess.run(  # noqa: S603 - fixed argv of a disposable rehearsal
        args, input=data, text=True, capture_output=True, check=False, timeout=timeout
    )
    if check and result.returncode:
        # The cluster holds only synthetic data and throwaway credentials.
        raise RuntimeError(f"{' '.join(args[:4])} failed: {result.stderr[-2000:]}")
    return result


def step(message: str) -> None:
    print(f"== {message}", flush=True)


class Release:
    """One Helm release in its own namespace, with throwaway credentials."""

    def __init__(self, namespace: str, directory: Path) -> None:
        self.kubectl = ["kubectl", "--context", PROFILE, "--namespace", namespace]
        self.helm = ["helm", "--kube-context", PROFILE, "--namespace", namespace]
        self.directory = directory
        run([*self.kubectl, "create", "namespace", namespace])
        password = secrets.token_urlsafe(32)
        self._secret("auth", {"token-pepper": secrets.token_urlsafe(40), "bootstrap-tokens": "[]"})
        self._secret("postgres", {"username": "kv", "password": password, "database": "kv"})
        url = f"postgresql+psycopg://kv:{password}@{NAME}-postgresql:5432/kv"
        self._secret("database", {"database-url": url})

    def _secret(self, name: str, data: dict[str, str]) -> None:
        body = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name},
            "stringData": data,
        }
        run([*self.kubectl, "apply", "-f", "-"], json.dumps(body))

    def deploy(
        self, verb: str, tag: str, chart: str = CHART, *, check: bool = True, wait: str = "6m"
    ):
        """Install or upgrade without --wait: new Pods wait for the post-upgrade migration."""
        values = {
            "fullnameOverride": NAME,
            "image": {"repository": "knowledge-vault", "tag": tag, "pullPolicy": "Never"},
            "auth": {"existingSecret": "auth"},
            "database": {"existingSecret": "database"},
            "internalPostgresql": {"enabled": True, "existingSecret": "postgres", "storage": "1Gi"},
            "config": {
                "embeddingsEnabled": False,
                "publicBaseUrl": "https://rollback.example.test",
                "authIssuerUrl": "https://rollback.example.test",
            },
        }
        path = self.directory / f"{tag}.json"
        path.write_text(json.dumps(values))
        return run(
            [*self.helm, verb, NAME, chart, "--values", str(path), "--timeout", wait], check=check
        )

    def rollback(self, revision: int) -> None:
        run([*self.helm, "rollback", NAME, str(revision), "--timeout", "6m"])

    def revision(self) -> int:
        return json.loads(run([*self.helm, "history", NAME, "-o", "json"]).stdout)[-1]["revision"]

    def ready(self) -> None:
        for name in DEPLOYMENTS:
            run(
                [
                    *self.kubectl,
                    "rollout",
                    "status",
                    f"deployment/{NAME}-{name}",
                    "--timeout=300s",
                ]
            )
            # rollout status also succeeds for a Deployment scaled to zero.
            query = [*self.kubectl, "get", f"deployment/{NAME}-{name}", "-o"]
            available = run([*query, "jsonpath={.status.availableReplicas}"]).stdout
            if int(available or 0) < 1:
                raise RuntimeError(f"{name} has no available replica")

    def schema(self) -> str:
        query = (
            'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc '
            '"SELECT version_num FROM alembic_version"'
        )
        pod = f"statefulset/{NAME}-postgresql"
        return run([*self.kubectl, "exec", pod, "--", "sh", "-c", query]).stdout.strip()

    def expect_schema(self, expected: str) -> None:
        actual = self.schema()
        if actual != expected:
            raise RuntimeError(f"database revision is {actual}, expected {expected}")

    def expect_message(self, component: str, container: str) -> None:
        """Require the refusal in the log of a Pod of this component, within a bounded time."""
        selector = f"app.kubernetes.io/component={component}"
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            pods = run([*self.kubectl, "get", "pods", "-l", selector, "-o", "name"]).stdout.split()
            for pod in pods:
                for extra in ([], ["--previous"]):
                    args = [*self.kubectl, "logs", pod, "-c", container, *extra]
                    log = run(args, check=False)
                    if INCOMPATIBLE in log.stdout + log.stderr:
                        return
            time.sleep(3)
        self.diagnose(selector, container)
        raise RuntimeError(f"no refusal from {component} within 180 seconds")

    def diagnose(self, selector: str, container: str) -> None:
        for args in (
            ["get", "pods,jobs", "--show-labels"],
            ["logs", "-l", selector, "-c", container, "--tail=40"],
            ["get", "events", "--sort-by=.lastTimestamp"],
        ):
            result = run([*self.kubectl, *args], check=False)
            print((result.stdout + result.stderr)[-4000:], flush=True)

    def downgrade(self, tag: str, revision: str) -> None:
        """Stop the writers and run the runbook's Job manifest from the newer image."""
        for name in DEPLOYMENTS:
            target = f"deployment/{NAME}-{name}"
            run([*self.kubectl, "scale", target, "--replicas=0"])
            run([*self.kubectl, "rollout", "status", target, "--timeout=180s"])
        manifest = DOWNGRADE_JOB.read_text()
        for placeholder, value in {
            "APP_NAME": "knowledge-vault",
            "RELEASE": NAME,
            "FULLNAME": NAME,
            "IMAGE": f"knowledge-vault:{tag}",
            "DATABASE_SECRET": "database",
            "DATABASE_URL_KEY": "database-url",
            "TARGET_REVISION": revision,
        }.items():
            manifest = manifest.replace(f"__{placeholder}__", value)
        run([*self.kubectl, "apply", "-f", "-"], manifest)
        job = f"job/{NAME}-schema-downgrade"
        run([*self.kubectl, "wait", "--for=condition=complete", job, "--timeout=180s"])

    def restore_replicas(self) -> None:
        """Scale back what the downgrade stopped, if the rollback did not."""
        for name in DEPLOYMENTS:
            target = f"deployment/{NAME}-{name}"
            query = [*self.kubectl, "get", target, "-o", "jsonpath={.spec.replicas}"]
            replicas = run(query).stdout
            print(f"{name}: replicas after helm rollback: {replicas}", flush=True)
            if replicas == "0":
                run([*self.kubectl, "scale", target, "--replicas=1"])


def build_synthetic(directory: Path, base: str, tag: str, down: str, floor: str) -> str:
    """Build `base` plus one empty revision after `down` that declares `floor`."""
    revision = f"{tag}_synthetic"
    floor = revision if floor == "self" else floor
    context = directory / tag
    context.mkdir()
    (context / f"{revision}.py").write_text(
        "from alembic import op\n"  # noqa: S608 - fixed names, synthetic database
        f'revision = "{revision}"\n'
        f'down_revision = "{down}"\n'
        "branch_labels = None\n"
        "depends_on = None\n"
        "def upgrade():\n"
        '    op.execute("INSERT INTO schema_compatibility VALUES '
        f"('{revision}', '{floor}')\")\n"
        "def downgrade():\n"
        '    op.execute("DELETE FROM schema_compatibility WHERE revision = '
        f"'{revision}'\")\n"
    )
    (context / "Dockerfile").write_text(
        f"FROM {base}\nCOPY {revision}.py /app/migrations/versions/\n"
    )
    run(["docker", "build", "--tag", f"knowledge-vault:{tag}", str(context)])
    return revision


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pinned-image", required=True, help="image of the pre-0009 commit")
    parser.add_argument("--pinned-chart", required=True, help="chart of the pre-0009 commit")
    args = parser.parse_args()
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    head = script.get_current_head()
    if head is None:
        raise RuntimeError("one migration head is required")
    previous = script.get_revision("0009_schema_compatibility").down_revision
    with tempfile.TemporaryDirectory(prefix="kv-rollback-") as name:
        directory = Path(name)
        compatible = build_synthetic(directory, "knowledge-vault:ci", "next", head, head)
        broken = build_synthetic(directory, "knowledge-vault:next", "broken", compatible, "self")
        run(["docker", "tag", args.pinned_image, "knowledge-vault:pinned"])
        for tag in ("ci", "next", "broken", "pinned"):
            step(f"load knowledge-vault:{tag}")
            image = f"knowledge-vault:{tag}"
            run(["minikube", "-p", PROFILE, "image", "load", image], timeout=900)

        step("install, then upgrade across a compatible migration")
        release = Release("compatible", directory)
        release.deploy("install", "ci")
        release.ready()
        release.expect_schema(str(head))
        release.deploy("upgrade", "next")
        release.ready()
        release.expect_schema(compatible)

        step("helm rollback keeps the newer schema")
        release.rollback(1)
        release.ready()
        release.expect_schema(compatible)

        step("helm upgrade to the older image: the migration Job leaves the schema alone")
        release.deploy("upgrade", "next")
        release.ready()
        release.deploy("upgrade", "ci")
        release.ready()
        release.expect_schema(compatible)

        step("an incompatible schema is refused by helm upgrade and by helm rollback")
        release.deploy("upgrade", "next")
        release.ready()
        release.deploy("upgrade", "broken")
        release.ready()
        release.expect_schema(broken)
        refused = release.deploy("upgrade", "ci", check=False, wait="90s")
        if refused.returncode == 0:
            raise RuntimeError("an upgrade to an incompatible older image succeeded")
        print(refused.stderr[-2000:], flush=True)
        release.expect_message("migration", "migrate")
        release.expect_message("api", "wait-for-migration")
        release.rollback(1)
        release.expect_message("api", "wait-for-migration")
        release.expect_message("worker", "wait-for-migration")

        run([*release.kubectl, "delete", "namespace", "compatible", "--timeout=300s"])

        step("leave the first build with 0009: downgrade, then helm rollback")
        release = Release("downgrade", directory)
        release.deploy("install", "pinned", args.pinned_chart)
        release.ready()
        release.expect_schema(str(previous))
        installed = release.revision()
        release.deploy("upgrade", "ci")
        release.ready()
        release.expect_schema(str(head))
        release.downgrade("ci", str(previous))
        release.rollback(installed)
        release.restore_replicas()
        release.ready()
        release.expect_schema(str(previous))

        step("the chart still starts an image that has no schema command")
        release.deploy("upgrade", "pinned")
        release.ready()
        release.expect_schema(str(previous))
    step("rollback rehearsal passed")


if __name__ == "__main__":
    main()
