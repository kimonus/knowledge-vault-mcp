from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from knowledge_vault.config import Settings
from knowledge_vault.watchdog import evaluate, webhook_notifier


def test_no_notifier_without_a_webhook_and_urls_are_validated() -> None:
    assert webhook_notifier(Settings(environment="test")) is None
    with pytest.raises(ValidationError, match="http or https"):
        Settings(environment="test", alert_webhook_url="file:///etc/passwd")
    assert "hooks.example" not in repr(
        Settings(environment="test", alert_webhook_url="https://hooks.example/secret-token")
    )


@pytest.mark.parametrize("payload_format", ["json", "text"])
async def test_notifier_posts_a_content_free_message(
    monkeypatch: pytest.MonkeyPatch, payload_format: str
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **options: real_client(transport=transport, **options)
    )
    notify = webhook_notifier(
        Settings(
            environment="test",
            alert_webhook_url="https://hooks.example/topic",
            alert_webhook_format=payload_format,  # type: ignore[arg-type]
        )
    )
    assert notify is not None
    await notify("Knowledge Vault: 1 problem(s)", "no backup has succeeded", ["backup_stale"])
    request = requests[0]
    assert str(request.url) == "https://hooks.example/topic"
    if payload_format == "json":
        assert request.read() == (
            b'{"title":"Knowledge Vault: 1 problem(s)","message":"no backup has succeeded",'
            b'"problems":["backup_stale"]}'
        )
    else:
        assert request.read() == b"no backup has succeeded"
        assert request.headers["title"] == "Knowledge Vault: 1 problem(s)"


async def test_notifier_raises_when_the_webhook_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **options: real_client(transport=transport, **options)
    )
    notify = webhook_notifier(
        Settings(environment="test", alert_webhook_url="https://hooks.example/topic")
    )
    assert notify is not None
    with pytest.raises(httpx.HTTPStatusError):
        await notify("t", "m", [])


@pytest.mark.parametrize(
    "activity",
    [
        None,
        {
            "calls_by_period": {"24_hours": 20},
            "calls_by_operation": {"search": 4},
            "ingestion_by_outcome": {"inserted": {"24_hours": 3}},
        },
    ],
)
async def test_activity_thresholds_and_unavailable_accounting(activity) -> None:
    settings = Settings(
        environment="test",
        watchdog_mcp_calls_24h_threshold=10,
        watchdog_retrieval_calls_24h_threshold=4,
        watchdog_ingestion_items_24h_threshold=3,
    )
    container = SimpleNamespace(
        settings=settings,
        administration=SimpleNamespace(
            statistics=AsyncMock(
                return_value={
                    "operations": {
                        "worker_heartbeat_age_seconds": 1,
                        "backup_heartbeat_age_seconds": None,
                    },
                    "embedding_jobs": {},
                }
            )
        ),
        analytics=SimpleNamespace(summary=AsyncMock(return_value=activity)),
    )
    findings = {finding.code for finding in await evaluate(container)}
    if activity is None:
        assert findings == {"analytics_unavailable"}
    else:
        assert findings == {"mcp_volume_high", "retrieval_volume_high", "ingestion_volume_high"}


async def test_security_thresholds_and_unavailable_accounting() -> None:
    settings = Settings(
        environment="test", watchdog_security_denials_24h_threshold=2, watchdog_alert_deletions=True
    )
    container = SimpleNamespace(
        settings=settings,
        administration=SimpleNamespace(
            statistics=AsyncMock(
                return_value={
                    "operations": {
                        "worker_heartbeat_age_seconds": 1,
                        "backup_heartbeat_age_seconds": None,
                    },
                    "embedding_jobs": {},
                }
            )
        ),
        analytics=SimpleNamespace(
            security_summary=AsyncMock(return_value={"forbidden": 2, "deletion_success": 1})
        ),
    )
    assert {finding.code for finding in await evaluate(container)} == {
        "security_denials_high",
        "deletion_completed",
    }
    container.analytics.security_summary.side_effect = RuntimeError("synthetic failure")
    assert {finding.code for finding in await evaluate(container)} == {
        "security_accounting_unavailable"
    }
