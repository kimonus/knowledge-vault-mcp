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
from knowledge_vault.services import search as search_module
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


VARIANTS = ("main", "fix")
_DISTINCTIVE = search_module.distinctive_identifiers

# Probes written after the fix, by its author. "id": the answer names the identifier.
# "other": the question names it but the answer does not, among records that do.
PROBES = [
    ("id", "Valve-K9", "Valve-K9 shuts off the water supply to the orchard.",
     "Что перекрывает Valve-K9 на участке?"),
    ("id", "node.v2", "The node.v2 box provides the guest network in the hallway.",
     "Jaką sieć daje node.v2 w domu?"),
    ("id", "Sensor_4", "Sensor_4 measures humidity in the cellar.",
     "Which thing does Sensor_4 keep an eye on?"),
    ("id", "Kociol-T3", "Kociol-T3 był serwisowany w marcu przez firmę z sąsiedztwa.",
     "When was the last maintenance of Kociol-T3?"),
    ("id", "Aqua-M5", "Картридж Aqua-M5 меняют раз в полгода.",
     "Jak często wymienia się wkład Aqua-M5?"),
    ("id", "Printer-X12", "Printer-X12 only prints correctly from the old laptop.",
     "С какого устройства нормально печатает Printer-X12?"),
    ("other", "Pump-Q8", "Greenhouse watering starts at six in the morning.",
     "When does the watering run by Pump-Q8 begin?"),
    ("other", "Router-H2", "Goście łączą się z siecią o nazwie Ogród, hasło wisi na lodówce.",
     "Jak goście mają się połączyć przez Router-H2?"),
    ("other", "Boiler-R6", "Запасные ключи от подвала лежат у соседки на первом этаже.",
     "Где ключи от помещения, где стоит Boiler-R6?"),
    ("other", "Dryer-V1", "The warranty papers are in the blue folder on the shelf.",
     "Where is the paperwork for the Dryer-V1?"),
]
CROWD = 30

# Added after the review of #231: a rare identifier, in 1, 3 and 5 records.
RARE = [
    (1, "Pump-R1", "Watering was moved to six in the morning to reduce evaporation.",
     "Why was watering moved to six in the morning after Pump-R1 arrived?"),
    (3, "Modem-R3", "Internet w domu zwalnia wieczorem, bo sąsiedzi używają tego samego kanału.",
     "Dlaczego wieczorem internet z Modem-R3 działa wolno?"),
    (5, "Meter-R5", "Показания за электричество передают до двадцать пятого числа.",
     "До какого числа нужно передать показания с Meter-R5?"),
]


async def measure(full, plain, data, ids, size: int, name: str) -> dict:
    search_module.distinctive_identifiers = (
        _DISTINCTIVE if name == "fix" else lambda query, identifiers: []
    )
    rows, seconds = [], []
    for q in data["queries"]:
        filters = SearchFilters(statuses=["current", "superseded"]) if q["id"] == "d22" else None
        started = time.perf_counter()
        page = await full.search(q["query"], filters, limit=20, purpose="maintenance")
        seconds.append(time.perf_counter() - started)
        assert not page.embedding_degraded
        words = await plain.search(q["query"], filters, limit=50, purpose="maintenance")
        found = [ids.get(h.assertion.id, "x") for h in page.results]
        rank = next((n for n, r in enumerate(found, 1) if r in q["expected"]), None)
        rows.append(
            {
                "id": q["id"],
                "split": q["split"],
                "expected": q["expected"],
                "rank": rank,
                "first5": [str(h.assertion.id) for h in page.results[:5]],
                "text_found": any(ids.get(h.assertion.id) in q["expected"] for h in words.results),
                "text_count": len(words.results),
                "support": page.support,
                "top": [h.assertion.content for h in page.results[:3]],
            }
        )
    seconds.sort()
    summary = {"distractors": size, "variant": name}
    for split in sorted({r["split"] for r in rows}):
        yes = [r for r in rows if r["split"] == split and r["expected"]]
        no = [r for r in rows if r["split"] == split and not r["expected"]]
        summary[split] = {
            "of": len(yes),
            "top1": sum(r["rank"] == 1 for r in yes),
            "top5": sum(bool(r["rank"] and r["rank"] <= 5) for r in yes),
            "top20": sum(r["rank"] is not None for r in yes),
            "text_found": sum(r["text_found"] for r in yes),
            "unknown_text_counts": [r["text_count"] for r in no],
        }
    summary["median_ms"] = round(statistics.median(seconds) * 1000)
    summary["max_ms"] = round(seconds[-1] * 1000)
    return {"summary": summary, "rows": rows}


async def main() -> None:
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    model, sizes = sys.argv[3], [int(s) for s in sys.argv[4:]]
    if queries := os.environ.get("KV_QUERIES"):
        data["queries"] = json.loads(Path(queries).read_text(encoding="utf-8"))["queries"]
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
    records = list(data["records"])
    data["queries"] = list(data["queries"])
    for number, (split, _, content, query) in enumerate(PROBES):
        records.append({"id": f"p{number}", "content": content, "status": "current"})
        data["queries"].append(
            {"id": f"p{number}", "split": split, "query": query, "expected": [f"p{number}"]}
        )
    gold = await add(c, [r["content"] for r in records], "gold")
    ids = dict(zip(gold, (r["id"] for r in records), strict=True))
    async with c.database.engine.begin() as conn:
        for uid, rid in ids.items():
            if next(r for r in records if r["id"] == rid)["status"] == "superseded":
                await conn.execute(
                    text("UPDATE assertions SET status='superseded' WHERE id=:i"), {"i": uid}
                )
    await add(
        c,
        [f"{ident}: journal line {i}, checked, nothing unusual." for _, ident, _, _ in PROBES
         for i in range(CROWD)],
        "crowd",
    )
    for number, (count, ident, content, query) in enumerate(RARE):
        (uid,) = await add(c, [content], f"rare-{number}")
        ids[uid] = f"r{number}"
        data["queries"].append(
            {"id": f"r{number}", "split": "rare", "query": query, "expected": [f"r{number}"]}
        )
        notes = ["painted grey", "under warranty", "in the box", "labelled", "dusted"]
        await add(c, [f"{ident} is {note}." for note in notes[:count]], f"rare-notes-{number}")
    pool = distractors(max(sizes))
    full = SearchService(c.database.sessions, settings, provider)
    plain = SearchService(c.database.sessions, settings, None)
    results, have = [], 0
    for size in sizes:
        if size > have:
            await add(c, pool[have:size], f"distractors-{size}")
            have = size
        await embed(c, provider, settings.embedding_identity)
        await full.search("warm up", purpose="maintenance")
        for name in VARIANTS:
            result = await measure(full, plain, data, ids, size, name)
            print(json.dumps(result["summary"]), flush=True)
            results.append(result)
    await c.database.close()
    Path(sys.argv[2]).write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
    for before, after in zip(results[::2], results[1::2], strict=True):
        size = before["summary"]["distractors"]
        for old, new in zip(before["rows"], after["rows"], strict=True):
            probe = old["split"] in ("id", "other", "rare")
            if probe or old["rank"] != new["rank"] or old["text_count"] != new["text_count"]:
                line = {"distractors": size, "id": old["id"], "split": old["split"]}
                line.update(main=old["rank"], fix=new["rank"])
                line.update(text=[old["text_count"], new["text_count"]])
                print(json.dumps(line))
        changed = [o["id"] for o, n in zip(before["rows"], after["rows"], strict=True)
                   if o["first5"] != n["first5"]]
        lost = [o["id"] for o, n in zip(before["rows"], after["rows"], strict=True)
                if o["rank"] is not None and n["rank"] is None]
        print(json.dumps({"distractors": size, "first5_changed": changed, "lost": lost}))


if __name__ == "__main__":
    asyncio.run(main())
