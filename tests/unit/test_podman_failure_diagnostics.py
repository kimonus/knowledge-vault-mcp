import ast
import json
import runpy
import subprocess
from pathlib import Path

import pytest

MODULE = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/ci/podman_failure_diagnostics.py")
)
PROJECT = "kv" + "a" * 24
API = "b" * 64
DB = "c" * 64
PRIVATE = "never-publish-private-payload-value"


def completed(args, stdout="", returncode=0):
    return subprocess.CompletedProcess(args, returncode, stdout, PRIVATE)


class Engine:
    def __init__(self, *, foreign=False):
        self.foreign = foreign
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "ps":
            return completed(args, API + "\n" + DB)
        if args[:2] == ("container", "inspect"):
            return completed(
                args,
                json.dumps(
                    [
                        {
                            "Id": args[2],
                            "Config": {
                                "WorkingDir": "/app",
                                "Env": [PRIVATE],
                                "Labels": {
                                    "com.docker.compose.project": "unrelated"
                                    if self.foreign
                                    else PROJECT,
                                    "com.docker.compose.service": "api" if args[2] == API else "db",
                                },
                            },
                            "State": {
                                "Status": "running",
                                "Healthcheck": {
                                    "Status": "unhealthy",
                                    "FailingStreak": 3,
                                    "Log": [
                                        {"ExitCode": 1, "Output": PRIVATE + " PermissionError"}
                                    ],
                                },
                            },
                            "RestartCount": 0,
                        }
                    ]
                ),
            )
        if args[0] == "logs":
            return completed(
                args,
                json.dumps(
                    {
                        "error_type": "sqlalchemy.exc.OperationalError",
                        "sqlstate": "28P01",
                        "assertion": PRIVATE,
                        "error_frames": [PRIVATE],
                    }
                ),
            )
        if args[:3] == ("exec", API, "python"):
            return completed(
                args,
                json.dumps(
                    {
                        "uid": 10001,
                        "gid": 10001,
                        "payload": PRIVATE,
                        "cwd_is_app": True,
                        "alembic_config_readable": True,
                        "migration_directory_readable": True,
                        "database_network": {
                            "dns": True,
                            "tcp": True,
                            "classification": "reachable",
                            "addresses": [PRIVATE],
                        },
                        "secrets": {
                            "database-url": {
                                "uid": 10001,
                                "gid": 10001,
                                "mode": 384,
                                "readable": True,
                                "contents": PRIVATE,
                            }
                        },
                        "proxy_present": {"HTTP_PROXY": True, "HTTPS_PROXY": PRIVATE},
                        "http": {
                            "direct_ready": {
                                "http_status": 200,
                                "body": {
                                    "status": "ready",
                                    "database": True,
                                    "embedding": "disabled",
                                    "payload": PRIVATE,
                                },
                            },
                            "environment_proxy_ready": {
                                "http_status": 403,
                                "body": {"status": PRIVATE, "database": PRIVATE},
                            },
                        },
                    }
                ),
            )
        if args[:3] == ("exec", DB, "psql"):
            assert args[-1] == "SELECT version_num FROM alembic_version;"
            return completed(args, "0006_temporal_evidence\n" + PRIVATE)
        if args[:3] == ("exec", DB, "sh"):
            return completed(
                args,
                "uid 999\ngid 999\nfile postgres-password 999 999 600\nreadable postgres-password\n"
                + PRIVATE,
            )
        raise AssertionError(args)


def fixture(tmp_path, *, engine_id="synthetic-engine"):
    root = tmp_path / "standalone-podman-lifecycle"
    config = root / "test_synthetic/source/config.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {"engine": "podman", "engine_id": engine_id, "project": PROJECT, "private": PRIVATE}
        )
    )
    config.chmod(0o600)
    return root


def test_bounded_collection_never_echoes_logs_env_credentials_or_unknown_http_values(tmp_path):
    root = fixture(tmp_path)
    engine = Engine()
    records = MODULE["collect"](root, tmp_path, "synthetic-engine", engine)
    assert PRIVATE not in json.dumps(records)
    api, db = records[0]["services"]
    assert api["health_logs"] == [{"exit_code": 1, "classification": ["permission_denied"]}]
    assert api["logs"]["error_types"] == ["sqlalchemy.exc.OperationalError"]
    assert api["logs"]["sqlstates"] == ["28P01"]
    assert api["working_dir_is_app"] is True
    assert api["inside"]["cwd_is_app"] is True
    assert api["inside"]["alembic_config_readable"] is True
    assert api["inside"]["migration_directory_readable"] is True
    assert api["inside"]["proxy_present"] == {"HTTP_PROXY": True}
    assert api["inside"]["database_network"] == {
        "dns": True,
        "tcp": True,
        "classification": "reachable",
    }
    assert api["inside"]["http"]["direct_ready"]["database"] is True
    assert "status" not in api["inside"]["http"]["environment_proxy_ready"]
    assert db["schema"]["known_revisions"] == ["0006_temporal_evidence"]
    assert db["schema"]["unknown_revision_present"] is True
    assert db["inside"]["secrets"]["postgres-password"] == {
        "uid": 999,
        "gid": 999,
        "mode": 384,
        "readable": True,
    }
    assert all(args[0] in {"ps", "container", "logs", "exec"} for args in engine.calls)


def test_foreign_project_container_is_refused_before_logs_or_exec(tmp_path):
    root = fixture(tmp_path)
    engine = Engine(foreign=True)
    with pytest.raises(MODULE["DiagnosticRefused"]):
        MODULE["collect"](root, tmp_path, "synthetic-engine", engine)
    assert all(args[0] in {"ps", "container"} for args in engine.calls)


def test_other_engine_inventory_is_refused_before_any_engine_call(tmp_path):
    root = fixture(tmp_path, engine_id="another-engine")
    engine = Engine()
    with pytest.raises(MODULE["DiagnosticRefused"]):
        MODULE["collect"](root, tmp_path, "synthetic-engine", engine)
    assert engine.calls == []


def test_passive_snapshot_cannot_select_a_configuration_outside_verified_inventory(tmp_path):
    root = fixture(tmp_path)
    engine = Engine()
    with pytest.raises(MODULE["DiagnosticRefused"]):
        MODULE["collect"](
            root, tmp_path, "synthetic-engine", engine, only_path=tmp_path / "outside.json"
        )
    assert engine.calls == []


def test_unknown_log_fields_and_arbitrary_type_names_are_not_output():
    record = MODULE["log_summary"](
        json.dumps(
            {
                "error_type": PRIVATE,
                "sqlstate": PRIVATE,
                "message": PRIVATE,
                "error_frames": [PRIVATE],
            }
        )
    )
    assert PRIVATE not in json.dumps(record)
    assert record["error_types"] == [] and record["sqlstates"] == []


def test_hostile_health_payload_types_are_dropped_and_inside_script_compiles():
    record = MODULE["inside_summary"](
        {
            "uid": PRIVATE,
            "secrets": [],
            "proxy_present": [],
            "http": {
                "direct_ready": {
                    "body": {
                        "status": [PRIVATE],
                        "embedding": {"value": PRIVATE},
                        "database": PRIVATE,
                    }
                }
            },
        }
    )
    assert PRIVATE not in json.dumps(record)
    ast.parse(MODULE["INSIDE"])


def test_stopped_health_metadata_has_only_fixed_http_classifications_and_exit_values():
    value = MODULE["state_summary"](
        {
            "State": {
                "Status": "exited",
                "ExitCode": 1,
                "OOMKilled": False,
                "Healthcheck": {
                    "Status": "unhealthy",
                    "Log": [{"ExitCode": 1, "Output": "HTTP Error 503 " + PRIVATE}],
                },
            },
            "RestartCount": 0,
        }
    )
    assert value["status"] == "exited" and value["exit_code"] == 1
    assert value["oom_killed"] is False
    assert value["health_logs"] == [{"exit_code": 1, "classification": ["health_http_503"]}]
    assert PRIVATE not in json.dumps(value)
