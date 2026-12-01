import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
command_for_engine = runpy.run_path(str(ROOT / "scripts/ci/standalone_test_engine.py"))[
    "command_for_engine"
]
CONTROLLER = Path("/fixture/deploy/standalone/docker.py")


def test_docker_default_preserves_the_exact_existing_command():
    command = ("docker", "inspect", "fixture")
    assert command_for_engine(command, engine="docker", controller=CONTROLLER) == list(command)


def test_podman_native_cli_never_uses_a_remote_selector():
    assert command_for_engine(
        ("docker", "inspect", "fixture"), engine="podman", controller=CONTROLLER
    ) == ["podman", "--remote=false", "inspect", "fixture"]


@pytest.mark.parametrize("operation", ["init", "restore"])
def test_only_creation_selects_podman_and_persisted_operations_reuse_configuration(operation):
    command = ("python", CONTROLLER, "--state", "/state", operation)
    assert command_for_engine(command, engine="podman", controller=CONTROLLER)[-2:] == [
        "--engine",
        "podman",
    ]
    command = ("python", CONTROLLER, "--state", "/state", "recover")
    assert command_for_engine(command, engine="podman", controller=CONTROLLER) == [
        str(value) for value in command
    ]


def test_unknown_engine_is_refused():
    with pytest.raises(ValueError, match="Unsupported"):
        command_for_engine(("docker", "ps"), engine="other", controller=CONTROLLER)


def test_lifecycle_module_loads_outside_repository_import_path(tmp_path):
    result = subprocess.run(  # noqa: S603 - fixed isolated import regression, no engine calls
        [
            sys.executable,
            "-I",
            "-c",
            "import runpy,sys; runpy.run_path(sys.argv[1])",
            str(ROOT / "tests/integration/test_standalone_docker_lifecycle.py"),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
