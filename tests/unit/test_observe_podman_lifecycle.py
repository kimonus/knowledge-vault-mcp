import runpy
import signal
import subprocess
from pathlib import Path

import pytest

MODULE = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/ci/observe_podman_lifecycle.py")
)


def config(identifier="a" * 32, *, state="start-in-progress", phase="starting-writers"):
    return {"state": state, "operation": {"id": identifier, "kind": "start", "phase": phase}}


def test_snapshot_schedule_is_five_fifteen_fortyfive_seconds_and_bounded_per_operation():
    schedule = MODULE["Schedule"]()
    assert schedule.offer("/state", config(), 100) is None
    assert schedule.offer("/state", config(), 104) is None
    assert schedule.offer("/state", config(), 105)["scheduled_after_seconds"] == 5
    assert schedule.offer("/state", config(), 114) is None
    assert schedule.offer("/state", config(), 115)["scheduled_after_seconds"] == 15
    assert schedule.offer("/state", config(), 145)["scheduled_after_seconds"] == 45
    assert schedule.offer("/state", config(), 200) is None
    assert schedule.count == 3


def test_observer_never_snapshots_failed_stopped_or_other_phase_operations():
    schedule = MODULE["Schedule"]()
    for document in [
        config(state="start-failed"),
        config(phase="starting-database"),
        config(phase="complete"),
    ]:
        assert schedule.offer("/state", document, 0) is None
        assert schedule.offer("/state", document, 100) is None
    assert schedule.count == 0


def test_snapshot_limit_is_global_even_with_new_operations():
    schedule = MODULE["Schedule"]()
    for operation in range(5):
        document = config(f"{operation:032x}")
        schedule.offer("/state", document, 0)
        for timestamp in (5, 15, 45):
            schedule.offer("/state", document, timestamp)
    assert schedule.count == MODULE["MAX_SNAPSHOTS"]


class Process:
    def __init__(self, *, timeout=False):
        self.timeout = timeout
        self.pid = 12345
        self.waits = 0

    def wait(self, timeout=None):
        self.waits += 1
        if self.timeout:
            raise subprocess.TimeoutExpired("synthetic", timeout)
        return 0


@pytest.mark.parametrize("timeout", [False, True])
def test_wrapper_stops_owned_observer_and_child_before_returning(timeout):
    observer, child = Process(), Process(timeout=timeout)
    created = []
    stopped = []

    def popen(command, **kwargs):
        assert kwargs["start_new_session"] is True
        process = observer if not created else child
        created.append(process)
        return process

    result = MODULE["run_with_observer"](["synthetic-pytest"], popen=popen, stop=stopped.append)
    assert result == (124 if timeout else 0)
    assert stopped == [observer, child]


def test_failure_to_start_pytest_still_reaps_observer():
    observer = Process()
    calls, stopped = [], []

    def popen(command, **kwargs):
        if calls:
            raise OSError("synthetic executable unavailable")
        calls.append(command)
        return observer

    with pytest.raises(OSError):
        MODULE["run_with_observer"](["synthetic-pytest"], popen=popen, stop=stopped.append)
    assert stopped == [observer]


def test_process_signals_target_only_the_created_owned_group(monkeypatch):
    process = Process()
    process.poll = lambda: None
    signals = []
    monkeypatch.setattr(
        MODULE["stop_owned_group"].__globals__["os"],
        "killpg",
        lambda pid, sig: signals.append((pid, sig)),
    )
    MODULE["stop_owned_group"](process)
    assert signals == [(12345, signal.SIGTERM)]
    assert process.waits == 1


def test_unresponsive_observer_escalates_only_its_owned_group(monkeypatch):
    process = Process()
    process.poll = lambda: None
    signals = []

    def wait(timeout=None):
        process.waits += 1
        if process.waits == 1:
            raise subprocess.TimeoutExpired("synthetic-observer", timeout)
        return 0

    process.wait = wait
    monkeypatch.setattr(
        MODULE["stop_owned_group"].__globals__["os"],
        "killpg",
        lambda pid, sig: signals.append((pid, sig)),
    )
    MODULE["stop_owned_group"](process)
    assert signals == [(12345, signal.SIGTERM), (12345, signal.SIGKILL)]
    assert process.waits == 2


def test_already_exited_observer_is_reaped_without_signalling_a_stale_id(monkeypatch):
    process = Process()
    process.poll = lambda: 0
    signals = []
    monkeypatch.setattr(
        MODULE["stop_owned_group"].__globals__["os"],
        "killpg",
        lambda pid, sig: signals.append((pid, sig)),
    )
    MODULE["stop_owned_group"](process)
    assert signals == [] and process.waits == 1
