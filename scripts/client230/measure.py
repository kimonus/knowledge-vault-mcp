"""Issue #230: measure text-channel and full search on a fixed synthetic set.

measure.py set.json out.json [MODEL_DIR | fake]

Needs an empty, disposable, migrated database in KNOWLEDGE_VAULT_DATABASE_URL.
"""

import asyncio
import json
import os
import sys

from sqlalchemy import text

from knowledge_vault.config import Settings
from knowledge_vault.container import build_container
from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.embeddings.providers import (
    DeterministicFakeProvider,
    SentenceTransformerProvider,
)
from knowledge_vault.services.search import SearchService
from knowledge_vault.worker.jobs import EmbeddingWorker


async def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as handle:
        data = json.load(handle)
    model = sys.argv[3] if len(sys.argv) > 3 else None
    extra = {"embedding_model": model} if model and model != "fake" else {}
    settings = Settings(
        environment="test",
        database_url=os.environ["KNOWLEDGE_VAULT_DATABASE_URL"],
        token_pepper="t" * 40,
        public_base_url="https://vault.test",
        auth_issuer_url="https://issuer.test",
        embeddings_enabled=model is not None,
        embedding_dimensions=384,
        **extra,
    )
    provider = None
    if model == "fake":
        provider = DeterministicFakeProvider(dimensions=384)
    elif model:
        provider = SentenceTransformerProvider(model, 384)
    c = build_container(settings, embedder=provider)
    records = data["records"]
    batch = await c.ingestion.begin("test-user", "issue-230-set", 1, len(records))
    await c.ingestion.append(
        "test-user",
        batch.id,
        1,
        [{"content": r["content"], "kind": "user_fact", "origin": "user"} for r in records],
    )
    done = await c.ingestion.commit("test-user", batch.id)
    ids = dict(zip(done.assertion_ids, (r["id"] for r in records), strict=True))
    superseded = {r["id"] for r in records if r["status"] == "superseded"}
    async with c.database.engine.begin() as conn:
        for uid, rid in ids.items():
            if rid in superseded:
                await conn.execute(
                    text("UPDATE assertions SET status='superseded' WHERE id=:i"), {"i": uid}
                )
    if provider:
        worker = EmbeddingWorker(c.database.sessions, settings, provider)
        while await worker.process_once():
            pass
        async with c.database.engine.connect() as conn:
            ready = await conn.scalar(
                text("SELECT count(*) FROM assertions WHERE embedding_state='ready'")
            )
        assert ready == len(records), ready

    channels = {"text": SearchService(c.database.sessions, settings, None)}
    if provider:
        channels["full"] = SearchService(c.database.sessions, settings, provider)
    out = []
    for q in data["queries"]:
        filters = SearchFilters(statuses=["current", "superseded"]) if q["id"] == "d22" else None
        row = dict(q)
        for name, search in channels.items():
            page = await search.search(q["query"], filters, limit=50, purpose="maintenance")
            assert name == "text" or not page.embedding_degraded
            row[name] = [ids[h.assertion.id] for h in page.results]
            row[f"{name}_match"] = [h.match for h in page.results][:5]
            row[f"{name}_support"] = page.support
        out.append(row)
    await c.database.close()
    with open(sys.argv[2], "w", encoding="utf-8") as handle:
        json.dump(out, handle, ensure_ascii=False)
    report(out, "full" in channels)


def report(out: list[dict], full: bool) -> None:
    def within(rows: list[dict], channel: str, top: int) -> str:
        hits = sum(set(o["expected"]) <= set(o[channel][:top]) for o in rows)
        return f"{hits}/{len(rows)}"

    for split in ("dev", "check"):
        rows = [o for o in out if o["split"] == split]
        print(f"== {split}")
        for cat in ("question", "keywords", "cross", "identifier", "current", "all"):
            r = [o for o in rows if o["expected"] and (cat == "all" or o["category"] == cat)]
            if not r:
                continue
            line = f"{cat}: text={within(r, 'text', 50)}"
            if full:
                line += "".join(f" top{n}={within(r, 'full', n)}" for n in (1, 3, 5))
            print(line)
    print("== per query")
    for o in out:
        line = {k: o[k] for k in ("id", "expected")}
        line["text"] = o["text"][:5]
        if full:
            line.update(full=o["full"][:5], support=o["full_support"], match=o["full_match"])
        print(json.dumps(line, ensure_ascii=False))


asyncio.run(main())
