"""Synthetic regression tests for safe repeat ingestion."""

from uuid import uuid4

import pytest

from knowledge_vault.domain.maintenance import ContextInput

pytestmark = pytest.mark.integration


async def save(c, **changes):
    claim = {
        "content": "The fixture is enabled.",
        "kind": "configuration",
        "origin": "user",
        **changes,
    }
    batch = await c.ingestion.begin("test-user", str(uuid4()), 1, 1)
    await c.ingestion.append("test-user", batch.id, 1, [claim])
    result = await c.ingestion.commit("test-user", batch.id)
    assert await c.ingestion.commit("test-user", batch.id) == result
    return result


async def test_context_identity(integration_container):
    c = integration_container
    a, b = uuid4(), uuid4()
    await c.maintenance.context(ContextInput(id=a, name="Fixture A"))
    await c.maintenance.context(ContextInput(id=b, name="Fixture B"))
    first = await save(c, context_id=str(a))
    second = await save(c, context_id=str(b))
    assert first.assertion_ids != second.assertion_ids


async def test_case_sensitive_identity(integration_container):
    c = integration_container
    first = await save(c, content="Fixture path is /Test/Alpha")
    second = await save(c, content="Fixture path is /Test/alpha")
    assert first.assertion_ids != second.assertion_ids


async def test_repeat_does_not_promote_or_weaken(integration_container):
    c = integration_container
    first = await save(c, confidence=0.3, status="uncertain", sensitivity="private")
    repeat = await save(c, sensitivity="sensitive")
    assert first.assertion_ids == repeat.assertion_ids
    row = await c.search.get(first.assertion_ids[0])
    assert row.status == "uncertain"
    assert row.confidence == 0.3
    assert row.sensitivity == "sensitive"
    assert not {"confidence", "status"}.intersection(repeat.items[0].ignored_fields)


async def test_keyed_claim_and_occurrence_replay(integration_container):
    c = integration_container
    claim_key, occurrence_id = str(uuid4()), str(uuid4())
    first = await save(c, claim_key=claim_key, occurrence_id=occurrence_id, confidence=0.2)
    again = await save(c, claim_key=claim_key, occurrence_id=occurrence_id, confidence=0.2)
    assert again.assertion_ids == first.assertion_ids
    assert again.items[0].occurrence_outcome == "replayed"
    bad = await save(c, claim_key=claim_key, occurrence_id=occurrence_id, confidence=0.9)
    assert bad.counts.rejected == 1
    other = await save(c, claim_key=str(uuid4()))
    assert other.assertion_ids != first.assertion_ids
    ambiguous = await save(c)
    assert ambiguous.rejected_items[0].reason == "ambiguous_identity"
    assert (await c.search.get(first.assertion_ids[0])).confidence == 0.2


async def test_explicit_and_omitted_values_and_new_source(integration_container):
    c = integration_container
    key = str(uuid4())
    first = await save(c, claim_key=key, status="disputed", confidence=0.4, sensitivity="sensitive")
    second = await save(
        c,
        claim_key=key,
        status="current",
        confidence=1.0,
        sensitivity="normal",
        provenance=[{"kind": "file", "locator": "fixture-a.md"}],
        sources=[{"url": "https://example.test/a"}],
    )
    assert second.assertion_ids == first.assertion_ids
    assert set(second.items[0].ignored_fields) == {"status", "confidence", "sensitivity"}
    third = await save(c, claim_key=key)
    assert not third.items[0].ignored_fields
    view = await c.search.get(first.assertion_ids[0])
    assert view.sensitivity == "sensitive" and view.status == "disputed" and view.confidence == 0.4
    assert len(view.provenance) == 1 and len(view.sources) == 1


async def test_concurrent_occurrence_replay(integration_container):
    import asyncio

    c = integration_container
    payload = {"claim_key": str(uuid4()), "occurrence_id": str(uuid4())}
    results = await asyncio.gather(*(save(c, **payload) for _ in range(6)))
    assert len({r.assertion_ids[0] for r in results}) == 1
    assert sum(r.counts.inserted for r in results) == 1
    assert sum(r.items[0].occurrence_outcome == "replayed" for r in results) == 5
