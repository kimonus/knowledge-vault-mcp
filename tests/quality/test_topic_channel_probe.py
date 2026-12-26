"""Frozen measurement of one added candidate channel over stored topics. No product change."""

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pytest
from sqlalchemy import event, select

from knowledge_vault.embeddings.providers import SentenceTransformerProvider
from knowledge_vault.persistence.tables import AssertionRow
from knowledge_vault.services.ranking import reciprocal_rank_fusion
from knowledge_vault.services.search import SearchService
from knowledge_vault.worker.jobs import EmbeddingWorker

from .memory_cases import scenarios
from .test_memory_baseline import populate, stable_id

SYNONYMS = {
    "router": "wifi box",
    "printer": "printing machine",
    "monitor": "display screen",
    "projector": "beamer",
    "microphone": "mic",
    "scanner": "document digitizer",
    "server": "home computer",
    "tablet": "handheld slate",
    "speaker": "loudspeaker",
    "drill": "power screwdriver",
}
ORIGINAL = ("short", "indirect", "ru", "en", "pl")


def variant(name, content, topics, device):
    if name == "T1" and hashlib.sha256(content.encode()).digest()[0] % 2:
        return []
    if name == "T2":
        return [t for t in topics if t.casefold() not in device]
    if name == "T3":
        return [t for t in topics if t.casefold() in device]
    return topics


def fuse3(text, vector, topic):
    scores = {}
    for weight, ranked in ((0.55, text), (0.45, vector), (0.45, topic)):
        for rank, item in enumerate(ranked, 1):
            scores[item] = scores.get(item, 0.0) + weight / (60 + rank)
    return sorted(scores, key=lambda item: (-scores[item], item))


def measure(union, ranked, decision, reason):
    top = ranked[:5]
    return {
        "decision_candidate": int(decision in union),
        "decision5": int(decision in top),
        "reason_candidate": int(reason in union),
        "pair5": int(decision in top and reason in top),
    }


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("KV_MEMORY_RUN") != "1", reason="explicit local model required")
async def test_topic_channel(integration_container):
    c = integration_container
    provider = SentenceTransformerProvider(
        c.settings.embedding_model, c.settings.embedding_dimensions, allow_download=False
    )
    c.embedder = provider
    c.search = SearchService(c.database.sessions, c.settings, provider)
    worker = EmbeddingWorker(c.database.sessions, c.settings, provider)
    cases = scenarios()
    ids = []
    event.listen(AssertionRow, "before_insert", stable_id)
    try:
        for stage in ("initial", "alternatives", "changed", "growth"):
            ids = await populate(c, stage, cases, ids, 5800)
            while await worker.process_once():
                pass
    finally:
        event.remove(AssertionRow, "before_insert", stable_id)

    async with c.database.sessions() as session:
        rows = (
            await session.execute(
                select(
                    AssertionRow.id,
                    AssertionRow.content,
                    AssertionRow.topics,
                    AssertionRow.embedding,
                )
                .where(AssertionRow.status != "superseded")
                .order_by(AssertionRow.id)
            )
        ).all()
    keys = [str(r.id) for r in rows]
    matrix = np.array([r.embedding for r in rows], dtype=np.float64)
    matrix /= np.linalg.norm(matrix, axis=1)[:, None]
    devices = {s.en for s in cases}
    stored = {
        name: [{t.casefold() for t in variant(name, r.content, r.topics, devices)} for r in rows]
        for name in ("T0", "T1", "T2", "T3")
    }

    captured = {}

    def observe(text, vector):
        captured.update(text=[str(x) for x in text], vector=[str(x) for x in vector])
        return reciprocal_rank_fusion(text, vector)

    totals = {}
    with patch("knowledge_vault.services.search.reciprocal_rank_fusion", observe):
        for s in cases:
            queries = s.queries()
            queries["synonym"] = f"Which {SYNONYMS[s.en]} did I choose for {s.place} and why?"
            queries["exact"] = s.code("C")
            decision, reason = (
                str(uuid5(NAMESPACE_URL, "kv183/" + claim["content"])) for claim in s.claims("C")
            )
            for family, query in queries.items():
                arms = {}
                for arm, limit in (("A", 10), ("B", 20)):
                    page = await c.search.search(query, limit=limit, purpose="maintenance")
                    assert not page.embedding_degraded
                    union = set(captured["text"]) | set(captured["vector"])
                    arms[arm] = (union, [str(h.assertion.id) for h in page.results])
                    if arm == "A":
                        base = dict(captured)
                q = np.array((await provider.embed([query]))[0], dtype=np.float64)
                similarity = matrix @ (q / np.linalg.norm(q))
                words = query.casefold()
                for name, topics in stored.items():
                    found = []
                    for index, tags in enumerate(topics):
                        n = sum(bool(re.search(rf"\b{re.escape(t)}\b", words)) for t in tags)
                        if n:
                            found.append((-n, -similarity[index], keys[index]))
                    topic = [item[2] for item in sorted(found)[:50]]
                    arms[name] = (
                        set(base["text"]) | set(base["vector"]) | set(topic),
                        fuse3(base["text"], base["vector"], topic),
                    )
                for arm, (union, ranked) in arms.items():
                    row = measure(union, ranked, decision, reason)
                    bucket = totals.setdefault(arm, {}).setdefault(family, dict.fromkeys(row, 0))
                    for key, value in row.items():
                        bucket[key] += value
    for families in totals.values():
        families["original_200"] = {
            key: sum(families[f][key] for f in ORIGINAL) for key in families["short"]
        }
    await asyncio.to_thread(
        Path(os.environ["KV_TOPIC_REPORT"]).write_text, json.dumps(totals) + "\n"
    )
