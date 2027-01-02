"""The controller asks a candidate image whether it can run before it stops anything (#241)."""

import json
import os
import subprocess
from unittest.mock import Mock

import pytest
from test_standalone_docker_controller import controller as c

CURRENT = "sha256:" + "a" * 64
CANDIDATE = "sha256:" + "b" * 64


class Engine:
    """Answer the two probes and remember what each call could see."""

    def __init__(self, answer: bytes | None, *, knows_revision: bool = True):
        self.answer, self.knows_revision = answer, knows_revision
        self.probes: list[tuple[str, str]] = []

    def compose(self, *args, image=None, **_kwargs):
        entrypoint = args[args.index("--entrypoint") + 1]
        self.probes.append((entrypoint, image))
        if entrypoint == "sh" and self.answer is not None:
            return self.answer + b"\n"
        if entrypoint == "alembic" and self.knows_revision:
            return b""
        raise c.Failed("docker operation failed")


def instance_at(tmp_path, state="ready"):
    tmp_path.chmod(0o700)
    config = {"state": state, "app_image": CURRENT, "credential_volume": "volume"}
    c.private_file(tmp_path / "config.json", json.dumps(config).encode())
    instance = object.__new__(c.Instance)
    instance.path, instance.config, instance.docker = tmp_path, config, ["docker"]
    instance.wait = Mock()
    instance.quiesce = Mock()
    instance.repository = Mock(return_value="c" * 64)
    instance.start_runtime = Mock()
    return instance


def upgrade(instance, engine, monkeypatch, tmp_path):
    instance.compose = engine.compose
    monkeypatch.setattr(c, "call", Mock(return_value=b""))
    instance.upgrade(CANDIDATE, tmp_path / "repository", tmp_path / "key")


@pytest.mark.parametrize("answer", [b"0", b"3"])
def test_candidate_that_runs_or_upgrades_is_accepted(tmp_path, monkeypatch, answer):
    instance, engine = instance_at(tmp_path), Engine(answer)

    upgrade(instance, engine, monkeypatch, tmp_path)

    assert engine.probes == [("sh", CANDIDATE)]
    instance.wait.assert_called_once_with("db")
    assert instance.config["app_image"] == CANDIDATE
    assert instance.config["state"] == "ready"


@pytest.mark.parametrize("answer", [b"1", b"137", b"", b"unexpected", None])
def test_refusal_leaves_the_instance_as_it_was(tmp_path, monkeypatch, answer):
    instance, engine = instance_at(tmp_path), Engine(answer)
    before = (tmp_path / "config.json").read_bytes()

    with pytest.raises(c.Failed, match="nothing was stopped or changed"):
        upgrade(instance, engine, monkeypatch, tmp_path)

    instance.quiesce.assert_not_called()
    instance.repository.assert_not_called()
    assert (tmp_path / "config.json").read_bytes() == before
    # A build that has `check` and refuses is never asked a weaker question.
    assert engine.probes == [("sh", CANDIDATE)]


@pytest.mark.parametrize("answer", [b"2", b"none"])
def test_build_without_check_must_know_the_revision(tmp_path, monkeypatch, answer):
    instance, engine = instance_at(tmp_path), Engine(answer)

    upgrade(instance, engine, monkeypatch, tmp_path)

    assert engine.probes == [("sh", CANDIDATE), ("alembic", CANDIDATE)]
    assert instance.config["app_image"] == CANDIDATE


@pytest.mark.parametrize("answer", [b"2", b"none"])
def test_build_without_check_on_an_unknown_revision_is_refused(tmp_path, monkeypatch, answer):
    instance = instance_at(tmp_path)

    with pytest.raises(c.Failed, match="nothing was stopped or changed"):
        upgrade(instance, Engine(answer, knows_revision=False), monkeypatch, tmp_path)

    instance.quiesce.assert_not_called()
    assert instance.config["app_image"] == CURRENT


@pytest.mark.parametrize(
    ("command", "answer"),
    [(None, b"none"), ("exit 0", b"0"), ("exit 1", b"1"), ("exit 2", b"2"), ("exit 3", b"3")],
)
def test_the_probe_script_reports_the_command_it_finds(tmp_path, command, answer):
    if command is not None:
        executable = tmp_path / "knowledge-vault-schema"
        executable.write_text(f"#!/bin/sh\n{command}\n")
        executable.chmod(0o700)

    result = subprocess.run(  # noqa: S603
        ["/bin/sh", "-c", c.SCHEMA_CHECK],
        capture_output=True,
        check=True,
        env={"PATH": str(tmp_path)},
    )

    assert result.stdout.strip() == answer


def test_a_database_that_is_not_running_refuses_before_any_probe(tmp_path, monkeypatch):
    instance, engine = instance_at(tmp_path), Engine(b"0")
    instance.wait = Mock(side_effect=c.Failed("db stopped before readiness"))

    with pytest.raises(c.Failed, match="db stopped"):
        upgrade(instance, engine, monkeypatch, tmp_path)

    assert engine.probes == []
    instance.quiesce.assert_not_called()


def test_refused_resumed_upgrade_stays_as_journaled(tmp_path, monkeypatch):
    instance = instance_at(tmp_path)
    instance.begin("upgrade", candidate_app_image=CANDIDATE, upgrade_recovery="forward-v1")
    instance.config["state"] = "upgrade-failed"
    instance.save()
    before = (tmp_path / "config.json").read_bytes()
    instance.compose = Engine(b"1").compose
    monkeypatch.setattr(c, "call", Mock(return_value=b""))

    with pytest.raises(c.Failed, match="nothing was stopped or changed"):
        instance.recover(tmp_path / "repository", tmp_path / "key")

    instance.quiesce.assert_not_called()
    assert (tmp_path / "config.json").read_bytes() == before


def test_candidate_image_is_used_for_one_call_only(tmp_path, monkeypatch):
    instance = instance_at(tmp_path)
    instance.config.update(
        project="kv-fixture",
        context="default",
        database_volume="database",
        gateway_image=CURRENT,
        port=8443,
        credential_generation=None,
    )
    (tmp_path / "secrets").mkdir(mode=0o700)
    seen = []

    def invoke(command, **_kwargs):
        seen.append(os.environ.get("KV_APP_IMAGE"))
        return b""

    monkeypatch.setattr(c, "call", invoke)
    monkeypatch.setenv("KV_APP_IMAGE", "ambient")
    instance.compose("ps", image=CANDIDATE)
    instance.compose("ps")

    # The environment overrides the env file, which keeps naming the instance's own image.
    assert seen == [CANDIDATE, None]
    assert f"KV_APP_IMAGE='{CURRENT}'" in (tmp_path / "compose.env").read_text()
    assert os.environ["KV_APP_IMAGE"] == "ambient"
