"""Vectors of an earlier inference contract are never compared with current ones (#204)."""

from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from test_candidate_check import ROUTER, WordBagProvider, flush, item

from knowledge_vault.api.app import create_app
from knowledge_vault.config import Settings
from knowledge_vault.embeddings.identity import embedding_identity
from knowledge_vault.persistence.tables import AssertionRow, EmbeddingJobRow
from knowledge_vault.services.search import SearchService
from knowledge_vault.watchdog import evaluate
from knowledge_vault.worker import main
from knowledge_vault.worker.jobs import EmbeddingWorker

CHANNEL = "The access point uses channel 36 on the 5 GHz band."


def _worker(container: Any, **overrides: object) -> EmbeddingWorker:
    settings = container.settings.model_copy(update=overrides) if overrides else container.settings
    return EmbeddingWorker(container.database.sessions, settings, WordBagProvider())


def _search(container: Any) -> SearchService:
    return SearchService(container.database.sessions, container.settings, WordBagProvider())


async def _column(container: Any, column: Any) -> list[Any]:
    async with container.database.sessions() as session:
        return list(await session.scalars(select(column)))


async def _upgrade_from_name_only_identity(container: Any) -> str:
    """Leave the database as the previous release would: rows tagged with the bare model name."""
    legacy = container.settings.embedding_model
    async with container.database.sessions.begin() as session:
        await session.execute(update(EmbeddingJobRow).values(model=legacy))
        await session.execute(
            update(AssertionRow)
            .where(AssertionRow.embedding.is_not(None))
            .values(embedding_model=legacy)
        )
    return legacy


async def _findings(container: Any) -> set[str]:
    return {finding.code for finding in await evaluate(container)}


async def test_writer_worker_and_readers_agree_on_one_identity(integration_container) -> None:
    container = integration_container
    identity = container.settings.embedding_identity
    assert identity != container.settings.embedding_model
    await flush(container, "agree", [item(ROUTER)])
    assert await _column(container, EmbeddingJobRow.model) == [identity]
    # Ordinary pending work is not reported as a rebuild.
    assert not (await _search(container).search("router")).embedding_degraded
    assert await _worker(container).process_once() == 1
    assert await _column(container, AssertionRow.embedding_model) == [identity]
    page = await _search(container).search("zzz model MikroTik")
    assert [hit.assertion.content for hit in page.results] == [ROUTER]
    assert not page.embedding_degraded
    checked = await _search(container).check_candidates(["The router model is MikroTik hEX."])
    assert checked.results[0].matches[0].similarity is not None
    assert not checked.embedding_degraded
    assert (await container.administration.statistics())["embeddings_awaiting_rebuild"] == 0


async def test_legacy_vectors_are_excluded_visibly_until_rebuilt(integration_container) -> None:
    container = integration_container
    await flush(container, "legacy", [item(ROUTER), item(CHANNEL)])
    assert await _worker(container).process_once() == 2
    legacy = await _upgrade_from_name_only_identity(container)

    search = _search(container)
    page = await search.search("zzz-no-lexical-match")
    assert page.results == [] and page.embedding_degraded
    checked = await search.check_candidates(["The router model is MikroTik hEX."])
    assert checked.embedding_degraded
    assert [match.content for match in checked.results[0].matches] == [ROUTER]
    assert checked.results[0].matches[0].similarity is None
    assert (await container.administration.statistics())["embeddings_awaiting_rebuild"] == 2
    assert "embeddings_awaiting_rebuild" in await _findings(container)

    worker = _worker(container)
    assert await worker.enqueue_rebuild(container.settings.embedding_identity) == 2
    # Half rebuilt: the rebuilt record is matched by vector, the other still by words.
    assert await _worker(container, embedding_batch_size=1).process_once() == 1
    assert (await search.search("zzz-no-lexical-match")).embedding_degraded
    checked = await search.check_candidates(
        ["The router model is MikroTik hEX.", "The access point uses channel 36."]
    )
    assert [result.matches[0].content for result in checked.results] == [ROUTER, CHANNEL]
    assert checked.embedding_degraded

    assert await worker.process_once() == 1
    page = await search.search("zzz-no-lexical-match")
    assert len(page.results) == 2 and not page.embedding_degraded
    assert "embeddings_awaiting_rebuild" not in await _findings(container)
    assert legacy not in await _column(container, AssertionRow.embedding_model)


async def test_legacy_queue_is_never_claimed_and_is_recovered_by_rebuild(
    integration_container,
) -> None:
    container = integration_container
    await flush(container, "queue", [item(ROUTER)])
    legacy = await _upgrade_from_name_only_identity(container)
    worker = _worker(container)
    assert await worker.process_once() == 0
    search = _search(container)
    assert (await search.search("router")).embedding_degraded
    checked = await search.check_candidates(["The router model is MikroTik hEX."])
    assert checked.results[0].matches[0].content == ROUTER

    assert await worker.enqueue_rebuild(container.settings.embedding_identity) == 1
    assert await worker.process_once() == 1
    assert not (await search.search("router")).embedding_degraded

    # A claim abandoned by an old worker and buried by a new one leaves the rebuilt row ready.
    async with container.database.sessions.begin() as session:
        await session.execute(
            update(EmbeddingJobRow)
            .where(EmbeddingJobRow.model == legacy)
            .values(state="claimed", attempts=99, claimed_at=func.to_timestamp(0))
        )
    assert await worker.reclaim_stale() == 1
    assert await _column(container, AssertionRow.embedding_state) == ["ready"]


async def test_orphaned_old_jobs_do_not_block_completion_or_age_the_queue(
    integration_container, serve
) -> None:
    container = integration_container
    await flush(container, "orphan", [item(ROUTER), item(CHANNEL)])
    legacy = await _upgrade_from_name_only_identity(container)
    async with container.database.sessions.begin() as session:
        await session.execute(update(EmbeddingJobRow).values(created_at=func.to_timestamp(0)))
        retried = await session.scalar(select(EmbeddingJobRow).limit(1))
        assert retried is not None
        retried.state = "retry"

    async def oldest_pending() -> float | None:
        statistics = await container.administration.statistics()
        return statistics["operations"]["oldest_pending_embedding_age_seconds"]

    async def metrics() -> str:
        async with httpx.AsyncClient(base_url=base) as client:
            return (await client.get("/metrics")).text

    base = await serve(create_app(container))
    assert await oldest_pending() is None
    assert "knowledge_vault_embedding_oldest_pending_present 0.0" in await metrics()

    worker = _worker(container)
    assert await worker.enqueue_rebuild(container.settings.embedding_identity) == 2
    age = await oldest_pending()
    assert age is not None and age < 3600
    assert "knowledge_vault_embedding_oldest_pending_present 1.0" in await metrics()
    assert await worker.process_once() == 2

    statistics = await container.administration.statistics()
    assert statistics["embeddings_awaiting_rebuild"] == 0
    assert statistics["current_embedding_jobs"] == {"completed": 2}
    assert statistics["embedding_jobs"] == {"completed": 2, "pending": 1, "retry": 1}
    assert await oldest_pending() is None
    assert "knowledge_vault_embedding_oldest_pending_present 0.0" in await metrics()
    # The old rows are left exactly as they were.
    assert sorted(await _column(container, EmbeddingJobRow.model)).count(legacy) == 2


async def test_old_and_new_replicas_never_cross_identities(integration_container) -> None:
    """A replica of the previous release reads and writes under the bare model name."""
    container = integration_container
    legacy = container.settings.embedding_model
    await flush(container, "mixed", [item(ROUTER)])
    old = _worker(container)
    # What the previous worker's claim filter selects: nothing a new API queued.
    async with container.database.sessions() as session:
        assert not list(
            await session.scalars(select(EmbeddingJobRow).where(EmbeddingJobRow.model == legacy))
        )
    assert await old.process_once() == 1
    assert legacy not in await _column(container, AssertionRow.embedding_model)
    assert embedding_identity(legacy) == container.settings.embedding_identity


async def test_reembed_command_queues_the_derived_identity(
    integration_container, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = integration_container
    await flush(container, "command", [item(ROUTER)])
    await _upgrade_from_name_only_identity(container)
    monkeypatch.setattr(main, "get_settings", lambda: container.settings)
    monkeypatch.setattr(main, "_provider", WordBagProvider)
    await main._reembed()
    assert set(await _column(container, EmbeddingJobRow.model)) == {
        container.settings.embedding_model,
        container.settings.embedding_identity,
    }
    assert await _worker(container).process_once() == 1


def test_an_identity_that_would_not_fit_the_column_is_refused(settings: Settings) -> None:
    values = settings.model_dump()
    with pytest.raises(ValidationError, match="invalid configuration"):
        Settings(**{**values, "embedding_model": "m" * 490})
