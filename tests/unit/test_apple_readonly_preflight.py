"""The read-only wrapper uses the existing fail-closed engine guards."""

import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def preflight():
    script = Path(__file__).resolve().parents[2] / "deploy/standalone/apple-preflight.py"
    module = runpy.run_path(str(script))
    return module["inspect"], module["inspect"].__globals__["boundary"]


def test_inspects_both_explicit_engines_without_enrollment(preflight):
    inspect, boundary = preflight
    observed = {"architecture": "arm64", "versions": {"server": "test"}}
    desktop, machine = Mock(), Mock()
    desktop.inspect.return_value = observed
    machine.inspect.return_value = observed
    boundary.update(
        host_guard=Mock(),
        DockerDesktop=Mock(return_value=desktop),
        PodmanMachine=Mock(return_value=machine),
    )
    result = inspect("test-machine", "test-connection")
    boundary["host_guard"].assert_called_once_with()
    boundary["DockerDesktop"].assert_called_once_with("desktop-linux")
    boundary["PodmanMachine"].assert_called_once_with("test-machine", "test-connection")
    assert result["physical_acceptance"] == "not-run"
    assert result["image_and_model_inputs"] == "not-checked"
    assert result["identity_binding"] == "not-enrolled"
    assert "binding" not in result["machine"]


def test_host_guard_failure_prevents_all_engine_access(preflight):
    inspect, boundary = preflight
    desktop = Mock()
    boundary.update(
        host_guard=Mock(side_effect=RuntimeError("private detail")), DockerDesktop=desktop
    )
    with pytest.raises(RuntimeError):
        inspect("test-machine", "test-connection")
    desktop.assert_not_called()


def test_cli_refusal_does_not_expose_exception_details(monkeypatch, capsys):
    script = Path(__file__).resolve().parents[2] / "deploy/standalone/apple-preflight.py"
    module = runpy.run_path(str(script))
    main = module["main"]
    monkeypatch.setitem(
        main.__globals__, "inspect", Mock(side_effect=RuntimeError("private detail"))
    )
    monkeypatch.setattr(sys, "argv", [str(script), "--machine", "m", "--connection", "c"])
    assert main() == 1
    output = capsys.readouterr()
    assert output.out == "Apple read-only preflight refused (RuntimeError)\n"
    assert "private detail" not in output.out + output.err
