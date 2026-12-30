"""Case-sensitive technical identifiers keep their exact-case evidence first (issue #214).

All records are synthetic. The fake embedding provider ranks them without regard to meaning, so
rank 1 here is never a lucky semantic ordering.
"""

from uuid import UUID

import pytest
from sqlalchemy import func
from structlog.testing import capture_logs

from knowledge_vault.domain.models import SearchFilters, SearchPage
from knowledge_vault.services import search as search_module
from knowledge_vault.services.cursors import Cursor, InvalidCursorError
from knowledge_vault.services.search import SearchService, _query_hash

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
        # Naming both is no casing conflict, so no order among the three is promised.
        page = await search.search(f"{first} {second}", purpose="maintenance")
        assert set(_ids(page)) == {upper, lower, both}
        assert "partial" not in [hit.match for hit in page.results]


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
    ("asked", "other"),
    [
        ("C++", "c++"),
        ("$HOME", "$home"),
        ("items[0]", "Items[0]"),
        ("a(b", "A(b"),
        ("x*y", "X*Y"),
        ("%s_1", "%S_1"),
        ("foo::", "FOO::"),
        ("getValue()", "getvalue()"),
        ("^x_1|y", "^X_1|y"),
        ("A5", "a5"),
    ],
)
async def test_backticked_syntax_is_literal_and_recognised(integration_container, asked, other):
    c = integration_container
    ids = await _seed(
        c,
        "literal",
        [
            {"content": f"The token {other} is in use. {other} {other}"},
            {"content": f"The token {asked} is in use."},
        ],
    )
    page = await _text_only(c).search(f"`{asked}`", purpose="maintenance")
    assert _ids(page) == [ids[1], ids[0]]
    assert [hit.match for hit in page.results] == ["text", "partial"]


async def test_a_wrongly_cased_second_identifier_is_not_exact_evidence(integration_container):
    c = integration_container
    mixed, both = await _seed(
        c,
        "mixed",
        [
            {"content": "Relay_07 pumpctl-2 timeout is 10."},
            {"content": "Relay_07 PumpCtl-2 timeout is 20."},
        ],
    )
    await _embed(c)
    page = await c.search.search("Relay_07 PumpCtl-2", purpose="maintenance")
    assert _ids(page) == [both, mixed]
    assert [hit.match for hit in page.results] == ["text", "partial"]
    # With only the mixed record left, the page must not claim a full match.
    alone = await c.search.search("Relay_07 PumpCtl-2 -20", SearchFilters(), purpose="maintenance")
    assert _ids(alone) == [mixed]
    assert alone.results[0].match == "partial" and alone.support == "partial"


def _without_the_rule(monkeypatch) -> None:
    monkeypatch.setattr(search_module, "protected_identifiers", lambda query: [])


def _outcome(page: SearchPage) -> tuple[object, ...]:
    return page.support, [(hit.assertion.id, hit.match) for hit in page.results]


# Ordinary technical wording: the relevant record need not repeat the term or its casing.
ORDINARY = [
    {"content": "The club prints inventory sheets on a5 paper for the small binder."},
    {"content": "A5 is also a road near the depot."},
    {"content": "The build server is x86 and the binder label printer is offline."},
    {"content": "Exports are written as UTF-8 text."},
    {"content": "Pick the encoding that keeps Polish letters readable."},
    {"content": "Checksums use SHA256."},
    {"content": "The COVID-19 archive box is on the top shelf."},
    {"content": "Archive boxes are labelled by year."},
]


async def test_ordinary_technical_terms_rank_as_before(integration_container, monkeypatch):
    c = integration_container
    await _seed(c, "ordinary-terms", ORDINARY)
    await _embed(c)
    queries = [
        "A5 binder",
        "x86 label printer",
        "which encoding keeps letters readable, UTF-8",
        "sha256 checksums",
        "COVID-19 archive box",
    ]
    after = {q: _outcome(await c.search.search(q, purpose="maintenance")) for q in queries}
    _without_the_rule(monkeypatch)
    for query in queries:
        assert _outcome(await c.search.search(query, purpose="maintenance")) == after[query], query


async def test_a_ranking_without_a_conflict_keeps_its_scores(integration_container, monkeypatch):
    c = integration_container
    await _seed(c, "no-conflict", [_facts("Valve-X3", n) for n in range(3)])
    await _embed(c)

    async def scored() -> list[tuple[UUID, float]]:
        page = await c.search.search("Valve-X3 threshold", purpose="maintenance")
        return [(hit.assertion.id, hit.score) for hit in page.results]

    after = await scored()
    _without_the_rule(monkeypatch)
    assert await scored() == after


async def test_a_compound_ordinary_term_still_follows_its_casing(integration_container):
    """Known trade-off: `UTF-8` has the shape of `Valve-X3`, so the same rule applies to it."""
    c = integration_container
    lower, exact = await _seed(
        c,
        "trade-off",
        [
            {"content": "Export files use utf-8 utf-8 utf-8."},
            {"content": "A UTF-8 sticker is on the printer."},
        ],
    )
    page = await _text_only(c).search("UTF-8", purpose="maintenance")
    assert _ids(page) == [exact, lower]
    assert [hit.match for hit in page.results] == ["text", "partial"]


async def test_exact_records_replace_candidates_instead_of_adding_them(
    integration_container, monkeypatch
):
    c = integration_container
    noise = [{"content": f"valve-x3 valve-x3 threshold reading {n}."} for n in range(120)]
    ids = await _seed(c, "budget", [*noise, _facts("Valve-X3", 24)])
    await _embed(c)
    settings = c.settings.model_copy(update={"search_diagnostics": True})
    search = SearchService(c.database.sessions, settings, c.embedder)

    async def diagnostics() -> dict[str, object]:
        with capture_logs() as logs:
            await search.search("Valve-X3 threshold", limit=5, purpose="maintenance")
        (event,) = [entry for entry in logs if entry["event"] == "search_diagnostics"]
        rendered = repr(event)
        assert "threshold" not in rendered and "alve" not in rendered
        assert not any(str(ident) in rendered for ident in ids)
        return event

    after = await diagnostics()
    _without_the_rule(monkeypatch)
    before = await diagnostics()
    assert after["candidates"] == before["candidates"]
    assert after["identifiers"] == 1 and before["identifiers"] == 0
    assert after["exact_added"] == after["displaced"] <= 25
    assert after["text_vector_overlap"] == before["text_vector_overlap"]
    # The one exact record is first, whether a channel had found it or it was added.
    assert after["page_spelling"][0] == 2


async def test_cursors_do_not_cross_ranking_versions(integration_container):
    c = integration_container
    ids = await _seed(c, "cursors", [_facts("Valve-X3", n) for n in range(4)])
    filters = SearchFilters()
    old_hash = _query_hash("Valve-X3", filters)
    old = c.search._cursors.encode(Cursor(old_hash, 0.009, ids[0]))
    with pytest.raises(InvalidCursorError):
        await c.search.search("Valve-X3", cursor=old, purpose="maintenance")
    # Rolled back, the previous code computes the old hash and refuses a new cursor.
    page = await c.search.search("Valve-X3", limit=2, purpose="maintenance")
    assert page.next_cursor
    assert c.search._cursors.decode(page.next_cursor).query_hash != old_hash
    assert all(0 < hit.score < 1 for hit in page.results)
    # Queries without identifiers keep their cursors.
    plain = c.search._cursors.encode(Cursor(_query_hash("threshold", filters), 0.009, ids[0]))
    await c.search.search("threshold", cursor=plain, purpose="maintenance")


# More than the 50 candidates each channel returns at limit 10, and more than the 25 recovered.
def _crowd(n: int = 120) -> list[dict[str, object]]:
    return [
        {"content": f"valve-x3 Valve-X3 valve-x3 threshold differ, relationship {i}."}
        for i in range(n)
    ]


@pytest.mark.parametrize("hybrid", [False, True])
async def test_mixed_records_cannot_crowd_out_the_pure_one(integration_container, hybrid):
    c = integration_container
    ids = await _seed(c, "mixed-crowd", [*_crowd(), _facts("valve-x3", 36)])
    # Exact and pure, but outside the mandatory filter.
    foreign = await _seed(c, "foreign", [{**_facts("valve-x3", 99), "kind": "decision"}])
    if hybrid:
        await _embed(c)
    settings = c.settings.model_copy(
        update={"search_diagnostics": True, "embeddings_enabled": hybrid}
    )
    search = SearchService(c.database.sessions, settings, c.search._embedder if hybrid else None)
    filters = SearchFilters(kinds=["configuration"])
    with capture_logs() as logs:
        page = await search.search("valve-x3 threshold", filters, limit=10, purpose="maintenance")
    assert _ids(page)[0] == ids[-1]
    assert foreign[0] not in _ids(page)
    assert set(_ids(page)[1:]) <= set(ids[:-1])
    (event,) = [entry for entry in logs if entry["event"] == "search_diagnostics"]
    assert event["page_spelling"][:2] == [2, 1]
    assert event["exact_added"] == event["displaced"]
    if not hybrid:
        assert (event["candidates"], event["exact_added"]) == (50, 1)
    else:
        assert event["candidates"] <= 100


async def test_a_mixed_record_replaces_only_records_without_the_spelling(integration_container):
    c = integration_container
    noise = [{"content": f"Valve-X3 Valve-X3 threshold reading {n}."} for n in range(60)]
    ids = await _seed(
        c, "mixed-recovery", [*noise, {"content": "valve-x3 and Valve-X3 differ in threshold."}]
    )
    page = await _text_only(c).search("valve-x3 threshold", limit=10, purpose="maintenance")
    assert _ids(page)[0] == ids[-1]


async def test_recovery_order_puts_records_with_only_the_asked_spelling_first(
    integration_container,
):
    c = integration_container
    contents = [
        "valve-x3 valve-x3 valve-x3 Valve-X3",
        "valve-x3 and, separately, VALVE-X3",
        # Other casings only inside longer tokens: still only the asked spelling.
        "valve-x3 sits next to Valve-X30 and MyValve-x3.",
        "valve-x3",
    ]
    ids = await _seed(c, "order", [{"content": text} for text in contents])
    async with c.database.sessions() as session:
        statement = c.search._exact_identifiers(
            c.search.filtered(SearchFilters()),
            ["valve-x3"],
            func.websearch_to_tsquery("simple", "valve-x3"),
            None,
            c.settings.embedding_identity,
        )
        ordered = [row.id for row in await session.scalars(statement)]
    assert set(ordered[:2]) == set(ids[2:])
    assert set(ordered[2:]) == set(ids[:2])


# Unrelated records, more than the 50 candidates a channel returns at limit 10.
def _unrelated(n: int = 120) -> list[dict[str, object]]:
    return [{"content": f"Shelf {i} in the storage room holds spare labels."} for i in range(n)]


_QUESTIONS = [
    "What exactly does Pump-B7 water in the greenhouse?",
    "Co dokładnie podlewa Pump-B7 w szklarni?",
    "Что именно поливает Pump-B7 в теплице?",
    "What exactly does `Pump-B7` water in the greenhouse?",
]


@pytest.mark.parametrize("query", _QUESTIONS)
async def test_a_question_finds_its_record_by_the_identifier(integration_container, query):
    c = integration_container
    ids = await _seed(
        c, "question", [*_unrelated(), {"content": "Pump-B7 irrigates the tomato beds."}]
    )
    page = await _text_only(c).search(query, limit=10, purpose="maintenance")
    assert _ids(page) == [ids[-1]]
    assert page.support == "partial"
    assert [hit.match for hit in page.results] == ["partial"]
    await _embed(c)
    hybrid = await c.search.search(query, limit=10, purpose="maintenance")
    # No later than right after the five semantic results that keep their places.
    assert ids[-1] in _ids(hybrid)[:6]


async def test_identifier_records_respect_filters_and_exclusions(integration_container):
    c = integration_container
    wanted, _, _ = await _seed(
        c,
        "bounded",
        [
            {"content": "Pump-B7 irrigates the tomato beds."},
            {"content": "Pump-B7 was bought in a sale."},
            {"content": "Pump-B7 is listed for disposal.", "kind": "decision"},
        ],
    )
    page = await _text_only(c).search(
        "What exactly does Pump-B7 water here? -sale",
        SearchFilters(kinds=["configuration"]),
        purpose="maintenance",
    )
    assert _ids(page) == [wanted]


@pytest.mark.parametrize(
    "query",
    [
        # No record names it.
        "What exactly does Pump-Z9 water in the greenhouse?",
        # Another casing is not the asked spelling.
        "What exactly does pump-b7 water in the greenhouse?",
        # A longer token is not the identifier.
        "What exactly does Pump-B70 water in the greenhouse?",
        # No identifier at all: the question stays unanswered by words.
        "What exactly does the greenhouse pump water today?",
    ],
)
async def test_an_identifier_no_record_spells_adds_nothing(integration_container, query):
    c = integration_container
    await _seed(c, "nothing", [{"content": "Pump-B7 irrigates the tomato beds."}])
    page = await _text_only(c).search(query, purpose="maintenance")
    assert page.results == []
    assert page.support == "none"


async def test_a_full_word_match_is_left_as_it_was(integration_container):
    c = integration_container
    full, _ = await _seed(
        c,
        "full",
        [
            {"content": "Pump-B7 pressure limit is 4 bar."},
            {"content": "Pump-B7 irrigates the tomato beds."},
        ],
    )
    page = await _text_only(c).search("Pump-B7 pressure limit", purpose="maintenance")
    assert _ids(page) == [full]
    assert page.support == "matched"


@pytest.mark.parametrize(("mentions", "selected"), [(1, True), (5, True), (6, False), (30, False)])
async def test_identifier_records_never_change_the_first_five_results(
    integration_container, monkeypatch, mentions, selected
):
    c = integration_container
    entries = [{"content": f"Pump-B7 service entry number {i}."} for i in range(mentions)]
    ids = await _seed(c, "rare", [*entries, *_unrelated(20)])
    await _embed(c)
    query = "Which schedule applies to the Pump-B7 area?"

    async def ranking(limit: int = 50) -> list[UUID]:
        return _ids(await c.search.search(query, limit=limit, purpose="maintenance"))

    text_only = await _text_only(c).search(query, limit=50, purpose="maintenance")
    assert len(text_only.results) == (mentions if selected else 0)
    after, short = await ranking(), await ranking(5)
    _without_the_rule(monkeypatch)
    before = await ranking()
    assert short == await ranking(5) == before[:5]
    if not selected:
        assert after == before
        return
    assert set(ids[:mentions]) <= set(after[:10])
    assert all(after.index(ident) <= place + 5 for place, ident in enumerate(before[:40]))


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ('"Pump-B7 is broken"', False),
        ('"zeppelin" Pump-B7', False),
        ("Pump-B7 AND zeppelin", False),
        ("zeppelin NOT Pump-B7", False),
        ("how are Pump-B7 and the zeppelin connected", True),
    ],
)
async def test_quotes_and_operators_are_not_relaxed(integration_container, query, found):
    c = integration_container
    ids = await _seed(c, "syntax", [{"content": "Pump-B7 irrigates the tomato beds."}])
    page = await _text_only(c).search(query, purpose="maintenance")
    assert _ids(page) == (ids if found else [])


async def test_a_common_identifier_does_not_hide_a_rare_one(integration_container):
    c = integration_container
    common = [{"content": f"Pump-B7 service entry number {i}."} for i in range(8)]
    ids = await _seed(c, "two", [*common, {"content": "Valve-C9 feeds the drip line."}])
    page = await _text_only(c).search(
        "how are Valve-C9 and Pump-B7 joined together", purpose="maintenance"
    )
    assert _ids(page) == [ids[-1]]


async def test_a_selected_record_stays_above_a_wrongly_cased_one(integration_container):
    c = integration_container
    ids = await _seed(
        c,
        "casing",
        [
            {"content": "pump-b7 is the simulator entry."},
            {"content": "Pump-B7 irrigates the tomato beds."},
        ],
    )
    await _embed(c)
    page = await c.search.search("What exactly does Pump-B7 water today?", purpose="maintenance")
    assert _ids(page) == [ids[1], ids[0]]
    assert [hit.match for hit in page.results] == ["partial", "semantic"]
    assert page.support == "partial"


@pytest.mark.parametrize(("name", "found"), [("HS-40", False), ("`HS-40`", True)])
async def test_a_letters_and_number_code_needs_backticks(integration_container, name, found):
    c = integration_container
    ids = await _seed(c, "code", [{"content": "HS-40 holds the seedling trays."}])
    page = await _text_only(c).search(f"What does {name} carry today?", purpose="maintenance")
    assert _ids(page) == (ids if found else [])
