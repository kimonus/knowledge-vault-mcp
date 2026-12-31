"""A commit states the stored status of every record it matched (#233)."""

from uuid import uuid4

import pytest

from knowledge_vault.domain.models import CommitResult

pytestmark = pytest.mark.integration

COFFEE = "User drinks coffee in the morning."
TEA = "User drinks tea in the morning."
COCOA = "User drinks cocoa in the morning."


async def flush(c, *items):
    batch = await c.ingestion.begin("test-user", str(uuid4()), 1, len(items))
    await c.ingestion.append(
        "test-user",
        batch.id,
        1,
        [{"kind": "preference", "origin": "user", **item} for item in items],
    )
    result = await c.ingestion.commit("test-user", batch.id)
    assert await c.ingestion.commit("test-user", batch.id) == result
    return result


async def save(c, content, **extra):
    return (await flush(c, {"content": content, **extra})).items[0]


async def test_resaved_superseded_fact_reports_status_and_successor(integration_container):
    c = integration_container
    coffee = await save(c, COFFEE)
    assert (coffee.status, coffee.successor_id) == ("current", None)
    tea = await save(c, TEA, supersedes_id=str(coffee.assertion_id))

    result = await flush(c, {"content": COFFEE, "kind": "preference", "origin": "user"})

    again = result.items[0]
    assert again.assertion_id == coffee.assertion_id
    assert again.outcome == "confirmed_existing"
    assert (again.status, again.successor_id) == ("superseded", tea.assertion_id)
    assert result.readback_ids == [coffee.assertion_id]
    # Nothing is revived without an explicit supersedes_id.
    assert (await c.search.get(coffee.assertion_id)).status == "superseded"
    assert (await c.search.get(tea.assertion_id)).status == "current"

    revived = await save(c, COFFEE, supersedes_id=str(again.successor_id))
    assert (revived.status, revived.successor_id) == ("current", None)
    assert (await c.search.get(tea.assertion_id)).status == "superseded"


@pytest.mark.parametrize("stored", ["superseded", "uncertain", "disputed"])
async def test_keyed_match_outside_default_search_is_read_back(integration_container, stored):
    c = integration_container
    key = str(uuid4())
    first = await flush(
        c,
        {
            "content": COFFEE,
            "kind": "preference",
            "origin": "user",
            "claim_key": key,
            "status": stored,
        },
    )
    assert first.items[0].status == stored
    assert first.readback_ids == []

    again = await flush(
        c, {"content": COFFEE, "kind": "preference", "origin": "user", "claim_key": key}
    )

    assert again.items[0].status == stored
    assert again.items[0].successor_id is None
    assert again.readback_ids == first.assertion_ids


async def test_successor_follows_a_chain_of_corrections(integration_container):
    c = integration_container
    coffee = await save(c, COFFEE)
    tea = await save(c, TEA, supersedes_id=str(coffee.assertion_id))
    cocoa = await save(c, COCOA, supersedes_id=str(tea.assertion_id))

    assert (await save(c, COFFEE)).successor_id == cocoa.assertion_id
    assert (await save(c, TEA)).successor_id == cocoa.assertion_id


async def test_successor_is_not_guessed_after_a_revival(integration_container):
    c = integration_container
    coffee = await save(c, COFFEE)
    tea = await save(c, TEA, supersedes_id=str(coffee.assertion_id))
    await save(c, COFFEE, supersedes_id=str(tea.assertion_id))

    # Reviving coffee stored no link from tea, so tea's successor is unknown.
    hidden = await save(c, TEA)
    assert (hidden.status, hidden.successor_id) == ("superseded", None)

    await save(c, COCOA, supersedes_id=str(coffee.assertion_id))
    # Coffee was revived once: its older pointers no longer say what replaced it last.
    hidden = await save(c, COFFEE)
    assert (hidden.status, hidden.successor_id) == ("superseded", None)


async def test_status_is_the_one_stored_when_the_batch_commits(integration_container):
    c = integration_container
    coffee = await save(c, COFFEE)

    result = await flush(
        c,
        {"content": COFFEE, "kind": "preference", "origin": "user"},
        {
            "content": TEA,
            "kind": "preference",
            "origin": "user",
            "supersedes_id": str(coffee.assertion_id),
        },
    )

    first, second = result.items
    assert (first.status, first.successor_id) == ("superseded", second.assertion_id)
    assert second.status == "current"


async def test_occurrence_replay_reports_the_present_status(integration_container):
    c = integration_container
    claim = {"claim_key": str(uuid4()), "occurrence_id": str(uuid4())}
    coffee = await save(c, COFFEE, **claim)
    tea = await save(c, TEA, supersedes_id=str(coffee.assertion_id))

    replay = await save(c, COFFEE, **claim)

    assert replay.occurrence_outcome == "replayed"
    assert (replay.status, replay.successor_id) == ("superseded", tea.assertion_id)


def test_results_stored_before_item_status_still_load():
    ident = str(uuid4())
    stored = {
        "batch_id": str(uuid4()),
        "counts": {"confirmed_existing": 1},
        "assertion_ids": [ident],
        "items": [{"index": 0, "assertion_id": ident, "outcome": "confirmed_existing"}],
    }

    item = CommitResult.model_validate(stored).items[0]

    assert (item.status, item.successor_id) == (None, None)
