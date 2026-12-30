import asyncio, json, os, sys
from knowledge_vault.config import Settings
from knowledge_vault.container import build_container
from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.services.search import SearchService
from sqlalchemy import text

URL = os.environ["KNOWLEDGE_VAULT_DATABASE_URL"]

async def main():
    data = json.load(open(sys.argv[1]))
    settings = Settings(environment="test", database_url=URL, token_pepper="t" * 40,
        public_base_url="https://vault.test", auth_issuer_url="https://issuer.test",
        embeddings_enabled=False, embedding_dimensions=384)
    c = build_container(settings, embedder=None)
    records = data["records"]
    batch = await c.ingestion.begin("test-user", "issue-230-set", 1, len(records))
    await c.ingestion.append("test-user", batch.id, 1,
        [{"content": r["content"], "kind": "user_fact", "origin": "user"} for r in records])
    done = await c.ingestion.commit("test-user", batch.id)
    ids = dict(zip(done.assertion_ids, (r["id"] for r in records), strict=True))
    async with c.database.engine.begin() as conn:
        for uid, rid in ids.items():
            if next(r for r in records if r["id"] == rid)["status"] == "superseded":
                await conn.execute(text("UPDATE assertions SET status='superseded' WHERE id=:i"), {"i": uid})
        assert (await conn.execute(text("SELECT count(*) FROM assertions"))).scalar() == len(records)
    search = SearchService(c.database.sessions, settings, None)
    out = []
    for q in data["queries"]:
        filters = SearchFilters(statuses=["current", "superseded"]) if q["id"] == "d22" else None
        page = await search.search(q["query"], filters, limit=50, purpose="maintenance")
        found = [ids[h.assertion.id] for h in page.results]
        out.append({**q, "found": found, "match": [h.match for h in page.results]})
    await c.database.close()
    json.dump(out, open(sys.argv[2], "w"), ensure_ascii=False)
    for split in ("dev", "check"):
        rows = [o for o in out if o["split"] == split]
        print(f"== {split}")
        for cat in ("question", "keywords", "cross", "identifier", "current"):
            r = [o for o in rows if o["category"] == cat]
            if r:
                print(f"{cat}: {sum(set(o['expected']) <= set(o['found']) for o in r)}/{len(r)}")
        neg = [o for o in rows if o["category"] == "unknown"]
        print(f"unknown with candidates: {sum(bool(o['found']) for o in neg)}/{len(neg)}")
    for o in out:
        print(o["id"], o["expected"], "->", o["found"][:6])

asyncio.run(main())
