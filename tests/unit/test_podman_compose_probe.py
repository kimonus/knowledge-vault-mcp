import json
import runpy
import subprocess
from pathlib import Path

import pytest

MODULE = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/ci/podman_compose_probe.py")
)


class Instance:
    def __init__(self):
        self.config = {
            "engine_id": "synthetic-engine",
            "project": "kv" + "a" * 24,
            "podman_socket": "unix:///synthetic/podman.sock",
            "app_image": "sha256:" + "b" * 64,
        }
        self.allocations = []

    def save(self):
        pass

    def engine_id(self):
        return self.config["engine_id"]

    def fresh_volume(self, image, destination):
        self.allocations.append((image, destination))
        return "synthetic-volume-" + str(len(self.allocations))


@pytest.mark.parametrize("returncode", [0, 1])
def test_probe_uses_sterile_controller_allocations_create_only_and_reviewed_cleanup(
    tmp_path, monkeypatch, capsys, returncode
):
    monkeypatch.setattr(
        MODULE["run_probe"].__globals__["shutil"], "which", lambda name: "/synthetic/docker"
    )
    instance = Instance()
    calls = []
    cleanup_calls = []

    def execute(argv, **kwargs):
        calls.append(argv)
        assert kwargs["env"]["DOCKER_HOST"] == instance.config["podman_socket"]
        assert kwargs["env"]["DOCKER_API_VERSION"] == "1.41"
        return subprocess.CompletedProcess(
            argv,
            returncode,
            "synthetic only",
            "external volume missing not found" if returncode else "",
        )

    def cleanup(root, runner_temp, images):
        cleanup_calls.append((root, runner_temp, images))
        return {"projects": 1, "containers": 2, "volumes": 2, "networks": 0, "images": 0}

    if returncode:
        with pytest.raises(MODULE["ProbeRefused"]):
            MODULE["run_probe"](instance, tmp_path, tmp_path.parent, cleanup, execute=execute)
    else:
        MODULE["run_probe"](instance, tmp_path, tmp_path.parent, cleanup, execute=execute)
    assert instance.allocations == [
        (MODULE["IMAGE"], "/var/lib/postgresql/data"),
        (instance.config["app_image"], "/run/kv-secrets"),
    ]
    assert calls[0][-4:] == ["volume", "inspect", "synthetic-volume-1", "synthetic-volume-2"]
    assert calls[1][-5:] == ["create", "--no-build", "--pull", "never", "db"]
    assert "up" not in calls[1] and "start" not in calls[1]
    assert cleanup_calls == [(tmp_path, tmp_path.parent, [])]
    spec = json.loads((tmp_path / "compose.json").read_text())
    assert spec["services"]["db"]["environment"] == {
        "POSTGRES_USER": "synthetic_probe",
        "POSTGRES_DB": "synthetic_probe",
        "POSTGRES_PASSWORD_FILE": "/run/kv-secrets/absent-synthetic-file",
    }
    assert spec["volumes"]["database"]["name"] == "synthetic-volume-1"
    assert "PODMAN_SYNTHETIC_COMPOSE_CREATE " in capsys.readouterr().out


@pytest.mark.parametrize(
    "stderr, expected",
    [
        ("external volume abc not found", "external_volume_not_found"),
        ("no such volume abc", "volume_lookup"),
        ("unrecognized arbitrary provider error", "provider_rejected"),
    ],
)
def test_error_classification_emits_only_fixed_enumeration(stderr, expected):
    assert MODULE["classification"](subprocess.CompletedProcess([], 1, "", stderr)) == expected


def test_partial_allocation_failure_still_uses_reviewed_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(
        MODULE["run_probe"].__globals__["shutil"], "which", lambda name: "/synthetic/docker"
    )
    instance = Instance()
    allocated = instance.fresh_volume

    def fail_second(image, destination):
        if instance.allocations:
            raise RuntimeError("synthetic lost allocation reply")
        return allocated(image, destination)

    monkeypatch.setattr(instance, "fresh_volume", fail_second)
    cleanups = []

    def cleanup(root, runner_temp, images):
        cleanups.append((root, runner_temp, images))
        return {"volumes": 1}

    with pytest.raises(RuntimeError, match="synthetic lost"):
        MODULE["run_probe"](instance, tmp_path, tmp_path.parent, cleanup)
    assert cleanups == [(tmp_path, tmp_path.parent, [])]


def test_non_synthetic_error_route_cannot_emit_stderr(capsys):
    result = subprocess.CompletedProcess([], 1, "", "must-not-be-relayed")
    with pytest.raises(MODULE["ProbeRefused"]):
        MODULE["diagnostic"]("ACTUAL_CONTROLLER", result)
    assert capsys.readouterr().out == ""
