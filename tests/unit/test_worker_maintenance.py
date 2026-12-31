"""A failing maintenance step neither stops embedding nor its sibling steps (#237)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from knowledge_vault.config import Settings
from knowledge_vault.worker import main, runner
from knowledge_vault.worker.runner import run_worker_loop

STEPS = (
    ("ingestion", "expire_and_purge"),
    ("artifacts", "purge"),
    ("administration", "purge_confirmation_tokens"),
    ("maintenance", "purge"),
    ("analytics", "purge"),
    ("analytics", "purge_security"),
)


class CountingWorker:
    def __init__(self, stopping: asyncio.Event, passes: int) -> None:
        self.calls = 0
        self._stopping = stopping
        self._passes = passes

    async def process_once(self) -> int:
        self.calls += 1
        if self.calls == self._passes:
            self._stopping.set()
        return 0

    async def release_claims(self) -> int:
        return 0


async def failing_loop(*, interval: float, passes: int = 10) -> tuple[int, int]:
    stopping = asyncio.Event()
    worker = CountingWorker(stopping, passes)
    attempts = 0

    async def maintenance() -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("synthetic failure")

    await asyncio.wait_for(
        run_worker_loop(
            worker,  # type: ignore[arg-type]
            maintenance,
            stopping,
            poll_seconds=0.001,
            maintenance_interval_seconds=interval,
        ),
        timeout=5,
    )
    return attempts, worker.calls


async def test_failing_maintenance_does_not_stop_embedding(monkeypatch) -> None:
    monkeypatch.setattr(runner, "MAINTENANCE_RETRY_SECONDS", 60.0)
    assert await failing_loop(interval=300) == (1, 10)


async def test_failed_maintenance_is_retried_before_the_full_interval(monkeypatch) -> None:
    monkeypatch.setattr(runner, "MAINTENANCE_RETRY_SECONDS", 0.0)
    assert await failing_loop(interval=300) == (10, 10)


async def run_entrypoint_maintenance(monkeypatch, container) -> list[BaseException]:
    """Run the entrypoint's maintenance callable once and return what it raised."""
    raised: list[BaseException] = []

    async def run(worker, maintenance, stopping, **kwargs) -> None:
        try:
            await maintenance()
        except Exception as exc:
            raised.append(exc)

    settings = Settings(environment="test", embeddings_enabled=False, worker_metrics_port=0)
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "configure_logging", lambda *args, **kwargs: None)
    monkeypatch.setattr(main, "build_container", lambda *args, **kwargs: container)
    monkeypatch.setattr(main, "run_worker_loop", run)
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", lambda *args: None)
    await main._worker()
    return raised


def fake_container() -> SimpleNamespace:
    services: dict[str, dict[str, AsyncMock]] = {}
    for service, method in STEPS:
        services.setdefault(service, {})[method] = AsyncMock()
    return SimpleNamespace(
        database=SimpleNamespace(close=AsyncMock()),
        operations=SimpleNamespace(beat=AsyncMock()),
        **{name: SimpleNamespace(**methods) for name, methods in services.items()},
    )


async def test_every_step_runs_after_a_failure_and_no_heartbeat_is_recorded(monkeypatch) -> None:
    container = fake_container()
    container.ingestion.expire_and_purge.side_effect = RuntimeError("synthetic failure")

    raised = await run_entrypoint_maintenance(monkeypatch, container)

    assert [str(exc) for exc in raised] == ["synthetic failure"]
    for service, method in STEPS:
        getattr(getattr(container, service), method).assert_awaited_once()
    container.operations.beat.assert_not_awaited()


async def test_a_reported_analytics_purge_failure_withholds_the_heartbeat(monkeypatch) -> None:
    container = fake_container()
    container.analytics.purge.return_value = False

    raised = await run_entrypoint_maintenance(monkeypatch, container)

    assert len(raised) == 1
    container.analytics.purge_security.assert_awaited_once()
    container.operations.beat.assert_not_awaited()
