"""#183: word support, bounded word relaxation and exclusions, without a real model."""

import pytest
from structlog.testing import capture_logs

from knowledge_vault.services.search import (
    SearchService,
    _relaxed_prefix_query,
    _split_exclusions,
)
from knowledge_vault.worker.jobs import EmbeddingWorker

from .test_memory_baseline import seed
from .test_memory_regressions import FIXTURE


async def _drain(c):
    worker = EmbeddingWorker(c.database.sessions, c.settings, c.embedder)
    while await worker.process_once():
        pass


async def _seed(container, tag, texts):
    items = [dict(content=t, kind="user_fact", origin="user", topics=["fixture"]) for t in texts]
    return await seed(container, tag, items)


@pytest.mark.integration
async def test_reported_forms_reach_the_record(integration_container):
    c = integration_container
    ids = await _seed(c, "forms", FIXTURE)
    await _drain(c)
    for stem in ("воробьи", "воробьёв"):
        for extra in ("", " кормушка"):
            for punct in ("", "?"):
                query = stem + extra + punct
                page = await c.search.search(query, limit=25, purpose="maintenance")
                ranked = [hit.assertion.id for hit in page.results]
                assert ranked.index(ids[0]) < 3, query
                assert page.support in ("matched", "partial"), query
                assert page.results[ranked.index(ids[0])].match != "semantic", query


@pytest.mark.integration
async def test_absent_subjects_are_not_presented_as_supported(integration_container):
    c = integration_container
    await _seed(c, "absent", FIXTURE)
    await _drain(c)
    for query in ("QXVT93712", "KVX-000417", "флюмбрик заворотный", "zorblat quuxing"):
        page = await c.search.search(query, limit=25, purpose="maintenance")
        assert page.support == "none", query
        assert page.results and all(hit.match == "semantic" for hit in page.results), query
        second = await c.search.search(query, limit=5, purpose="maintenance")
        assert second.next_cursor
        following = await c.search.search(
            query, limit=5, cursor=second.next_cursor, purpose="maintenance"
        )
        assert following.support == "none"


@pytest.mark.integration
async def test_exclusions_hold_in_both_channels(integration_container):
    c = integration_container
    ids = await _seed(c, "exclusions", FIXTURE)
    await _drain(c)
    for query in ("воробьёв -проса", 'воробьёв -"40 г проса"', "-проса"):
        page = await c.search.search(query, limit=25, purpose="maintenance")
        assert ids[0] not in [hit.assertion.id for hit in page.results], query
        assert page.results, query
        if query == "-проса":
            assert page.support == "none"
            assert all(hit.match == "semantic" for hit in page.results)


@pytest.mark.integration
async def test_text_only_mode_reports_support(integration_container):
    c = integration_container
    await _seed(c, "degraded", FIXTURE)
    search = SearchService(c.database.sessions, c.settings, None)
    page = await search.search("воробьи", purpose="maintenance")
    assert page.embedding_degraded and page.support == "partial"
    assert [hit.match for hit in page.results] == ["partial"]
    empty = await search.search("QXVT93712", purpose="maintenance")
    assert empty.results == [] and empty.support == "none"


@pytest.mark.integration
async def test_diagnostics_carry_no_content(integration_container):
    c = integration_container
    ids = await _seed(c, "diagnostics", FIXTURE)
    await _drain(c)
    settings = c.settings.model_copy(update={"search_diagnostics": True})
    search = SearchService(c.database.sessions, settings, c.embedder)
    with capture_logs() as logs:
        await search.search("воробьи кормушка", limit=3, purpose="maintenance")
    (event,) = [entry for entry in logs if entry["event"] == "search_diagnostics"]
    assert event["text_stage"] == "relaxed" and event["support"] == "partial"
    assert len(event["ranks"]) == 3 and event["ranks"][0][0] == 1
    rendered = repr(event)
    assert "вороб" not in rendered and "кормуш" not in rendered
    assert not any(str(ident) in rendered for ident in ids)


@pytest.mark.parametrize(
    "query",
    [
        "QXVT93712",
        "воробьи OR голуби",
        '"зимние воробьи"',
        "воробьи -голуби",
        "чем обычно кормят воробьёв зимними вечерами",
        "кот",
        "Which violin model?",
        "где воробьи",
    ],
)
def test_relaxation_is_bounded(query):
    assert _relaxed_prefix_query(query) is None


@pytest.mark.parametrize(
    ("query", "remainder", "excluded"),
    [
        ('"a -b" c', '"a -b" c', []),
        ('a -"b c" -d', "a", ["b c", "d"]),
        ("well-known - dash", "well-known - dash", []),
    ],
)
def test_exclusion_parsing(query, remainder, excluded):
    assert _split_exclusions(query) == (remainder, excluded)
