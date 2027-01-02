import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress

import structlog

from knowledge_vault.observability.logging import describe_exception
from knowledge_vault.worker.jobs import EmbeddingWorker

# The longest wait before failed maintenance is attempted again.
MAINTENANCE_RETRY_SECONDS = 60.0
# The longest one step may run. It shares the loop with the other steps and with embedding.
MAINTENANCE_STEP_SECONDS = 60.0
# A cancelled statement still waits for the database to answer; a second cancellation ends that.
MAINTENANCE_CANCEL_SECONDS = 10.0


async def run_bounded(step: Callable[[], Awaitable[object]]) -> object:
    """Cancel a step that outlives MAINTENANCE_STEP_SECONDS and raise TimeoutError."""
    async with (
        asyncio.timeout(MAINTENANCE_STEP_SECONDS + MAINTENANCE_CANCEL_SECONDS),
        asyncio.timeout(MAINTENANCE_STEP_SECONDS),
    ):
        return await step()


async def run_maintenance_steps(
    steps: Sequence[tuple[str, Callable[[], Awaitable[object]]]],
) -> None:
    """Run every step even when one fails, then raise the first failure.

    A step fails by raising, by running too long, or by returning False when it has already
    handled its own error.
    """
    logger = structlog.get_logger()
    failure: Exception | None = None
    for name, step in steps:
        try:
            if await run_bounded(step) is False:
                raise MaintenanceStepFailed(name)
        except Exception as exc:
            logger.error("maintenance_step_failed", operation=name, **describe_exception(exc))
            failure = failure or exc
    if failure is not None:
        raise failure


class MaintenanceStepFailed(RuntimeError):
    """A maintenance step reported failure without raising."""


async def run_worker_loop(
    worker: EmbeddingWorker | None,
    maintenance: Callable[[], Awaitable[None]],
    stopping: asyncio.Event,
    *,
    poll_seconds: float,
    maintenance_interval_seconds: float,
    schema_ready: Callable[[], Awaitable[bool]] | None = None,
) -> None:
    """Run periodic maintenance and, when enabled, embed queued assertions until stopped.

    A failing iteration is logged without content and retried after the poll interval, so a
    database restart does not terminate the worker. Maintenance fails on its own: embedding goes
    on, and maintenance is attempted again after at most MAINTENANCE_RETRY_SECONDS.
    """
    logger = structlog.get_logger()
    next_maintenance = 0.0
    try:
        while not stopping.is_set():
            processed = 0
            try:
                if schema_ready is None or await schema_ready():
                    if time.monotonic() >= next_maintenance:
                        delay = maintenance_interval_seconds
                        try:
                            await maintenance()
                        except Exception as exc:
                            delay = min(delay, MAINTENANCE_RETRY_SECONDS)
                            logger.error("worker_maintenance_failed", **describe_exception(exc))
                        next_maintenance = time.monotonic() + delay
                    if worker is not None:
                        processed = await worker.process_once()
            except Exception as exc:
                logger.error("worker_iteration_failed", **describe_exception(exc))
            if not processed:
                with suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), timeout=poll_seconds)
    finally:
        if worker is not None:
            try:
                # Schema may have changed while running; expired leases are the safe fallback.
                if schema_ready is None or await schema_ready():
                    released = await worker.release_claims()
                    logger.info("worker_shutdown", operation="release_claims", released=released)
            except Exception as exc:
                # The database may be the reason for the shutdown; leases expire on their own.
                logger.error("worker_shutdown_failed", **describe_exception(exc))
