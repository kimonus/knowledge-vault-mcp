"""Case-sensitive technical identifiers keep their exact-case evidence first (issue #214).

All records are synthetic. The fake embedding provider ranks them without regard to meaning, so
rank 1 here is never a lucky semantic ordering.
"""

from uuid import UUID

import pytest

from knowledge_vault.domain.models import SearchFilters, SearchPage
from knowledge_vault.services.search import SearchService

pytestmark = pytest.mark.integration

# Two spellings that differ only in case, from unrelated families.
FAMILIES = [
    ("Valve-X3", "valve-x3"),
    ("MAX_RETRIES", "max_retries"),
    ("Node.v2", "node.v2"),
    ("Узел_7", "узел_7"),
]


async def _seed(container, key: str, items: list[dict[str, object]]) -> list[UUID]:
    ingestion = container.ingestion
    ids: list[UUID] = []
    for number, start in enumerate(range(0, len(items), 100)):
        chunk = [
            {"kind": "configuration", "origin": "user", **item}
            for item in items[start : start + 100]
        ]
        batch = await ingestion.begin("test-user", f"{key}-{number}", 1, len(chunk))
        await ingestion.append("test-user", batch.id, 1, chunk)
        committed = await ingestion.commit("test-user", batch.id)
        assert not committed.rejected_items
        ids.extend(committed.assertion_ids)
    return ids


def _text_only(container) -> SearchService:
    settings = container.settings.model_copy(update={"embeddings_enabled": False})
    return SearchService(container.database.sessions, settings, None)


def _ids(page: SearchPage) -> list[UUID]:
    return [hit.assertion.id for hit in page.results]


def _facts(identifier: str, value: int) -> dict[str, object]:
    return {"content": f"The threshold of `{identifier}` is {value} kPa."}


async def _embed(container) -> None:
    from knowledge_vault.worker.jobs import EmbeddingWorker

    worker = EmbeddingWorker(
        container.database.sessions, container.settings, container.embedder, worker_id="ids"
    )
    while await worker.process_once():
        pass


@pytest.mark.parametrize(("first", "second"), FAMILIES)
async def test_exact_case_is_first_in_both_directions(integration_container, first, second):
    c = integration_container
    upper, lower, both = await _seed(
        c,
        "pair",
        [
            _facts(first, 24),
            _facts(second, 36),
            {"content": f"{first} and {second} are two distinct objects with a threshold."},
        ],
    )
    await _embed(c)
    for search in (c.search, _text_only(c)):
        for name, expected in ((first, upper), (second, lower)):
            for query in (f"{name} threshold", f"`{name}` threshold", f'"{name}"', f"{name}?"):
                page = await search.search(query, purpose="maintenance")
                assert _ids(page)[0] == expected, query
                assert page.results[0].match != "semantic", query
        # Naming both asks about the relationship.
        page = await search.search(f"{first} {second}", purpose="maintenance")
        assert _ids(page)[0] == both


async def test_eligibility_does_not_depend_on_the_candidate_pool(integration_container):
    c = integration_container
    # Eighty other-case records that each outrank the exact one by term frequency.
    noise = [
        {"content": f"valve-x3 valve-x3 valve-x3 threshold reading number {n}."} for n in range(80)
    ]
    ids = await _seed(c, "pool", [*noise, _facts("Valve-X3", 24)])
    await _embed(c)
    for search in (c.search, _text_only(c)):
        page = await search.search("Valve-X3 threshold", limit=5, purpose="maintenance")
        assert _ids(page)[0] == ids[-1]
        assert len(page.results) == 5


async def test_other_case_is_not_presented_as_exact_evidence(integration_container):
    c = integration_container
    (only,) = await _seed(c, "absent", [_facts("Valve-X3", 24)])
    await _embed(c)
    for query in ("valve-x3 threshold", "`VALVE-X3`"):
        page = await c.search.search(query, purpose="maintenance")
        # Discovery is kept; the label says the match is approximate.
        assert _ids(page) == [only]
        assert page.results[0].match != "text"
        assert page.support != "matched"


async def test_lookalikes_do_not_outrank_the_exact_identifier(integration_container):
    c = integration_container
    lookalikes = [
        "valve-x30",
        "valve-x3b",
        "myvalve-x3",
        "valve-x3-old",
        "valve-x3.bak",
        "pre.valve-x3",
        "valve_x3",
        "Valve-X3",
    ]
    ids = await _seed(
        c,
        "lookalike",
        [*(_facts(name, 10) for name in lookalikes), {"content": "Threshold for valve-x3: 36."}],
    )
    await _embed(c)
    page = await c.search.search("valve-x3 threshold", limit=20, purpose="maintenance")
    assert _ids(page)[0] == ids[-1]


async def test_punctuation_around_the_identifier_is_a_boundary(integration_container):
    c = integration_container
    for number, content in enumerate(
        [
            "Restart (valve-x3).",
            "The faulty part is valve-x3.",
            "valve-x3: restart it",
            "Use `valve-x3`, then wait",
            '"valve-x3" is the simulator',
        ]
    ):
        ids = await _seed(
            c, f"punct-{number}", [{"content": "VALVE-X3 note"}, {"content": content}]
        )
        page = await _text_only(c).search("valve-x3", limit=1, purpose="maintenance")
        assert _ids(page)[0] != ids[0], content
        assert page.support != "none"


async def test_filters_exclusions_and_status_stay_mandatory(integration_container):
    c = integration_container
    old, current, other = await _seed(
        c,
        "filters",
        [
            {"content": "valve-x3 threshold was 30 kPa.", "status": "uncertain"},
            {"content": "valve-x3 threshold is 36 kPa for the bench.", "kind": "user_fact"},
            _facts("Valve-X3", 24),
        ],
    )
    await _embed(c)

    async def top(query: str, **filters) -> list[UUID]:
        page = await c.search.search(query, SearchFilters(**filters), purpose="maintenance")
        return _ids(page)

    assert (await top("valve-x3", statuses=["current"]))[0] == current
    assert old not in await top("valve-x3", statuses=["current"])
    assert (await top("valve-x3", statuses=["uncertain"])) == [old]
    assert current not in await top("valve-x3", kinds=["configuration"])
    assert current not in await top("valve-x3 -bench")
    # An excluded identifier asks for nothing exact.
    assert set(await top("threshold -valve-x3")).isdisjoint({current, other})


async def test_cursor_pages_keep_the_protected_order(integration_container):
    c = integration_container
    ids = await _seed(
        c,
        "pages",
        [
            *({"content": f"valve-x3 note {n}"} for n in range(5)),
            *({"content": f"VALVE-X3 note {n}"} for n in range(5)),
        ],
    )
    await _embed(c)
    seen: list[UUID] = []
    cursor = None
    while True:
        page = await c.search.search("valve-x3", limit=3, cursor=cursor, purpose="maintenance")
        seen.extend(_ids(page))
        cursor = page.next_cursor
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == len(ids)
    assert set(seen[:5]) == set(ids[:5])


async def test_ordinary_queries_are_not_case_sensitive(integration_container):
    c = integration_container
    ids = await _seed(
        c, "ordinary", [{"content": "Warsaw is home."}, {"content": "warsaw trip plan"}]
    )
    search = _text_only(c)
    lower = await search.search("warsaw", purpose="maintenance")
    upper = await search.search("WARSAW", purpose="maintenance")
    assert _ids(lower) == _ids(upper)
    assert set(_ids(lower)) == set(ids)
    assert all(hit.match == "text" and hit.score < 1 for hit in lower.results)


async def test_the_requested_property_leads_among_exact_records(integration_container):
    c = integration_container
    ids = await _seed(
        c,
        "property",
        [
            *({"content": f"valve-x3 maintenance visit {n}."} for n in range(60)),
            _facts("valve-x3", 36),
            _facts("Valve-X3", 24),
        ],
    )
    await _embed(c)
    for search in (c.search, _text_only(c)):
        page = await search.search("valve-x3 threshold", limit=5, purpose="maintenance")
        assert _ids(page)[0] == ids[-2]


@pytest.mark.parametrize(
    "identifier",
    ["C++", "$HOME", "items[0]", "a(b", "x*y", "%s_1", "a\\d1", "^x_1|y", "{n}_2", "\\1"],
)
async def test_pattern_characters_are_literal(integration_container, identifier):
    c = integration_container
    ids = await _seed(c, "literal", [{"content": f"The token {identifier} is in use."}])
    page = await _text_only(c).search(f"`{identifier}`", purpose="maintenance")
    assert _ids(page) in ([], ids)
