"""Persistence, attribution and concurrent updates for content-free analytics."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from knowledge_vault.services.analytics import AnalyticsService
from knowledge_vault.watchdog import evaluate

pytestmark = pytest.mark.integration


async def test_concurrent_accounting_and_retention(integration_container) -> None:
    container = integration_container
    async with container.database.sessions.begin() as session:
        await session.execute(text("TRUNCATE usage_hourly"))
        await session.execute(text("TRUNCATE security_hourly"))
        await session.execute(text("TRUNCATE client_hourly"))
    service = AnalyticsService(
        container.database.sessions,
        {"device-a": "codex"},
        {"device-a": "workstation"},
        write_timeout_seconds=5,
    )
    await asyncio.gather(*(service.record("search_knowledge", "device-a", "ok") for _ in range(10)))
    restarted = AnalyticsService(container.database.sessions, {})
    summary = await restarted.summary()
    assert summary is not None
    assert summary["calls_by_family"] == {"codex": 10}
    assert summary["active_configured_clients"] == 1
    assert summary["clients"][0]["name"] == "workstation"
    assert summary["clients"][0]["calls"] == 10
    assert "device-a" not in str(summary)
    renamed_family = AnalyticsService(
        container.database.sessions, {"device-a": "automation"}, {"device-a": "workstation"}
    )
    await renamed_family.record("search_knowledge", "device-a", "ok")
    updated = await restarted.summary()
    assert updated is not None and updated["clients"][0]["family"] == "automation"
    trend = await service.usage_trend(1)
    assert trend is not None and trend[0]["mcp_calls"] == 11
    container.settings = container.settings.model_copy(
        update={"watchdog_retrieval_calls_24h_threshold": 10}
    )
    findings = [finding.code for finding in await evaluate(container)]
    assert "retrieval_volume_high" in findings
    assert "mcp_volume_high" not in findings
    container.settings = container.settings.model_copy(
        update={"watchdog_mcp_calls_24h_threshold": 10}
    )
    assert "mcp_volume_high" in [finding.code for finding in await evaluate(container)]
    await service.record("http:GET:/api/v1/statistics", "device-a", "error")
    container.settings = container.settings.model_copy(
        update={"watchdog_server_errors_24h_threshold": 1}
    )
    assert "server_errors_high" in [finding.code for finding in await evaluate(container)]
    await service.record_security("forbidden")
    assert (await service.security_summary())["forbidden"] == 1
    container.settings = container.settings.model_copy(
        update={"watchdog_security_denials_24h_threshold": 1}
    )
    assert "security_denials_high" in [finding.code for finding in await evaluate(container)]
    await service.record_security("deletion_success")
    container.settings = container.settings.model_copy(update={"watchdog_alert_deletions": True})
    assert "deletion_completed" in [finding.code for finding in await evaluate(container)]
    async with container.database.sessions.begin() as session:
        await session.execute(
            text("UPDATE usage_hourly SET hour = :old"),
            {"old": datetime.now(UTC) - timedelta(days=100)},
        )
        await session.execute(
            text("UPDATE client_hourly SET hour = :old"),
            {"old": datetime.now(UTC) - timedelta(days=100)},
        )
    await service.purge(90)
    assert "mcp_volume_high" not in [finding.code for finding in await evaluate(container)]
    async with container.database.sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM usage_hourly")) == 0
        assert await session.scalar(text("SELECT count(*) FROM client_hourly")) == 0
    async with container.database.sessions.begin() as session:
        await session.execute(
            text("UPDATE security_hourly SET hour = :old"),
            {"old": datetime.now(UTC) - timedelta(days=31)},
        )
    await service.purge_security(30)
    assert await service.security_summary() == {}
    assert "security_denials_high" not in [finding.code for finding in await evaluate(container)]
    assert "deletion_completed" not in [finding.code for finding in await evaluate(container)]


async def test_ingestion_accounting_replays_and_retry_after_failure(
    integration_container, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = integration_container
    async with container.database.sessions.begin() as session:
        await session.execute(text("TRUNCATE ingestion_hourly, ingestion_analytics_receipts"))
    batch = await container.ingestion.begin("test-user", "analytics-once", 1, 1)
    await container.ingestion.append(
        "test-user",
        batch.id,
        1,
        [{"content": "A synthetic analytics assertion.", "kind": "user_fact", "origin": "user"}],
    )
    record = container.analytics.record_ingestion

    async def skipped(*args, **kwargs) -> None:
        pass

    monkeypatch.setattr(container.analytics, "record_ingestion", skipped)
    first = await container.ingestion.commit("test-user", batch.id)
    monkeypatch.setattr(container.analytics, "record_ingestion", record)
    await asyncio.gather(*(container.ingestion.commit("test-user", batch.id) for _ in range(5)))
    async with container.database.sessions() as session:
        assert (
            await session.scalar(
                text("SELECT count FROM ingestion_hourly WHERE outcome = 'inserted'")
            )
            == 1
        )
        assert await session.scalar(text("SELECT count(*) FROM ingestion_analytics_receipts")) == 1
    summary = await container.analytics.summary()
    assert summary is not None
    assert summary["ingestion_by_outcome"]["inserted"]["24_hours"] == 1
    trend = await container.analytics.usage_trend(1)
    assert trend is not None
    assert any(day["ingestion"].get("inserted") == 1 for day in trend)
    assert first.counts.inserted == 1
    container.settings = container.settings.model_copy(
        update={"watchdog_ingestion_items_24h_threshold": 1}
    )
    findings = [finding.code for finding in await evaluate(container)]
    assert "ingestion_volume_high" in findings
    assert "mcp_volume_high" not in findings
    async with container.database.sessions.begin() as session:
        old = datetime.now(UTC) - timedelta(days=100)
        await session.execute(text("UPDATE ingestion_hourly SET hour = :old"), {"old": old})
        await session.execute(
            text("UPDATE ingestion_analytics_receipts SET recorded_at = :old"), {"old": old}
        )
        await session.execute(
            text("UPDATE flush_batches SET committed_at = :old WHERE id = :id"),
            {"old": old, "id": batch.id},
        )
    await container.analytics.purge(90)
    await container.ingestion.commit("test-user", batch.id)
    async with container.database.sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM ingestion_hourly")) == 0
        assert await session.scalar(text("SELECT count(*) FROM ingestion_analytics_receipts")) == 0


async def test_artifact_accounting_deduplicates_retries(integration_container) -> None:
    container = integration_container
    async with container.database.sessions.begin() as session:
        await session.execute(
            text("TRUNCATE artifact_ingestion_hourly, artifact_analytics_receipts")
        )
    first = await container.artifacts.begin("test-user", "artifact-a", "a.txt", "text/plain", 1)
    await container.artifacts.append("test-user", first.id, 1, "synthetic content canary")
    await container.artifacts.commit("test-user", first.id)
    await container.artifacts.commit("test-user", first.id)
    duplicate = await container.artifacts.begin("test-user", "artifact-b", "b.txt", "text/plain", 1)
    await container.artifacts.append("test-user", duplicate.id, 1, "synthetic content canary")
    await container.artifacts.commit("test-user", duplicate.id)
    await container.artifacts.commit("test-user", duplicate.id)
    async with container.database.sessions() as session:
        rows = (
            await session.execute(text("SELECT outcome, count FROM artifact_ingestion_hourly"))
        ).all()
        assert dict(rows) == {"stored": 1, "duplicate": 1}
        assert await session.scalar(text("SELECT count(*) FROM artifact_analytics_receipts")) == 2
    summary = await container.analytics.summary()
    assert summary is not None
    assert summary["artifact_ingestion_by_outcome"]["stored"]["24_hours"] == 1
    assert "synthetic content canary" not in str(summary)
    trend = await container.analytics.usage_trend(1)
    assert trend is not None and trend[0]["artifacts"] == {"stored": 1, "duplicate": 1}
