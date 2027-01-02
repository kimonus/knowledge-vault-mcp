"""Records stored before a detection rule existed stay readable; new writes are refused."""

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from knowledge_vault.api.app import create_app
from knowledge_vault.domain import secrets
from knowledge_vault.domain.inspection import (
    BrowseRequest,
    EvidenceRequest,
    InspectionContext,
    PageRequest,
)
from knowledge_vault.domain.maintenance import ContextInput, MetadataUpdate
from knowledge_vault.domain.models import AssertionInput, SearchFilters
from knowledge_vault.domain.temporal import ResolutionRequest, StateIdentity
from knowledge_vault.mcp.server import create_mcp_server

pytestmark = pytest.mark.integration

OLD = "POSTGRES_PASSWORD: synthetic-value-1"
IDENTITY = {
    "subject": "db_password:synthetic-value-1",
    "property": "setting",
    "scope": "test",
    "state_type": "configuration",
}
CTX = InspectionContext(principal="test-user", audience="private.example")


def item() -> dict[str, object]:
    return {
        "content": f"The deployment reads {OLD} from its environment.",
        "kind": "configuration",
        "origin": "user",
        "topics": ["deployment"],
        "provenance": [{"kind": "file", "locator": OLD, "title": OLD}],
        "sources": [{"url": "https://example.org/setup", "title": OLD, "publisher": OLD}],
        "temporal": {
            "identity": IDENTITY,
            "evidence_key": "DB_PASSWORD=synthetic-value-1",
            "value": OLD,
            "mode": "snapshot",
        },
        "observed_at": datetime(2027, 1, 1, tzinfo=UTC).isoformat(),
    }


async def flush(c, *items):
    batch = await c.ingestion.begin("test-user", str(uuid4()), 1, len(items))
    accepted, rejected, _ = await c.ingestion.append("test-user", batch.id, 1, list(items))
    return batch, accepted, rejected


@pytest.fixture
async def stored(integration_container, monkeypatch):
    """One record and one context written while no detection rule matched them."""
    c = integration_container
    context_id = uuid4()
    with monkeypatch.context() as old_rules:
        old_rules.setattr(secrets, "_PATTERNS", ())
        await c.maintenance.context(ContextInput(id=context_id, name=OLD, aliases=[OLD]))
        batch, _, rejected = await flush(c, item() | {"context_id": str(context_id)})
        assert rejected == []
        result = await c.ingestion.commit("test-user", batch.id)
    return c, result.assertion_ids[0], context_id


async def test_services_read_a_record_stored_under_older_rules(stored) -> None:
    c, ident, context_id = stored
    identity = StateIdentity(**IDENTITY)
    page = PageRequest()

    view = await c.search.get(ident)
    assert view.provenance[0].locator == OLD
    assert view.temporal_identities == [identity]
    hits = await c.search.search("deployment environment", SearchFilters())
    assert [hit.assertion.id for hit in hits.results] == [ident]
    assert (await c.inspection.browse.assertions(BrowseRequest(), CTX)).items
    assert (await c.inspection.browse.detail(ident, CTX)).provenance[0].title == OLD
    assert (await c.inspection.browse.sources(ident, page, CTX)).items[0].title == OLD
    assert (await c.inspection.browse.identities(ident, page, CTX)).items == [identity]
    evidence = await c.inspection.browse.evidence(EvidenceRequest(identity=identity), CTX)
    assert evidence.items[0].assertion.content == item()["content"]
    resolved = await c.temporal.resolve(ResolutionRequest(identity=identity))
    assert resolved.history[0].assertion.temporal.value == OLD
    assert (await c.maintenance.get_context(context_id)).name == OLD


async def test_adapters_return_a_record_stored_under_older_rules(
    stored, raw_token, serve, mcp_connect
) -> None:
    c, ident, context_id = stored
    headers = {"Authorization": f"Bearer {raw_token}"}
    resolve = {"identity": IDENTITY}
    app = create_app(c)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", headers=headers
    ) as client:
        for response in (
            await client.get(f"/api/v1/assertions/{ident}"),
            await client.post("/api/v1/search", json={"query": "deployment environment"}),
            await client.post("/api/v1/state/resolve", json=resolve),
            await client.get(f"/api/v1/contexts/{context_id}"),
        ):
            assert response.status_code == 200, response.text
            assert "synthetic-value-1" in response.text

    url = await serve(create_mcp_server(c).streamable_http_app())
    async with mcp_connect(url, raw_token) as mcp:
        for name, arguments in (
            ("get_knowledge", {"assertion_id": str(ident)}),
            ("search_knowledge", {"query": "deployment environment"}),
            ("resolve_knowledge_state", {"request": resolve}),
        ):
            is_error, body = await mcp.call(name, arguments)
            assert not is_error, body
            assert "synthetic-value-1" in str(body)


@pytest.mark.parametrize(
    "field",
    ["content", "topics", "provenance", "sources", "temporal"],
)
async def test_the_same_value_is_still_refused_when_written(integration_container, field) -> None:
    clean = {
        "content": "The deployment reads its settings from the environment.",
        "kind": "configuration",
        "origin": "user",
    }
    # Topics become slugs before screening, so only a token shape is recognized in one.
    value = {"topics": ["sk-" + "synthetic0" * 3]}.get(field, item()[field])
    with pytest.raises(ValidationError):
        AssertionInput.model_validate(clean | {field: value})

    _, accepted, rejected = await flush(integration_container, clean | {field: value})

    assert accepted == 0
    named = None if field in {"content", "topics"} else field
    assert (rejected[0].reason, rejected[0].field) == ("prohibited_value", named)


async def test_new_writes_of_other_kinds_are_refused(stored) -> None:
    _, ident, _ = stored
    with pytest.raises(ValidationError):
        ContextInput(id=uuid4(), name=OLD)
    with pytest.raises(ValidationError):
        MetadataUpdate(
            assertion_id=ident,
            expected_revision=1,
            idempotency_key="synthetic",
            changes={"provenance": [{"kind": "file", "locator": OLD}]},
        )


async def test_unrelated_metadata_of_an_older_record_can_still_change(stored) -> None:
    c, ident, _ = stored
    revision = (await c.search.get(ident)).revision

    result = await c.maintenance.update(
        "test-user",
        MetadataUpdate(
            assertion_id=ident,
            expected_revision=revision,
            idempotency_key="synthetic",
            changes={"confidence": 0.5},
        ),
    )

    assert result.changed_fields == ["confidence"]


async def test_item_staged_under_older_rules_is_rejected_at_commit(
    integration_container, monkeypatch
) -> None:
    c = integration_container
    with monkeypatch.context() as old_rules:
        old_rules.setattr(secrets, "_PATTERNS", ())
        batch, _, _ = await flush(c, item())

    result = await c.ingestion.commit("test-user", batch.id)

    assert result.counts.inserted == 0
    assert result.counts.rejected == 1
    assert result.rejected_items[0].reason == "prohibited_value"
