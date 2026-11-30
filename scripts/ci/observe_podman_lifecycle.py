"""Run CI pytest with a bounded read-only observer; reap owned processes first."""

import contextlib
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import time
from pathlib import Path

MAX_SECONDS = 1800
DELAYS = (5, 15, 45)
MAX_SNAPSHOTS = 12


class Schedule:
    def __init__(self):
        self.operations = {}
        self.count = 0

    def offer(self, path, config, now):
        operation = config.get("operation", {})
        if not isinstance(operation, dict):
            return None
        kind, phase = operation.get("kind"), operation.get("phase")
        identifier = operation.get("id", "")
        if not isinstance(kind, str) or kind not in {
            "start",
            "recreate",
            "rotation",
            "upgrade",
            "init",
            "restore",
        }:
            return None
        state = config.get("state")
        if (
            phase != "starting-writers"
            or not isinstance(state, str)
            or state not in {kind + "-in-progress", "initializing"}
        ):
            return None
        if not isinstance(identifier, str) or re.fullmatch(r"[0-9a-f]{32}", identifier) is None:
            return None
        if self.count >= MAX_SNAPSHOTS:
            return None
        key = (str(path), identifier)
        if key not in self.operations and len(self.operations) >= 64:
            return None
        first, index = self.operations.setdefault(key, (now, 0))
        elapsed = now - first
        if index >= len(DELAYS) or elapsed < DELAYS[index]:
            return None
        self.operations[key] = (first, index + 1)
        self.count += 1
        return {
            "kind": kind,
            "phase": phase,
            "scheduled_after_seconds": DELAYS[index],
            "observed_after_seconds": int(elapsed),
            "snapshot": self.count,
            "operation_sequence": list(self.operations).index(key) + 1,
        }


def observe():
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise RuntimeError("Hosted test observer refused")
    base = Path(__file__).resolve().parent
    diagnostics = runpy.run_path(str(base / "podman_failure_diagnostics.py"))
    backend = runpy.run_path(str(base.parents[1] / "deploy/standalone/podman-engine.py"))
    temporary = Path(os.environ["RUNNER_TEMP"]).resolve()
    root = temporary / "standalone-podman-lifecycle"
    if root.resolve() != root.absolute():
        raise RuntimeError("Bounded test observer refused")
    stopping = False

    def stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    deadline = time.monotonic() + MAX_SECONDS + 10
    schedule = Schedule()
    failures = 0
    while not stopping and time.monotonic() < deadline and schedule.count < MAX_SNAPSHOTS:
        paths = list(root.glob("test_*/**/config.json"))
        if len(paths) > 32:
            raise RuntimeError("Bounded test observer refused")
        for path in paths:
            if stopping:
                break
            try:
                metadata = path.lstat()
                if (
                    path.resolve() != path
                    or not path.resolve().is_relative_to(root)
                    or metadata.st_uid != os.getuid()
                    or metadata.st_mode & 0o077
                    or metadata.st_size > 131072
                ):
                    continue
                config = json.loads(path.read_text())
                if not isinstance(config, dict):
                    continue
                event = schedule.offer(path, config, time.monotonic())
                if event is None:
                    continue
                identity = backend["podman_configuration"](diagnostics["backend_call"])
                event["fixtures"] = diagnostics["collect"](
                    root, temporary, identity["engine_id"], only_path=path
                )
                print("PODMAN_PASSIVE_DIAGNOSTICS " + json.dumps(event, sort_keys=True), flush=True)
            except Exception:
                # Never relay engine errors, fixture content or child stderr.
                print("PODMAN_PASSIVE_DIAGNOSTICS " + json.dumps({"status": "refused"}), flush=True)
                failures += 1
                if failures >= 3:
                    stopping = True
                    break
        if not stopping:
            time.sleep(1)


def stop_owned_group(process):
    """Only the fresh session/process group created by this wrapper is signalled."""
    if process.poll() is not None:
        process.wait()
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)


def run_with_observer(command, *, popen=subprocess.Popen, stop=stop_owned_group):
    observer = popen(
        [sys.executable, str(Path(__file__).resolve()), "--observe"],
        start_new_session=True,
        stderr=subprocess.DEVNULL,
    )
    child = None
    try:
        child = popen(command, start_new_session=True)
        try:
            result = child.wait(timeout=MAX_SECONDS)
        except subprocess.TimeoutExpired:
            result = 124
        return result
    finally:
        # No observer CLI/exec subprocess survives into the workflow cleanup step.
        stop(observer)
        if child is not None:
            stop(child)


def main():
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise RuntimeError("Hosted test observer refused")
    if sys.argv[1:] == ["--observe"]:
        observe()
        return 0
    if not sys.argv[1:] or sys.argv[1] != "--":
        raise RuntimeError("Explicit test command required")

    def interrupted(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    return run_with_observer(sys.argv[2:])


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception:
        print("PODMAN_PASSIVE_DIAGNOSTICS " + json.dumps({"status": "refused"}), flush=True)
        raise SystemExit(1) from None
