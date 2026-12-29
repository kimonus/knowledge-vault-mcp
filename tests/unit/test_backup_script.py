"""The bounded database wait of scripts/backup.sh, run against stub commands."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backup.sh"

# `sleep` and `date` share a fake clock, so the 30 second limit is tested without waiting.
STUBS = {
    "pg_isready": 'echo x >>"$STATE/probes"; n=$(wc -l <"$STATE/probes")\n'
    'echo "pg_isready: error: FAKE-SECRET" >&2\n'
    'code=$(sed -n "${n}p" "$STATE/codes"); exit "${code:-$(tail -n 1 "$STATE/codes")}"',
    "sleep": 'echo $(($(cat "$STATE/clock") + $1)) >"$STATE/clock"',
    "date": 'cat "$STATE/clock"',
    "pg_dump": 'echo pg_dump >>"$STATE/calls"',
    "restic": 'echo "restic $1" >>"$STATE/calls"; [ "$1" != snapshots ] || echo "[]"',
    "psql": 'echo x >>"$STATE/psql"; cat "$STATE/message" >&2; exit 2',
}


def run_backup(
    tmp_path: Path, codes: list[int], message: str = "Connection refused"
) -> tuple[subprocess.CompletedProcess[str], Path]:
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir()
    state.mkdir()
    for name, body in STUBS.items():
        stub = bin_dir / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    (state / "codes").write_text("".join(f"{code}\n" for code in codes))
    (state / "clock").write_text("1000\n")
    (state / "message").write_text(f'psql: error: "FAKE-SECRET" {message}\n')
    (state / "calls").touch()
    (state / "probes").touch()
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STATE": str(state),
        "TMPDIR": str(tmp_path),
        "DATABASE_URL": "postgresql://db.invalid:5432/vault",
        "RESTIC_REPOSITORY": str(tmp_path / "repository"),
        "RESTIC_PASSWORD_FILE": str(tmp_path / "password"),
    }
    result = subprocess.run(  # noqa: S603
        ["sh", str(SCRIPT)],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result, state


@pytest.mark.parametrize("codes", [[0], [2, 2, 2, 0], [1, 2, 0]])
def test_backup_waits_until_the_database_answers(tmp_path: Path, codes: list[int]) -> None:
    result, state = run_backup(tmp_path, codes)

    assert result.returncode == 0, result.stderr
    assert f"backup database attempts={len(codes)} ready=yes" in result.stderr
    assert (state / "calls").read_text().splitlines().count("pg_dump") == 1


def test_backup_gives_up_after_the_limit_without_dumping(tmp_path: Path) -> None:
    result, state = run_backup(tmp_path, [2])

    assert result.returncode == 2
    assert "backup stage=database status=failed exit_code=2" in result.stderr
    assert len((state / "probes").read_text().splitlines()) == 31
    assert (state / "calls").read_text() == ""
    assert "ready=no reason=connection_refused" in result.stderr
    assert "FAKE-SECRET" not in result.stdout + result.stderr


@pytest.mark.parametrize("code", [3, 127])
def test_backup_does_not_retry_what_time_cannot_fix(tmp_path: Path, code: int) -> None:
    result, state = run_backup(tmp_path, [code])

    assert result.returncode == code
    assert len((state / "probes").read_text().splitlines()) == 1
    assert (state / "calls").read_text() == ""
    assert not (state / "psql").exists()
    reason = "invalid_connection_settings" if code == 3 else "probe_failed"
    assert f"ready=no reason={reason}" in result.stderr
    assert "FAKE-SECRET" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("could not translate host name", "name_resolution"),
        ("timeout expired", "timeout"),
        ("No route to host", "network_unreachable"),
        ("Network is unreachable", "network_unreachable"),
        ("FATAL: the database system is starting up", "database_not_accepting"),
        ("something new", "other"),
    ],
)
def test_backup_logs_a_fixed_reason_and_no_client_message(
    tmp_path: Path, message: str, reason: str
) -> None:
    result, _ = run_backup(tmp_path, [2], message)

    assert result.returncode == 2
    assert f"ready=no reason={reason}" in result.stderr
    assert "FAKE-SECRET" not in result.stdout + result.stderr
