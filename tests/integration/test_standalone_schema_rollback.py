"""Rollback across a migration through the standalone controller (#241, ADR 0016).

Opt-in, Docker only. The later migrations are synthetic images derived from the candidate. The
downgrade for builds without the record runs the commands of the migration runbook as written.
"""

import asyncio
import importlib.util
import json
import os
import re
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from test_standalone_docker_lifecycle import CONTROLLER, late_write, run
from test_standalone_upgrade_boundary import control, prepare

pytestmark = pytest.mark.skipif(
    not os.environ.get("KV_DOCKER_TEST_APP_IMAGE"), reason="opt-in Docker images required"
)

ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs/runbooks/migrations.md"
WITHOUT_RECORD = "0009_schema_compatibility"


def head() -> str:
    revision = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()
    assert revision is not None
    return revision


def settings(state) -> dict:
    return json.loads((state / "config.json").read_text())


def containers(state, service: str) -> list[str]:
    return run(
        "docker",
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        "label=com.docker.compose.project=" + settings(state)["project"],
        "--filter",
        "label=com.docker.compose.service=" + service,
    ).split()


def database_revision(state) -> str:
    return run(
        "docker",
        "exec",
        containers(state, "db")[0],
        "psql",
        "-U",
        "knowledge_vault",
        "-d",
        "knowledge_vault",
        "--no-psqlrc",
        "--tuples-only",
        "--no-align",
        "--command",
        "SELECT version_num FROM alembic_version",
    ).strip()


class Vault:
    def __init__(self, state, repository, key):
        self.state, self.repository, self.key = state, repository, key
        self.written: dict[str, str] = {}

    def write(self, name: str) -> None:
        self.written[name] = asyncio.run(late_write(self.state, key=name))

    def check_writes(self) -> None:
        for name, identifier in self.written.items():
            assert asyncio.run(late_write(self.state, assertion_id=identifier, key=name))

    def upgrade_arguments(self, image: str) -> list:
        return [
            "upgrade",
            "--app-image",
            image,
            "--repository",
            self.repository,
            "--password-file",
            self.key,
        ]

    def upgrade(self, image: str) -> None:
        control(self.state, *self.upgrade_arguments(image))

    def assert_refused(self, image: str) -> None:
        before = (self.state / "config.json").read_bytes()
        writers = [containers(self.state, service) for service in ("api", "worker", "gateway")]
        result = subprocess.run(  # noqa: S603
            [
                sys.executable,
                str(CONTROLLER),
                "--state",
                str(self.state),
                *(str(value) for value in self.upgrade_arguments(image)),
            ],
            capture_output=True,
            check=False,
            timeout=300,
        )
        assert result.returncode == 1
        assert b"nothing was stopped or changed" in result.stderr
        assert (self.state / "config.json").read_bytes() == before
        assert writers == [
            containers(self.state, service) for service in ("api", "worker", "gateway")
        ]
        self.check_writes()


def vault(tmp_path, offset: int) -> Vault:
    port = int(os.environ.get("KV_DOCKER_TEST_PORT", "18443")) + offset
    state, repository, key, _ = prepare(tmp_path, port)
    return Vault(state, repository, key)


def image_id(reference: str) -> str:
    return run("docker", "image", "inspect", "--format", "{{.Id}}", reference).strip()


def test_rollback_across_a_compatible_migration_keeps_the_database(tmp_path):
    candidate = os.environ["KV_DOCKER_TEST_APP_IMAGE"]
    base = run("docker", "image", "inspect", "--format", "{{index .RepoTags 0}}", candidate).strip()
    build = runpy.run_path(str(ROOT / "scripts/ci/test_schema_rollback.py"))["build_synthetic"]
    images = tmp_path / "images"
    source = vault(tmp_path, 10)
    images.mkdir()
    tags: list[str] = []
    try:
        following = build(images, base, "standalonenext", head(), head())
        tags.append("knowledge-vault:standalonenext")
        broken = build(images, tags[0], "standalonebroken", following, "self")
        tags.append("knowledge-vault:standalonebroken")
        newer, incompatible = (image_id(tag) for tag in tags)
        volume = settings(source.state)["database_volume"]
        source.write("before-upgrade")
        source.upgrade(newer)
        assert database_revision(source.state) == following
        source.write("on-newer-schema")

        # A rollback that fails after its migration step is recovered forward, as any upgrade.
        spec = importlib.util.spec_from_file_location("rollback_controller", CONTROLLER)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        instance = module.Instance(source.state, settings(source.state))
        wait = instance.wait

        def never_ready(service):
            if service == "api":
                raise module.Failed("injected readiness failure")
            wait(service)

        instance.wait = never_ready
        with (
            module.lifecycle_lock(source.state),
            pytest.raises(module.Failed, match="injected"),
        ):
            instance.upgrade(candidate, source.repository, source.key)
        assert settings(source.state)["state"] == "upgrade-failed"
        assert settings(source.state)["operation"]["migration_completed"]
        control(source.state, "recover")

        assert settings(source.state)["app_image"] == candidate
        assert settings(source.state)["database_volume"] == volume
        assert database_revision(source.state) == following
        source.write("after-rollback")
        source.check_writes()
        # The migration command of a later start leaves the newer schema alone.
        control(source.state, "stop")
        control(source.state, "start")
        assert database_revision(source.state) == following
        source.check_writes()

        source.upgrade(newer)
        source.upgrade(incompatible)
        assert database_revision(source.state) == broken
        source.assert_refused(newer)
        source.assert_refused(candidate)
    finally:
        # Derived images must go before the job removes the candidate they are built on.
        for service in ("api", "worker"):
            for identifier in containers(source.state, service):
                run("docker", "rm", "--force", identifier)
        control(source.state, "stop")
        for tag in reversed(tags):
            run("docker", "image", "rm", tag)


def test_documented_downgrade_returns_to_a_build_without_the_record(tmp_path):
    candidate = os.environ["KV_DOCKER_TEST_APP_IMAGE"]
    # The last build whose standalone guard requires its exact head; CI builds it from its commit.
    older = os.environ["KV_DOCKER_TEST_PINNED_IMAGE"]
    source = vault(tmp_path, 11)
    source.write("before-downgrade")

    source.assert_refused(older)
    assert database_revision(source.state) == head()

    block = re.search(
        r"<!-- standalone-downgrade -->\n```bash\n(.*?)```", RUNBOOK.read_text(), re.DOTALL
    )
    assert block
    subprocess.run(  # noqa: S603 - the reviewed runbook of this checkout
        ["/usr/bin/env", "bash", "-c", block.group(1)],
        cwd=ROOT,
        env=os.environ | {"STATE": str(source.state)},
        check=True,
        timeout=300,
    )
    assert database_revision(source.state) == WITHOUT_RECORD

    source.upgrade(older)
    assert database_revision(source.state) == WITHOUT_RECORD
    source.check_writes()
    source.write("on-older-build")

    # Forward again: the candidate has to upgrade first.
    source.upgrade(candidate)
    assert database_revision(source.state) == head()
    source.check_writes()
    control(source.state, "stop")
