"""Periodic health evaluation for deployments without a monitoring stack.

The watchdog reads only content-free operational state (heartbeats and job counters), exits
non-zero while something is wrong so a failed Job is visible in the cluster, and can post a short
notification to an operator-supplied webhook when the set of problems changes.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
import structlog

from knowledge_vault.config import Settings, get_settings
from knowledge_vault.container import Container, build_container
from knowledge_vault.observability.logging import configure_logging, describe_exception
from knowledge_vault.services.operations import WATCHDOG

Notifier = Callable[[str, str, list[str]], Awaitable[None]]
_HEALTHY = "ok"


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    message: str


def _stale(age: float | None, limit: int) -> bool:
    return age is None or age > limit


async def evaluate(container: Container) -> list[Finding]:
    settings = container.settings
    statistics = await container.administration.statistics()
    operations = statistics["operations"]
    findings: list[Finding] = []
    if _stale(operations["worker_heartbeat_age_seconds"], settings.watchdog_worker_max_age_seconds):
        findings.append(
            Finding(
                "worker_stale",
                "the worker has not completed a maintenance pass within "
                f"{settings.watchdog_worker_max_age_seconds} seconds",
            )
        )
    if settings.watchdog_expect_backup and _stale(
        operations["backup_heartbeat_age_seconds"], settings.watchdog_backup_max_age_seconds
    ):
        findings.append(
            Finding(
                "backup_stale",
                "no backup has succeeded within "
                f"{settings.watchdog_backup_max_age_seconds} seconds",
            )
        )
    dead_jobs = int(statistics["embedding_jobs"].get("dead", 0))
    if dead_jobs:
        findings.append(Finding("embedding_jobs_dead", f"{dead_jobs} embedding jobs are dead"))
    awaiting = int(statistics.get("embeddings_awaiting_rebuild", 0))
    if awaiting and settings.embeddings_enabled:
        findings.append(
            Finding(
                "embeddings_awaiting_rebuild",
                f"{awaiting} assertions are outside semantic search until embeddings are rebuilt",
            )
        )
    if (
        settings.watchdog_mcp_calls_24h_threshold
        or settings.watchdog_retrieval_calls_24h_threshold
        or settings.watchdog_ingestion_items_24h_threshold
        or settings.watchdog_server_errors_24h_threshold
    ):
        activity = await container.analytics.summary()
        if activity is None:
            findings.append(
                Finding("analytics_unavailable", "MCP activity accounting is unavailable")
            )
        else:
            periods = activity["calls_by_period"]
            if (
                settings.watchdog_mcp_calls_24h_threshold
                and isinstance(periods, dict)
                and periods.get("24_hours", 0) >= settings.watchdog_mcp_calls_24h_threshold
            ):
                findings.append(
                    Finding(
                        "mcp_volume_high",
                        "MCP tool dispatch volume met the configured 24-hour threshold; "
                        "investigate whether this activity is expected",
                    )
                )
            calls = activity.get("calls_by_operation")
            if settings.watchdog_retrieval_calls_24h_threshold and isinstance(calls, dict):
                retrievals = sum(
                    int(calls.get(name, 0))
                    for name in (
                        "search",
                        "fetch",
                        "search_knowledge",
                        "search_knowledge_page",
                        "get_knowledge",
                    )
                )
                if retrievals >= settings.watchdog_retrieval_calls_24h_threshold:
                    findings.append(
                        Finding(
                            "retrieval_volume_high",
                            "MCP retrieval volume met the configured threshold",
                        )
                    )
            outcomes = activity.get("ingestion_by_outcome")
            if settings.watchdog_ingestion_items_24h_threshold and isinstance(outcomes, dict):
                ingestion = sum(
                    int(outcomes.get(name, {}).get("24_hours", 0))
                    for name in ("inserted", "confirmed_existing", "enriched_updated", "rejected")
                )
                if ingestion >= settings.watchdog_ingestion_items_24h_threshold:
                    findings.append(
                        Finding(
                            "ingestion_volume_high", "ingestion volume met the configured threshold"
                        )
                    )
            calls_by_outcome = activity.get("calls_by_outcome")
            if settings.watchdog_server_errors_24h_threshold and isinstance(calls_by_outcome, dict):
                errors = sum(
                    int(calls_by_outcome.get(protocol, {}).get("error", 0))
                    for protocol in ("http", "mcp")
                )
                if errors >= settings.watchdog_server_errors_24h_threshold:
                    findings.append(
                        Finding("server_errors_high", "server errors met the configured threshold")
                    )
    if (
        settings.watchdog_security_denials_24h_threshold
        or settings.watchdog_secret_rejections_24h_threshold
        or settings.watchdog_alert_deletions
    ):
        try:
            signals = await container.analytics.security_summary()
        except Exception:
            findings.append(
                Finding("security_accounting_unavailable", "security accounting is unavailable")
            )
        else:
            denials = sum(
                signals.get(key, 0) for key in ("unauthorized", "forbidden", "rate_limited")
            )
            if settings.watchdog_security_denials_24h_threshold and (
                denials >= settings.watchdog_security_denials_24h_threshold
            ):
                findings.append(
                    Finding(
                        "security_denials_high",
                        "authentication, authorization or rate-limit denials met the configured "
                        "24-hour threshold; investigate whether this activity is expected",
                    )
                )
            if settings.watchdog_alert_deletions and signals.get("deletion_success", 0):
                findings.append(
                    Finding("deletion_completed", "a confirmed deletion completed recently")
                )
            if settings.watchdog_secret_rejections_24h_threshold and (
                signals.get("secret_rejection", 0)
                >= settings.watchdog_secret_rejections_24h_threshold
            ):
                findings.append(
                    Finding(
                        "secret_rejections_high",
                        "secret-policy rejections met the configured threshold",
                    )
                )
    return findings


def webhook_notifier(settings: Settings) -> Notifier | None:
    if not settings.alert_webhook_url:
        return None

    async def notify(title: str, message: str, codes: list[str]) -> None:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            if settings.alert_webhook_format == "text":
                response = await client.post(
                    settings.alert_webhook_url, content=message, headers={"Title": title}
                )
            else:
                response = await client.post(
                    settings.alert_webhook_url,
                    json={"title": title, "message": message, "problems": codes},
                )
            response.raise_for_status()

    return notify


async def run(container: Container, notify: Notifier | None) -> int:
    """Evaluate once. Return 1 while there are problems, otherwise 0."""
    logger = structlog.get_logger()
    findings = await evaluate(container)
    codes = sorted(finding.code for finding in findings)
    signature = ",".join(codes) or _HEALTHY
    previous = (await container.operations.heartbeats()).get(WATCHDOG)
    changed = previous is None or previous.detail != signature
    reminder_due = (
        previous is not None
        and bool(findings)
        and previous.age_seconds > container.settings.watchdog_renotify_seconds
    )
    # The first evaluation of a healthy system is not news.
    announce = (changed and not (previous is None and not findings)) or reminder_due
    logger.info("watchdog_evaluated", operation="watchdog", problems=codes, announced=announce)
    if announce and notify is not None:
        if findings:
            title = f"Knowledge Vault: {len(findings)} problem(s)"
            message = "; ".join(finding.message for finding in findings)
        else:
            title = "Knowledge Vault: recovered"
            message = "all watchdog checks pass again"
        try:
            await notify(title, message, codes)
        except Exception as exc:
            # Leave the stored state untouched so the next run tries to deliver it again.
            logger.error("watchdog_notification_failed", **describe_exception(exc))
            return 1
    if changed or reminder_due:
        await container.operations.beat(WATCHDOG, signature)
    return 1 if findings else 0


async def _main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, service=settings.service_name, version=settings.version)
    container = build_container(settings)
    try:
        return await run(container, webhook_notifier(settings))
    finally:
        await container.database.close()


def run_watchdog() -> None:
    raise SystemExit(asyncio.run(_main()))
