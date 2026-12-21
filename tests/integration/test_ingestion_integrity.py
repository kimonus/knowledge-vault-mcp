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


async def test_correction_receipt_distinguishes_omission(integration_container):
    from knowledge_vault.domain.models import AssertionInput
    from knowledge_vault.services.errors import ConflictError

    c = integration_container
    first = await save(c, confidence=0.3)
    other = await save(
        c, content="A separate fixture claim.", supersedes_id=str(first.assertion_ids[0])
    )
    raw = {
        "content": "The fixture is enabled.",
        "kind": "configuration",
        "origin": "user",
        "supersedes_id": str(other.assertion_ids[0]),
    }
    result = await c.administration.correct(
        "test-user", "correction-presence", AssertionInput.model_validate(raw)
    )
    assert (await c.search.get(result.assertion_ids[0])).confidence == 0.3
    assert (
        await c.administration.correct(
            "test-user", "correction-presence", AssertionInput.model_validate(raw)
        )
        == result
    )
    with pytest.raises(ConflictError, match="different totals or request"):
        await c.administration.correct(
            "test-user",
            "correction-presence",
            AssertionInput.model_validate({**raw, "confidence": 1.0}),
        )


async def test_context_does_not_authorize_novel_evidence(integration_container):
    c = integration_container
    context = uuid4()
    await c.maintenance.context(ContextInput(id=context, name="shared context"))
    first = await save(c, context_id=str(context), observed_at="2026-01-01T00:00:00Z")
    repeated = await save(c, context_id=str(context), observed_at="2026-01-02T00:00:00Z")
    assert repeated.rejected_items[0].reason == "ambiguous_identity"
    bound = await save(
        c,
        target_assertion_id=str(first.assertion_ids[0]),
        provenance=[{"kind": "file", "locator": "fixture-observation.md"}],
    )
    assert bound.assertion_ids == first.assertion_ids
    assert bound.items[0].identity_basis == "explicit_target"
    assert len((await c.search.get(first.assertion_ids[0])).provenance) == 1
    distinct = await save(
        c, context_id=str(context), claim_key=str(uuid4()), observed_at="2026-01-02T00:00:00Z"
    )
    assert distinct.assertion_ids != first.assertion_ids


async def test_occurrence_replay_retains_diagnostic(integration_container):
    c = integration_container
    key = str(uuid4())
    first = await save(c, claim_key=key, confidence=0.3, sensitivity="private")
    payload = {
        "claim_key": key,
        "occurrence_id": str(uuid4()),
        "confidence": 1.0,
        "sensitivity": "normal",
    }
    one = await save(c, **payload)
    replay = await save(c, **payload)
    assert one.assertion_ids == replay.assertion_ids == first.assertion_ids
    assert replay.items[0].occurrence_outcome == "replayed"
    assert (
        set(one.items[0].ignored_fields)
        == set(replay.items[0].ignored_fields)
        == {"confidence", "sensitivity"}
    )
    assert replay.readback_ids == first.assertion_ids


async def test_temporal_distinct_scopes_do_not_share_same_claim(integration_container):
    c = integration_container

    def temporal(scope):
        return {
            "identity": {
                "subject": "fixture",
                "property": "mode",
                "scope": scope,
                "state_type": "configuration",
            },
            "evidence_key": scope,
            "value": "enabled",
            "mode": "snapshot",
        }

    first = await save(c, temporal=temporal("scope-a"))
    second = await save(c, temporal=temporal("scope-b"))
    assert first.assertion_ids != second.assertion_ids
    first_repeat = await save(c, temporal=temporal("scope-a"))
    assert first_repeat.assertion_ids == first.assertion_ids
    assert first_repeat.items[0].evidence_outcome == "replayed"


async def test_new_source_metadata_requires_reviewed_target(integration_container):
    c = integration_container
    first = await save(c, sources=[{"url": "https://example.test/fixture"}])
    source = {"url": "https://example.test/fixture", "retrieved_at": "2026-01-02T00:00:00Z"}
    ambiguous = await save(c, sources=[source])
    assert ambiguous.rejected_items[0].reason == "ambiguous_identity"
    bound = await save(c, target_assertion_id=str(first.assertion_ids[0]), sources=[source])
    assert bound.assertion_ids == first.assertion_ids
    assert (await c.search.get(first.assertion_ids[0])).sources[0].retrieved_at is not None
