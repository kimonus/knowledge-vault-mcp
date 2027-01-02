"""A maintenance step blocked in PostgreSQL is abandoned without stopping the worker (#242)."""

import asyncio
from urllib.parse import urlsplit

import psycopg
import pytest
from sqlalchemy import text
from structlog.testing import capture_logs

from knowledge_vault.persistence.database import Database
from knowledge_vault.worker import main, runner

pytestmark = pytest.mark.integration

STEPS = {
    "staging_purge": ("ingestion", "expire_and_purge"),
    "artifact_purge": ("artifacts", "purge"),
    "confirmation_purge": ("administration", "purge_confirmation_tokens"),
    "retry_record_purge": ("maintenance", "purge"),
    "analytics_purge": ("analytics", "purge"),
    "security_purge": ("analytics", "purge_security"),
    "heartbeat": ("operations", "beat"),
}

STILL_BUSY = """
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND backend_type = 'client backend'
      AND state <> 'idle' AND pid <> ALL(%s)
"""


class OnePass:
    def __init__(self, stopping: asyncio.Event) -> None:
        self.calls = 0
        self._stopping = stopping

    async def process_once(self) -> int:
        self.calls += 1
        self._stopping.set()
        return 0

    async def release_claims(self) -> int:
        return 0


def record_completions(monkeypatch, container) -> set[str]:
    completed: set[str] = set()
    for name, (service, method) in STEPS.items():
        target = getattr(container, service)
        original = getattr(target, method)

        async def recording(*args, name=name, original=original):
            result = await original(*args)
            if result is not False:
                completed.add(name)
            return result

        monkeypatch.setattr(target, method, recording)
    return completed


async def still_busy(observer, holder) -> int:
    """Count sessions left inside a statement or transaction, allowing a moment to settle."""
    for _ in range(50):
        row = await (
            await observer.execute(
                STILL_BUSY, ([observer.info.backend_pid, holder.info.backend_pid],)
            )
        ).fetchone()
        assert row is not None
        if row[0] == 0:
            break
        await asyncio.sleep(0.02)
    return int(row[0])


@pytest.mark.parametrize(
    ("locked_step", "table"),
    [
        ("staging_purge", "flush_batches"),
        ("artifact_purge", "artifacts"),
        ("confirmation_purge", "confirmation_tokens"),
        ("retry_record_purge", "maintenance_events"),
        ("heartbeat", "operational_heartbeats"),
    ],
)
async def test_blocked_step_is_abandoned_and_leaves_nothing_open(
    integration_container, postgres_url, monkeypatch, locked_step, table
) -> None:
    c = integration_container
    monkeypatch.setattr(runner, "MAINTENANCE_STEP_SECONDS", 1.0, raising=False)
    completed = record_completions(monkeypatch, c)
    stopping = asyncio.Event()
    worker = OnePass(stopping)

    async def one_pass(_worker, maintenance, _stopping, **kwargs) -> None:
        await runner.run_worker_loop(
            worker,  # type: ignore[arg-type]
            maintenance,
            stopping,
            poll_seconds=0.001,
            maintenance_interval_seconds=300,
        )
        # Checked while the lock is still held and before the entrypoint disposes the pool.
        assert c.database.engine.pool.checkedout() == 0  # type: ignore[attr-defined]
        assert await still_busy(observer, holder) == 0

    monkeypatch.setattr(main, "get_settings", lambda: c.settings)
    monkeypatch.setattr(main, "configure_logging", lambda *args, **kwargs: None)
    monkeypatch.setattr(main, "build_container", lambda *args, **kwargs: c)
    monkeypatch.setattr(main, "run_worker_loop", one_pass)
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", lambda *args: None)
    monkeypatch.setattr(c.settings, "embeddings_enabled", False)
    monkeypatch.setattr(c.settings, "worker_metrics_port", 0)

    async with (
        await psycopg.AsyncConnection.connect(postgres_url, autocommit=True) as observer,
        await psycopg.AsyncConnection.connect(postgres_url) as holder,
    ):
        await observer.execute("DELETE FROM operational_heartbeats")
        await holder.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        with capture_logs() as logs:
            await asyncio.wait_for(main._worker(), timeout=30)
        await holder.rollback()
        beats = await (
            await observer.execute("SELECT count(*) FROM operational_heartbeats")
        ).fetchone()

    assert worker.calls == 1
    assert completed == set(STEPS) - {locked_step, "heartbeat"}
    assert beats == (0,)
    failed = [entry for entry in logs if entry["event"] == "worker_maintenance_failed"]
    assert [entry["error_type"] for entry in failed] == ["builtins.TimeoutError"]
    if locked_step != "heartbeat":
        steps = [entry for entry in logs if entry["event"] == "maintenance_step_failed"]
        assert [(entry["operation"], entry["error_type"]) for entry in steps] == [
            (locked_step, "builtins.TimeoutError")
        ]


async def test_step_ends_when_the_database_stops_answering(postgres_url, monkeypatch) -> None:
    """A cancelled statement waits for the server's answer, which may never come."""
    monkeypatch.setattr(runner, "MAINTENANCE_STEP_SECONDS", 1.0)
    monkeypatch.setattr(runner, "MAINTENANCE_CANCEL_SECONDS", 1.0, raising=False)
    target = urlsplit(postgres_url)
    silent = False
    connections: list[asyncio.Task[object]] = []

    async def forward(reader, writer) -> None:
        while data := await reader.read(65536):
            if not silent:
                writer.write(data)
        writer.close()

    async def relay(reader, writer) -> None:
        task = asyncio.current_task()
        assert task is not None
        connections.append(task)
        upstream_reader, upstream_writer = await asyncio.open_connection(
            target.hostname, target.port
        )
        await asyncio.gather(forward(reader, upstream_writer), forward(upstream_reader, writer))

    proxy = await asyncio.start_server(relay, "127.0.0.1", 0)
    port = proxy.sockets[0].getsockname()[1]
    database = Database(
        postgres_url.replace(f"@{target.hostname}:{target.port}", f"@127.0.0.1:{port}")
    )
    later_steps: list[str] = []

    async def unanswered() -> None:
        nonlocal silent
        async with database.sessions.begin() as session:
            await session.execute(text("SELECT 1"))
            silent = True
            await session.execute(text("SELECT 1"))

    async def later() -> None:
        later_steps.append("ran")

    steps = (("unanswered", unanswered), ("later", later))
    running = asyncio.create_task(runner.run_maintenance_steps(steps))
    try:
        done, _ = await asyncio.wait({running}, timeout=15)
        assert done, "the step is still waiting for an answer"
        assert isinstance(running.exception(), TimeoutError)
        assert later_steps == ["ran"]
        assert database.engine.pool.checkedout() == 0  # type: ignore[attr-defined]
    finally:
        running.cancel()
        for task in connections:
            task.cancel()
        await asyncio.gather(running, *connections, return_exceptions=True)
        proxy.close()
        await database.close()
