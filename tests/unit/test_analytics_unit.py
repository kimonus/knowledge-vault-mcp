import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from knowledge_vault.domain.models import CommitCounts
from knowledge_vault.observability.metrics import USAGE_EVENTS
from knowledge_vault.services.analytics import (
    AnalyticsService,
    client_families,
    client_names,
    operation_group,
)


def test_family_mapping_is_operator_controlled_and_bounded() -> None:
    assert client_families('{"device-1":"codex"}') == {"device-1": "codex"}
    for raw in ("[]", '{"device":"invented"}', '{"":"other"}', '{"device":4}'):
        with pytest.raises(ValueError):
            client_families(raw)
    assert client_names('{"principal":"device_1"}') == {"principal": "device_1"}
    for raw in (
        '{"a":"name with spaces"}',
        '{"a":"same","b":"same"}',
        '{"a":"kv_' + ("1" * 32) + '"}',
    ):
        with pytest.raises(ValueError):
            client_names(raw)
    assert operation_group("search_knowledge_page") == "read"
    assert operation_group("commit_knowledge_flush") == "write"
    assert operation_group("check_knowledge_assertions") == "write"
    assert operation_group("report_knowledge_usage") == "maintenance"
    assert operation_group("unrecognized") == "other"


async def test_accounting_failure_does_not_escape_or_log_error_message(caplog) -> None:
    @asynccontextmanager
    async def broken() -> AsyncIterator[None]:
        raise RuntimeError("synthetic-private-canary")
        yield

    class BrokenSessions:
        begin = staticmethod(broken)

        def __call__(self):
            return broken()

    service = AnalyticsService(BrokenSessions(), {})  # type: ignore[arg-type]
    failures = USAGE_EVENTS.labels(outcome="analytics_failure")._value.get()
    await service.record("search_knowledge", "device", "ok")
    assert await service.summary() is None
    await service.purge(90)
    await service.record_ingestion(uuid4(), CommitCounts(inserted=1), 90)
    assert USAGE_EVENTS.labels(outcome="analytics_failure")._value.get() == failures + 4
    security_failures = USAGE_EVENTS.labels(outcome="security_failure")._value.get()
    await service.record_security("forbidden")
    assert await service.purge_security(30) is False
    assert await service.purge(90) is False
    assert USAGE_EVENTS.labels(outcome="security_failure")._value.get() == security_failures + 2
    assert "synthetic-private-canary" not in caplog.text


async def test_admission_bound_records_dropped_events(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("knowledge_vault.services.analytics.time.monotonic", lambda: 10.0)
    service = AnalyticsService(None, {})  # type: ignore[arg-type]
    service._window = 10
    service._events_in_window = 100
    dropped = USAGE_EVENTS.labels(outcome="analytics_dropped")._value.get()
    await service.record("search_knowledge", "device", "ok")
    assert USAGE_EVENTS.labels(outcome="analytics_dropped")._value.get() == dropped + 1
    security_dropped = USAGE_EVENTS.labels(outcome="security_dropped")._value.get()
    await service.record_security("forbidden")
    await service.record_security("arbitrary-untrusted-category")
    assert USAGE_EVENTS.labels(outcome="security_dropped")._value.get() == security_dropped + 1


async def test_slow_accounting_times_out_without_escaping() -> None:
    @asynccontextmanager
    async def slow() -> AsyncIterator[None]:
        await asyncio.sleep(0.2)
        yield

    class SlowSessions:
        begin = staticmethod(slow)

    service = AnalyticsService(SlowSessions(), {}, write_timeout_seconds=0.01)  # type: ignore[arg-type]
    failures = USAGE_EVENTS.labels(outcome="analytics_failure")._value.get()
    await service.record("search_knowledge", "device", "ok")
    assert USAGE_EVENTS.labels(outcome="analytics_failure")._value.get() == failures + 1
