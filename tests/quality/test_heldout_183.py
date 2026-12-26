"""Opt-in evaluation of the #183 held-out set with real embeddings."""

import asyncio
import json
import os
import time
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

import pytest

from knowledge_vault.embeddings.providers import SentenceTransformerProvider
from knowledge_vault.services.ranking import reciprocal_rank_fusion
from knowledge_vault.services.search import SearchService
from knowledge_vault.worker.jobs import EmbeddingWorker

from .heldout_183 import EXCLUSIONS, FILLER, QUERIES, RECORDS
from .memory_metrics import aggregate, score
from .test_memory_baseline import seed


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("KV_MEMORY_RUN") != "1", reason="explicit local model required")
async def test_heldout_183(integration_container):
    c = integration_container
    provider = SentenceTransformerProvider(
        c.settings.embedding_model, c.settings.embedding_dimensions, allow_download=False
    )
    search = SearchService(c.database.sessions, c.settings, provider)
    worker = EmbeddingWorker(c.database.sessions, c.settings, provider)
    items = [
        dict(content=text, kind=kind, origin="user", topics=["heldout"])
        for kind, text in [*RECORDS.values(), *(("external_fact", text) for text in FILLER)]
    ]
    ids = [str(i) for i in await seed(c, "heldout183", items)]
    by_key = dict(zip(RECORDS, ids, strict=False))
    while await worker.process_once():
        pass

    captured = {}

    def observe(text, vector, **kwargs):
        captured.update(text=[str(x) for x in text], vector=[str(x) for x in vector])
        return reciprocal_rank_fusion(text, vector, **kwargs)

    rows = defaultdict(lambda: defaultdict(list))
    negatives = []
    elapsed = []
    with patch("knowledge_vault.services.search.reciprocal_rank_fusion", observe):
        for family, query, keys in QUERIES:
            captured.clear()
            started = time.perf_counter()
            page = await search.search(query, limit=10, purpose="maintenance")
            elapsed.append((time.perf_counter() - started) * 1000)
            ranked = [str(hit.assertion.id) for hit in page.results]
            support = getattr(page, "support", None)
            if not keys:
                negatives.append(
                    {
                        "family": family,
                        "query": query,
                        "nonempty": int(bool(ranked)),
                        "presented_as_supported": int(
                            bool(ranked) and support in (None, "matched")
                        ),
                        "support": support,
                    }
                )
                continue
            # Any one listed record is sufficient evidence.
            group = [{by_key[k] for k in keys}]
            for arm, result in (
                ("hybrid", ranked),
                ("lexical", captured["text"]),
                ("vector", captured["vector"]),
            ):
                rows[arm][family].append(score(group, result[:50]))
            rows["supported"][family].append(
                {"matched": int(support == "matched"), "partial": int(support == "partial")}
            )
        leaked = []
        for query, key in EXCLUSIONS:
            page = await search.search(query, limit=50, purpose="maintenance")
            leaked.append(int(by_key[key] in {str(h.assertion.id) for h in page.results}))

    report = {
        arm: {
            "all": aggregate([row for group in families.values() for row in group]),
            **{family: aggregate(group) for family, group in families.items()},
        }
        for arm, families in rows.items()
    }
    report["negatives"] = negatives
    report["exclusion_leaks"] = leaked
    report["p95_ms"] = round(sorted(elapsed)[(95 * len(elapsed) - 1) // 100], 2)
    await asyncio.to_thread(
        Path(os.environ["KV_HELDOUT_REPORT"]).write_text, json.dumps(report) + "\n"
    )
