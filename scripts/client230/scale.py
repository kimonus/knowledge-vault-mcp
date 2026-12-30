"""Issue #230: the frozen set among a growing number of synthetic distractors.

scale.py set.json out.json MODEL_DIR|fake SIZE...   (sizes are distractor counts, ascending)

Needs an empty, disposable, migrated database in KNOWLEDGE_VAULT_DATABASE_URL.
"""

import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

from distractors import distractors
from sqlalchemy import text

from knowledge_vault.config import Settings
from knowledge_vault.container import build_container
from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.embeddings.providers import (
    DeterministicFakeProvider,
    SentenceTransformerProvider,
)
from knowledge_vault.services.search import SearchService


async def add(c, contents: list[str], tag: str) -> list:
    ids = []
    for start in range(0, len(contents), 100):
        part = contents[start : start + 100]
        batch = await c.ingestion.begin("test-user", f"{tag}-{start}", 1, len(part))
        await c.ingestion.append(
            "test-user",
            batch.id,
            1,
            [{"content": s, "kind": "user_fact", "origin": "user"} for s in part],
        )
        done = await c.ingestion.commit("test-user", batch.id)
        assert len(set(done.assertion_ids)) == len(part), (tag, start, len(done.assertion_ids))
        ids.extend(done.assertion_ids)
    return ids


async def embed(c, provider, identity: str) -> None:
    """Fill vectors in bulk; the worker's one transaction per row is not what is measured."""
    async with c.database.engine.connect() as conn:
        rows = (
            await conn.execute(
                text("SELECT id, content FROM assertions WHERE embedding_state<>'ready'")
            )
        ).all()
    for start in range(0, len(rows), 256):
        part = rows[start : start + 256]
        vectors = await provider.embed([content for _, content in part])
        async with c.database.engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE assertions SET embedding=CAST(:v AS vector), embedding_model=:m, "
                    "embedding_state='ready' WHERE id=:i"
                ),
                [
                    {"v": json.dumps(vector), "m": identity, "i": uid}
                    for (uid, _), vector in zip(part, vectors, strict=True)
                ],
            )
    async with c.database.engine.begin() as conn:
        await conn.execute(text("DELETE FROM embedding_jobs"))
    async with c.database.engine.connect() as conn:
        auto = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await auto.execute(text("VACUUM ANALYZE assertions"))


async def measure(search, data, ids, size: int) -> dict:
    rows, seconds = [], []
    for q in data["queries"]:
        filters = SearchFilters(statuses=["current", "superseded"]) if q["id"] == "d22" else None
        started = time.perf_counter()
        page = await search.search(q["query"], filters, limit=20, purpose="maintenance")
        seconds.append(time.perf_counter() - started)
        assert not page.embedding_degraded
        found = [ids.get(h.assertion.id, "x") for h in page.results]
        rank = next((n for n, r in enumerate(found, 1) if r in q["expected"]), None)
        rows.append(
            {
                "id": q["id"],
                "category": q["category"],
                "expected": q["expected"],
                "rank": rank,
                "text": sum(h.match != "semantic" for h in page.results),
                "support": page.support,
                "top": [h.assertion.content for h in page.results[:3]],
            }
        )
    seconds.sort()
    answerable = [r for r in rows if r["expected"]]
    unknown = [r for r in rows if not r["expected"]]
    summary = {
        "distractors": size,
        "answerable": len(answerable),
        "top1": sum(r["rank"] == 1 for r in answerable),
        "top5": sum(bool(r["rank"] and r["rank"] <= 5) for r in answerable),
        "top20": sum(r["rank"] is not None for r in answerable),
        "unknown_with_text": sum(r["text"] > 0 for r in unknown),
        "unknown_matched": sum(r["support"] == "matched" for r in unknown),
        "median_ms": round(statistics.median(seconds) * 1000),
        "max_ms": round(seconds[-1] * 1000),
    }
    return {"summary": summary, "rows": rows}


async def main() -> None:
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    model, sizes = sys.argv[3], [int(s) for s in sys.argv[4:]]
    extra = {} if model == "fake" else {"embedding_model": model}
    settings = Settings(
        environment="test",
        database_url=os.environ["KNOWLEDGE_VAULT_DATABASE_URL"],
        token_pepper="t" * 40,
        public_base_url="https://vault.test",
        auth_issuer_url="https://issuer.test",
        embeddings_enabled=True,
        embedding_dimensions=384,
        **extra,
    )
    provider = (
        DeterministicFakeProvider(dimensions=384)
        if model == "fake"
        else SentenceTransformerProvider(model, 384)
    )
    c = build_container(settings, embedder=provider)
    records = data["records"]
    gold = await add(c, [r["content"] for r in records], "gold")
    ids = dict(zip(gold, (r["id"] for r in records), strict=True))
    async with c.database.engine.begin() as conn:
        for uid, rid in ids.items():
            if next(r for r in records if r["id"] == rid)["status"] == "superseded":
                await conn.execute(
                    text("UPDATE assertions SET status='superseded' WHERE id=:i"), {"i": uid}
                )
    pool = distractors(max(sizes))
    search = SearchService(c.database.sessions, settings, provider)
    results, have = [], 0
    for size in sizes:
        if size > have:
            await add(c, pool[have:size], f"distractors-{size}")
            have = size
        await embed(c, provider, settings.embedding_identity)
        await search.search("warm up", purpose="maintenance")
        result = await measure(search, data, ids, size)
        print(json.dumps(result["summary"]), flush=True)
        results.append(result)
    await c.database.close()
    Path(sys.argv[2]).write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
    print("== not first at the largest size")
    for row in results[-1]["rows"]:
        if row["expected"] and row["rank"] != 1:
            print(json.dumps({k: row[k] for k in ("id", "rank", "top")}, ensure_ascii=False))


asyncio.run(main())
