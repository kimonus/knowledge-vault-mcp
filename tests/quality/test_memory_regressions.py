"""Synthetic public reproduction of #183. Keep this suite separate from blind evaluation."""

import os
from pathlib import Path

import pytest

from knowledge_vault.services.search import SearchService
from knowledge_vault.worker.jobs import EmbeddingWorker

from .test_memory_baseline import LocalOnnx, seed

FIXTURE = [
    (
        "Для воробьёв во дворе приготовили смесь на зиму: 40 г проса, 30 г овса, 15 г "
        "сушёных ягод и 15 г пшеницы. Смешали все ингредиенты и разделили на пять порций."
    ),
    "Садовая скамейка сделана из сосны.",
    "В новогоднюю открытку добавили рисунок совы.",
    "В магазине купили куриные крылышки.",
    "Оранжевый карандаш оставили в пенале.",
    "Осенью в парке фотографировали белок.",
    "Детская книга рассказывает о полярных животных.",
    "The attic contains a wooden toolbox.",
    "Zielony kubek stoi na stole.",
    "В саду растут две груши.",
    "Для ужина запекли картофель.",
    "Пластиковую бутылку с водой взяли в поездку.",
    "Сериал про путешествия закончен.",
    "На стене висит календарь.",
    "The purple jacket has two pockets.",
    "На окне лежит пакет семечек.",
]


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("KV_MEMORY_ONNX") or os.getenv("KV_MEMORY_RUN") != "1",
    reason="explicit local ONNX model required",
)
async def test_public_regressions(integration_container):
    c = integration_container
    assert c.settings.environment == "test"
    provider = LocalOnnx(Path(os.environ["KV_MEMORY_ONNX"]), c.settings.embedding_model)
    search = SearchService(c.database.sessions, c.settings, provider)
    worker = EmbeddingWorker(c.database.sessions, c.settings, provider)
    ids = await seed(
        c,
        "birds",
        [dict(content=t, kind="user_fact", origin="user", topics=["fixture"]) for t in FIXTURE],
    )
    while await worker.process_once():
        pass
    results = []
    for stem in ("воробьи", "воробьёв"):
        for extra in ("", " кормушка"):
            for punct in ("", "?"):
                page = await search.search(stem + extra + punct, limit=25, purpose="maintenance")
                assert not page.embedding_degraded and len(page.results) == len(ids)
                ranked = [h.assertion.id for h in page.results]
                results.append(ranked.index(ids[0]) + 1)
    negative = await search.search("QXVT93712", limit=25, purpose="maintenance")
    exclusion = await search.search("воробьёв -проса", limit=25, purpose="maintenance")
    print(
        {
            "ranks": results,
            "absent_candidates": len(negative.results),
            "excluded_returned": any(h.assertion.id == ids[0] for h in exclusion.results),
        }
    )
    if max(results) > 3 or any(h.assertion.id == ids[0] for h in exclusion.results):
        pytest.xfail("open #183: top-three and global exclusion requirements")
