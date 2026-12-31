"""Best-effort, content-free MCP accounting. The database is the sole durable store."""

import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from knowledge_vault.domain.models import CommitCounts
from knowledge_vault.domain.secrets import detect_secret
from knowledge_vault.observability.logging import describe_exception
from knowledge_vault.observability.metrics import USAGE_EVENTS

FAMILIES = frozenset({"chatgpt", "codex", "copilot", "dashboard", "automation", "other", "unknown"})
SECURITY_CATEGORIES = frozenset(
    {
        "unauthorized",
        "forbidden",
        "rate_limited",
        "oversized",
        "sensitive_attempt",
        "sensitive_success",
        "deletion_attempt",
        "deletion_success",
        "invalid_host",
        "invalid_origin",
        "authenticated",
        "missing_credentials",
        "invalid_credentials",
        "secret_rejection",
    }
)
MAINTENANCE_OPERATIONS = frozenset(
    {
        "update_knowledge_metadata",
        "create_knowledge_context",
        "link_knowledge",
        "add_knowledge_topic_alias",
        "review_knowledge",
        "find_knowledge_curation_candidates",
        "report_knowledge_usage",
    }
)
WRITE_OPERATIONS = frozenset(
    {
        "check_knowledge_assertions",
        "begin_knowledge_flush",
        "append_knowledge",
        "commit_knowledge_flush",
        "abort_knowledge_flush",
        "begin_knowledge_artifact",
        "append_knowledge_artifact",
        "commit_knowledge_artifact",
        "correct_knowledge",
    }
)


def operation_group(operation: str) -> str:
    if operation.startswith("http:"):
        parts = operation.split(":", 2)
        if len(parts) != 3 or parts[2] == "{unmatched}":
            return "other"
        if len(parts) == 3 and (
            parts[1] in {"GET", "HEAD"}
            or parts[2] in {"/api/v1/search", "/api/v1/candidates/check"}
        ):
            return "read"
        if parts[1] in {"POST", "PUT", "PATCH", "DELETE"}:
            return "write"
        return "other"
    if operation in MAINTENANCE_OPERATIONS:
        return "maintenance"
    if operation in WRITE_OPERATIONS:
        return "write"
    if operation.startswith(("get_", "list_", "search", "fetch", "check_", "resolve_")):
        return "read"
    return "other"


def client_families(raw: str) -> dict[str, str]:
    """Parse an operator-controlled principal map, never client-supplied headers."""
    value = json.loads(raw)
    if not isinstance(value, dict) or len(value) > 256:
        raise ValueError("analytics client families must be an object with at most 256 entries")
    if any(
        not isinstance(key, str)
        or not 1 <= len(key) <= 128
        or not isinstance(family, str)
        or family not in FAMILIES
        for key, family in value.items()
    ):
        raise ValueError("invalid analytics client family mapping")
    return value


def client_names(raw: str) -> dict[str, str]:
    """Use explicit operator aliases; neither principals nor headers become client names."""
    value = json.loads(raw)
    if not isinstance(value, dict) or len(value) > 256:
        raise ValueError("analytics client names must be an object with at most 256 entries")
    if any(
        not isinstance(key, str)
        or not 1 <= len(key) <= 128
        or not isinstance(name, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name) is None
        or detect_secret(name) is not None
        for key, name in value.items()
    ) or len(set(value.values())) != len(value):
        raise ValueError("invalid or duplicate analytics client names")
    return value


class AnalyticsService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        families: dict[str, str],
        names: dict[str, str] | None = None,
        *,
        write_timeout_seconds: float = 1.0,
    ) -> None:
        self._sessions = sessions
        self._families = families
        self._names = names or {}
        self._write_timeout_seconds = write_timeout_seconds
        self._window = 0
        self._events_in_window = 0
        self._slots = asyncio.Semaphore(8)

    async def record(self, operation: str, principal: str, outcome: str) -> None:
        """Record one completed tool dispatch; failure never changes the tool result."""
        window = int(time.monotonic())
        if window != self._window:
            self._window = window
            self._events_in_window = 0
        if self._events_in_window >= 100:
            USAGE_EVENTS.labels(outcome="analytics_dropped").inc()
            return
        self._events_in_window += 1
        try:
            now = datetime.now(UTC)
            async with (
                asyncio.timeout(self._write_timeout_seconds),
                self._slots,
                self._sessions.begin() as session,
            ):
                await session.execute(
                    text("""
                        INSERT INTO usage_hourly (hour, operation, family, outcome, count)
                        VALUES (:hour, :operation, :family, :outcome, 1)
                        ON CONFLICT (hour, operation, family, outcome)
                        DO UPDATE SET count = usage_hourly.count + 1
                    """),
                    {
                        "hour": now.replace(minute=0, second=0, microsecond=0),
                        "operation": operation,
                        "family": self._families.get(principal, "unknown"),
                        "outcome": outcome,
                    },
                )
                client = self._names.get(principal)
                if client is not None:
                    await session.execute(
                        text("""
                            INSERT INTO client_hourly
                              (hour, client, family, count, last_activity_at)
                            VALUES (:hour, :client, :family, 1, :now)
                            ON CONFLICT (hour, client) DO UPDATE SET
                              count = client_hourly.count + 1,
                              family = CASE
                                WHEN EXCLUDED.last_activity_at >= client_hourly.last_activity_at
                                THEN EXCLUDED.family ELSE client_hourly.family END,
                              last_activity_at = GREATEST(
                                client_hourly.last_activity_at, EXCLUDED.last_activity_at)
                        """),
                        {
                            "hour": now.replace(minute=0, second=0, microsecond=0),
                            "client": client,
                            "family": self._families.get(principal, "unknown"),
                            "now": now,
                        },
                    )
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="analytics_failure").inc()
            structlog.get_logger().warning("analytics_failed", **describe_exception(exc))

    async def purge(self, retention_days: int) -> bool:
        """Delete expired counters; False reports a failure that was only logged."""
        try:
            async with asyncio.timeout(1), self._sessions.begin() as session:
                await session.execute(
                    text("""
                        DELETE FROM usage_hourly WHERE ctid IN
                          (SELECT ctid FROM usage_hourly WHERE hour < :cutoff LIMIT 10000)
                    """),
                    {"cutoff": datetime.now(UTC) - timedelta(days=retention_days)},
                )
                await session.execute(
                    text("""
                        DELETE FROM ingestion_hourly WHERE ctid IN
                          (SELECT ctid FROM ingestion_hourly WHERE hour < :cutoff LIMIT 10000)
                    """),
                    {"cutoff": datetime.now(UTC) - timedelta(days=retention_days)},
                )
                await session.execute(
                    text("""
                        DELETE FROM client_hourly WHERE ctid IN
                          (SELECT ctid FROM client_hourly WHERE hour < :cutoff LIMIT 10000)
                    """),
                    {"cutoff": datetime.now(UTC) - timedelta(days=retention_days)},
                )
                await session.execute(
                    text("""
                        DELETE FROM ingestion_analytics_receipts WHERE ctid IN
                          (SELECT ctid FROM ingestion_analytics_receipts
                           WHERE recorded_at < :cutoff LIMIT 10000)
                    """),
                    {"cutoff": datetime.now(UTC) - timedelta(days=retention_days)},
                )
                await session.execute(
                    text("""
                        DELETE FROM artifact_ingestion_hourly WHERE ctid IN
                          (SELECT ctid FROM artifact_ingestion_hourly
                           WHERE hour < :cutoff LIMIT 10000)
                    """),
                    {"cutoff": datetime.now(UTC) - timedelta(days=retention_days)},
                )
                await session.execute(
                    text("""
                        DELETE FROM artifact_analytics_receipts WHERE ctid IN
                          (SELECT ctid FROM artifact_analytics_receipts
                           WHERE recorded_at < :cutoff LIMIT 10000)
                    """),
                    {"cutoff": datetime.now(UTC) - timedelta(days=retention_days)},
                )
            return True
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="analytics_failure").inc()
            structlog.get_logger().warning("analytics_purge_failed", **describe_exception(exc))
            return False

    async def record_ingestion(
        self, batch_id: UUID, counts: CommitCounts, retention_days: int, secret_rejections: int = 0
    ) -> None:
        """Record each committed batch once, without affecting its committed result."""
        try:
            async with (
                asyncio.timeout(self._write_timeout_seconds),
                self._slots,
                self._sessions.begin() as session,
            ):
                committed_at = await session.scalar(
                    text("""
                        INSERT INTO ingestion_analytics_receipts (batch_id, recorded_at)
                        SELECT id, committed_at FROM flush_batches
                        WHERE id = :batch_id AND committed_at >= :cutoff
                        ON CONFLICT (batch_id) DO NOTHING RETURNING recorded_at
                    """),
                    {
                        "batch_id": batch_id,
                        "cutoff": datetime.now(UTC) - timedelta(days=retention_days),
                    },
                )
                if committed_at is None:
                    return
                for outcome in (
                    "inserted",
                    "confirmed_existing",
                    "enriched_updated",
                    "superseded",
                    "rejected",
                ):
                    count = getattr(counts, outcome)
                    if count:
                        await session.execute(
                            text("""
                                INSERT INTO ingestion_hourly (hour, outcome, count)
                                VALUES (:hour, :outcome, :count)
                                ON CONFLICT (hour, outcome) DO UPDATE
                                  SET count = ingestion_hourly.count + EXCLUDED.count
                            """),
                            {
                                "hour": committed_at.replace(minute=0, second=0, microsecond=0),
                                "outcome": outcome,
                                "count": count,
                            },
                        )
                if secret_rejections:
                    await session.execute(
                        text("""
                            INSERT INTO security_hourly (hour, category, count)
                            VALUES (:hour, 'secret_rejection', :count)
                            ON CONFLICT (hour, category) DO UPDATE
                              SET count = security_hourly.count + EXCLUDED.count
                        """),
                        {
                            "hour": committed_at.replace(minute=0, second=0, microsecond=0),
                            "count": secret_rejections,
                        },
                    )
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="analytics_failure").inc()
            structlog.get_logger().warning("ingestion_accounting_failed", **describe_exception(exc))

    async def record_artifact(self, artifact_id: UUID, retention_days: int) -> None:
        """Count committed uploads once without retaining content, names or content hashes."""
        try:
            async with (
                asyncio.timeout(self._write_timeout_seconds),
                self._slots,
                self._sessions.begin() as session,
            ):
                receipt = (
                    await session.execute(
                        text("""
                            INSERT INTO artifact_analytics_receipts (artifact_id, recorded_at)
                            SELECT id, updated_at FROM artifacts
                            WHERE id = :id AND state IN ('stored','duplicate')
                              AND updated_at >= :cutoff
                            ON CONFLICT (artifact_id) DO NOTHING RETURNING recorded_at
                        """),
                        {
                            "id": artifact_id,
                            "cutoff": datetime.now(UTC) - timedelta(days=retention_days),
                        },
                    )
                ).scalar_one_or_none()
                if receipt is None:
                    return
                outcome = await session.scalar(
                    text("SELECT state FROM artifacts WHERE id = :id"), {"id": artifact_id}
                )
                if outcome not in {"stored", "duplicate"}:
                    raise RuntimeError("artifact state changed during accounting")
                await session.execute(
                    text("""
                        INSERT INTO artifact_ingestion_hourly (hour, outcome, count)
                        VALUES (:hour, :outcome, 1)
                        ON CONFLICT (hour, outcome) DO UPDATE
                          SET count = artifact_ingestion_hourly.count + 1
                    """),
                    {
                        "hour": receipt.replace(minute=0, second=0, microsecond=0),
                        "outcome": outcome,
                    },
                )
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="analytics_failure").inc()
            structlog.get_logger().warning("artifact_accounting_failed", **describe_exception(exc))

    async def record_security(self, category: str) -> None:
        """Record fixed security signals, subject to the same bounded admission as usage."""
        if category not in SECURITY_CATEGORIES:
            return
        window = int(time.monotonic())
        if window != self._window:
            self._window = window
            self._events_in_window = 0
        if self._events_in_window >= 100:
            USAGE_EVENTS.labels(outcome="security_dropped").inc()
            return
        self._events_in_window += 1
        try:
            async with (
                asyncio.timeout(self._write_timeout_seconds),
                self._slots,
                self._sessions.begin() as session,
            ):
                await session.execute(
                    text("""
                        INSERT INTO security_hourly (hour, category, count)
                        VALUES (:hour, :category, 1)
                        ON CONFLICT (hour, category)
                        DO UPDATE SET count = security_hourly.count + 1
                    """),
                    {
                        "hour": datetime.now(UTC).replace(minute=0, second=0, microsecond=0),
                        "category": category,
                    },
                )
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="security_failure").inc()
            structlog.get_logger().warning("security_accounting_failed", **describe_exception(exc))

    async def purge_security(self, retention_days: int) -> bool:
        """Delete expired counters; False reports a failure that was only logged."""
        try:
            async with asyncio.timeout(1), self._sessions.begin() as session:
                await session.execute(
                    text("""
                        DELETE FROM security_hourly WHERE ctid IN
                          (SELECT ctid FROM security_hourly WHERE hour < :cutoff LIMIT 10000)
                    """),
                    {"cutoff": datetime.now(UTC) - timedelta(days=retention_days)},
                )
            return True
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="security_failure").inc()
            structlog.get_logger().warning("security_purge_failed", **describe_exception(exc))
            return False

    async def security_summary(self, days: int = 1) -> dict[str, int]:
        """Admin-only caller supplies authorization; return fixed categories."""
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        async with asyncio.timeout(1), self._sessions() as session:
            rows = (
                await session.execute(
                    text("""
                        SELECT category, sum(count) AS count FROM security_hourly
                        WHERE hour >= :cutoff AND hour <= :now GROUP BY category
                    """),
                    {
                        "now": now,
                        "cutoff": now - timedelta(hours=days * 24 - 1),
                    },
                )
            ).all()
        return {row[0]: int(row[1]) for row in rows}

    async def security_trend(self, days: int) -> list[dict[str, object]]:
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        async with asyncio.timeout(1), self._sessions() as session:
            rows = (
                await session.execute(
                    text("""
                        SELECT (hour AT TIME ZONE 'UTC')::date AS day, category, sum(count)
                        FROM security_hourly WHERE hour >= :cutoff AND hour <= :now
                        GROUP BY day, category ORDER BY day DESC, category LIMIT 434
                    """),
                    {"now": now, "cutoff": now - timedelta(hours=days * 24 - 1)},
                )
            ).all()
        return [
            {"date": row[0].isoformat(), "category": row[1], "count": int(row[2])} for row in rows
        ]

    async def usage_trend(self, days: int) -> list[dict[str, object]] | None:
        """UTC daily buckets, bounded to 90 days; missing days are not asserted to be zero."""
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        parameters = {"now": now, "cutoff": now - timedelta(hours=days * 24 - 1)}
        try:
            async with asyncio.timeout(1), self._sessions() as session:
                rows = (
                    await session.execute(
                        text("""
                            SELECT (hour AT TIME ZONE 'UTC')::date AS day,
                              sum(count) FILTER (WHERE operation NOT LIKE 'http:%') AS mcp,
                              sum(count) FILTER (WHERE operation LIKE 'http:%') AS http,
                              sum(count) FILTER (WHERE operation IN ('search', 'search_knowledge'))
                                AS searches,
                              sum(count) FILTER (WHERE operation = 'search_knowledge_page') AS pages
                            FROM usage_hourly WHERE hour >= :cutoff AND hour <= :now
                            GROUP BY day ORDER BY day DESC LIMIT 91
                        """),
                        parameters,
                    )
                ).all()
                outcomes = (
                    await session.execute(
                        text("""
                            SELECT (hour AT TIME ZONE 'UTC')::date AS day, outcome, sum(count)
                            FROM ingestion_hourly WHERE hour >= :cutoff AND hour <= :now
                            GROUP BY day, outcome ORDER BY day DESC, outcome LIMIT 455
                        """),
                        parameters,
                    )
                ).all()
                artifacts = (
                    await session.execute(
                        text("""
                            SELECT (hour AT TIME ZONE 'UTC')::date AS day, outcome, sum(count)
                            FROM artifact_ingestion_hourly WHERE hour >= :cutoff AND hour <= :now
                            GROUP BY day, outcome ORDER BY day DESC, outcome LIMIT 182
                        """),
                        parameters,
                    )
                ).all()
            by_day: dict[str, dict[str, object]] = {}
            for day, mcp, http, searches, pages in rows:
                date = day.isoformat()
                by_day[date] = {
                    "date": date,
                    "mcp_calls": int(mcp) if mcp is not None else None,
                    "http_requests": int(http) if http is not None else None,
                    "mcp_search_attempts": int(searches) if searches is not None else None,
                    "mcp_search_page_attempts": int(pages) if pages is not None else None,
                    "ingestion": {},
                    "artifacts": {},
                }
            for day, outcome, count in outcomes:
                date = day.isoformat()
                bucket = by_day.setdefault(
                    date,
                    {
                        "date": date,
                        "mcp_calls": None,
                        "http_requests": None,
                        "mcp_search_attempts": None,
                        "mcp_search_page_attempts": None,
                        "ingestion": {},
                        "artifacts": {},
                    },
                )
                ingestion = bucket["ingestion"]
                if isinstance(ingestion, dict):
                    ingestion[outcome] = int(count)
            for day, outcome, count in artifacts:
                date = day.isoformat()
                bucket = by_day.setdefault(
                    date,
                    {
                        "date": date,
                        "mcp_calls": None,
                        "http_requests": None,
                        "mcp_search_attempts": None,
                        "mcp_search_page_attempts": None,
                        "ingestion": {},
                        "artifacts": {},
                    },
                )
                artifact_counts = bucket["artifacts"]
                if isinstance(artifact_counts, dict):
                    artifact_counts[outcome] = int(count)
            return [by_day[key] for key in sorted(by_day, reverse=True)]
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="analytics_failure").inc()
            structlog.get_logger().warning("analytics_trend_failed", **describe_exception(exc))
            return None

    async def summary(self) -> dict[str, object] | None:
        """Return bounded family counts; absence cannot prove instrumentation was active."""
        try:
            async with asyncio.timeout(1), self._sessions() as session:
                now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
                installed_at = await session.scalar(
                    text("SELECT installed_at FROM observability_installation WHERE id = 1")
                )
                if installed_at is None:
                    raise RuntimeError("observability installation marker unavailable")
                rows = (
                    await session.execute(
                        text("""
                            SELECT family, sum(count) AS calls
                            FROM usage_hourly WHERE hour >= :cutoff AND hour <= :now
                            GROUP BY family ORDER BY family
                        """),
                        {
                            "cutoff": now - timedelta(hours=23),
                            "now": now,
                        },
                    )
                ).all()
                operations = (
                    await session.execute(
                        text("""
                            SELECT operation, sum(count) AS calls
                            FROM usage_hourly WHERE hour >= :cutoff AND hour <= :now
                              AND operation NOT IN ('forget_knowledge', 'get_security_summary',
                                                    'attach_reviewed_temporal_evidence')
                              AND operation NOT LIKE 'http:%:/api/v1/forget/%'
                              AND operation NOT LIKE 'http:%:/api/v1/security/%'
                            GROUP BY operation ORDER BY calls DESC, operation LIMIT 100
                        """),
                        {"cutoff": now - timedelta(hours=23), "now": now},
                    )
                ).all()
                outcome_rows = (
                    await session.execute(
                        text("""
                            SELECT CASE WHEN operation LIKE 'http:%' THEN 'http' ELSE 'mcp' END
                              AS protocol, outcome, sum(count) AS calls
                            FROM usage_hourly WHERE hour >= :cutoff AND hour <= :now
                            GROUP BY protocol, outcome ORDER BY protocol, outcome
                        """),
                        {"cutoff": now - timedelta(hours=23), "now": now},
                    )
                ).all()
                windows = (
                    await session.execute(
                        text("""
                            SELECT
                              coalesce(sum(count) FILTER
                                (WHERE hour >= :day AND operation NOT LIKE 'http:%'), 0) AS day,
                              coalesce(sum(count) FILTER
                                (WHERE hour >= :week AND operation NOT LIKE 'http:%'), 0) AS week,
                              coalesce(sum(count) FILTER
                                (WHERE hour >= :month AND operation NOT LIKE 'http:%'), 0) AS month,
                              coalesce(sum(count) FILTER
                                (WHERE operation NOT LIKE 'http:%'), 0) AS quarter,
                              coalesce(sum(count) FILTER
                                (WHERE hour >= :day AND operation LIKE 'http:%'), 0) AS http_day,
                              coalesce(sum(count) FILTER
                                (WHERE hour >= :week AND operation LIKE 'http:%'), 0) AS http_week,
                              coalesce(sum(count) FILTER
                                (WHERE hour >= :month AND operation LIKE 'http:%'), 0)
                                AS http_month,
                              coalesce(sum(count) FILTER
                                (WHERE operation LIKE 'http:%'), 0) AS http_quarter
                            FROM usage_hourly WHERE hour >= :quarter AND hour <= :now
                        """),
                        {
                            "now": now,
                            "day": now - timedelta(hours=23),
                            "week": now - timedelta(hours=167),
                            "month": now - timedelta(hours=719),
                            "quarter": now - timedelta(hours=2159),
                        },
                    )
                ).one()
                ingestion = (
                    await session.execute(
                        text("""
                            SELECT outcome,
                              coalesce(sum(count) FILTER (WHERE hour >= :day), 0) AS day,
                              coalesce(sum(count) FILTER (WHERE hour >= :week), 0) AS week,
                              coalesce(sum(count) FILTER (WHERE hour >= :month), 0) AS month,
                              coalesce(sum(count), 0) AS quarter
                            FROM ingestion_hourly WHERE hour >= :quarter AND hour <= :now
                            GROUP BY outcome ORDER BY outcome
                        """),
                        {
                            "now": now,
                            "day": now - timedelta(hours=23),
                            "week": now - timedelta(hours=167),
                            "month": now - timedelta(hours=719),
                            "quarter": now - timedelta(hours=2159),
                        },
                    )
                ).all()
                artifact_outcomes = (
                    await session.execute(
                        text("""
                            SELECT outcome,
                              coalesce(sum(count) FILTER (WHERE hour >= :day), 0) AS day,
                              coalesce(sum(count) FILTER (WHERE hour >= :week), 0) AS week,
                              coalesce(sum(count) FILTER (WHERE hour >= :month), 0) AS month,
                              coalesce(sum(count), 0) AS quarter
                            FROM artifact_ingestion_hourly
                            WHERE hour >= :quarter AND hour <= :now GROUP BY outcome
                        """),
                        {
                            "now": now,
                            "day": now - timedelta(hours=23),
                            "week": now - timedelta(hours=167),
                            "month": now - timedelta(hours=719),
                            "quarter": now - timedelta(hours=2159),
                        },
                    )
                ).all()
                clients = (
                    await session.execute(
                        text("""
                            SELECT client, sum(count) AS calls, max(last_activity_at) AS last_seen,
                              (array_agg(family ORDER BY last_activity_at DESC))[1] AS family
                            FROM client_hourly WHERE hour >= :cutoff AND hour <= :now
                            GROUP BY client ORDER BY calls DESC, client LIMIT 100
                        """),
                        {"cutoff": now - timedelta(hours=23), "now": now},
                    )
                ).all()
                active_clients = await session.scalar(
                    text("""
                        SELECT count(DISTINCT client) FROM client_hourly
                        WHERE hour >= :cutoff AND hour <= :now
                    """),
                    {"cutoff": now - timedelta(hours=23), "now": now},
                )
            return {
                "window": "current_and_previous_23_utc_hours",
                "coverage": "best_effort_authenticated_http_mcp_and_committed_ingestion",
                "completeness": "unknown",
                "schema_installed_at": installed_at.isoformat(),
                "calls_by_family": {row.family: int(row.calls) for row in rows},
                "calls_by_operation": {row.operation: int(row.calls) for row in operations},
                "calls_by_outcome": {
                    protocol: {
                        row.outcome: int(row.calls)
                        for row in outcome_rows
                        if row.protocol == protocol
                    }
                    for protocol in ("http", "mcp")
                },
                "calls_by_group": {
                    group: sum(
                        int(row.calls)
                        for row in operations
                        if operation_group(row.operation) == group
                    )
                    for group in ("read", "write", "maintenance", "other")
                },
                "calls_by_period": {
                    "24_hours": int(windows.day),
                    "7_days": int(windows.week),
                    "30_days": int(windows.month),
                    "90_days": int(windows.quarter),
                },
                "http_requests_by_period": {
                    "24_hours": int(windows.http_day),
                    "7_days": int(windows.http_week),
                    "30_days": int(windows.http_month),
                    "90_days": int(windows.http_quarter),
                },
                "ingestion_by_outcome": {
                    row.outcome: {
                        "24_hours": int(row.day),
                        "7_days": int(row.week),
                        "30_days": int(row.month),
                        "90_days": int(row.quarter),
                    }
                    for row in ingestion
                },
                "artifact_ingestion_by_outcome": {
                    row.outcome: {
                        "24_hours": int(row.day),
                        "7_days": int(row.week),
                        "30_days": int(row.month),
                        "90_days": int(row.quarter),
                    }
                    for row in artifact_outcomes
                },
                "active_configured_clients": int(active_clients or 0),
                "clients": [
                    {
                        "name": row.client,
                        "family": row.family,
                        "calls": int(row.calls),
                        "last_activity_at": row.last_seen.isoformat(),
                    }
                    for row in clients
                ],
            }
        except Exception as exc:
            USAGE_EVENTS.labels(outcome="analytics_failure").inc()
            structlog.get_logger().warning("analytics_summary_failed", **describe_exception(exc))
            return None
