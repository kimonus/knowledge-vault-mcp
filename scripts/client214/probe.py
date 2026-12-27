"""#214: identical corpora, real MiniLM, SearchService from whichever src is on PYTHONPATH.

Usage: measure.py <out.json> <controls213.json> <persisted213.json> <model-path>; cwd = that source tree.
Expected answers live only here; the service never sees them.
"""
import asyncio, hashlib, json, os, random, statistics, sys, time, uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import func, insert, text
from testcontainers.postgres import PostgresContainer

from knowledge_vault.config import Settings
from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.domain.normalization import content_hash, normalize_content
from knowledge_vault.embeddings.providers import SentenceTransformerProvider
from knowledge_vault.persistence.tables import AssertionRow, EmbeddingJobRow
from knowledge_vault.container import build_container
from knowledge_vault.worker.jobs import EmbeddingWorker

OUT, CONTROLS, PERSISTED, MODEL = sys.argv[1:5]
IMAGE = "pgvector/pgvector:0.8.1-pg17-trixie"
ident = lambda s: uuid.uuid5(uuid.NAMESPACE_URL, s)

saved = json.load(open(PERSISTED))["assertions"]
records = [r["content"] for r in saved]
# family: (upper, lower, property sentence, upper value, lower value)
FAMILIES = [("Relay_07", "relay_07", "The timeout of {} is {} seconds.", 15, 40),
            ("PumpCtl-2", "pumpctl-2", "The firmware channel of {} is {}.", "stable", "beta"),
            ("CACHE_TTL", "cache_ttl", "The default of {} is {} minutes.", 5, 90),
            ("Датчик_B4", "датчик_b4", "Адрес объекта {} в шине равен {}.", 17, 42)]
QUERIES = {"Relay_07": "What is the timeout of {}?", "PumpCtl-2": "{} firmware channel",
           "CACHE_TTL": "default value of {} in minutes", "Датчик_B4": "какой адрес у {} в шине"}
expected = {}
for upper, lower, sentence, a, b in FAMILIES:
    records += [sentence.format(upper, a), sentence.format(lower, b)]
    for name, value in ((upper, a), (lower, b)):
        for form in (name, f"`{name}`"):
            expected[QUERIES[upper].format(form)] = sentence.format(name, value)
# Other-case noise that exceeds the candidate pool, and general distractors.
records += [f"relay_07 timeout check number {n} was completed." for n in range(70)]
records += [f"Workshop note {n}: the {w} shelf was tidied." for n, w in enumerate(
    ["red", "blue", "tool", "paint", "paper", "wire", "glue", "lamp"] * 15)]
upper_row, lower_row = records[19], records[17]
assert "датчик давления" in upper_row and "симулятор" in lower_row
for query, row in [("Valve-X3 порог", upper_row), ("valve-x3 порог", lower_row),
                   ("`Valve-X3` порог", upper_row), ("`valve-x3` порог", lower_row),
                   ("What is the threshold of valve-x3?", lower_row),
                   ("What is the threshold of Valve-X3?", upper_row),
                   ("Какой порог у `valve-x3`?", lower_row)]:
    expected[query] = row
controls = [c["query"] for c in json.load(open(CONTROLS))]
ordinary = [q for q in controls if "x3" not in q.lower()]
ordinary += ["workshop shelf", "what was tidied", "paint shelf note", "timeout check", "заказал коробочки"]
ambiguous = ["valve-x3", "Valve-X3", "relay_07", "VALVE-X3 порог", "relay_7 timeout"]


async def main():
    with PostgresContainer(IMAGE, username="kv", password="measure-only", dbname="kv", driver="psycopg") as pg:
        url = pg.get_connection_url(driver=None)
        os.environ.update(KNOWLEDGE_VAULT_ENVIRONMENT="test", KNOWLEDGE_VAULT_DATABASE_URL=url)
        command.upgrade(Config("alembic.ini"), "head")
        settings = Settings(environment="test", database_url=url, token_pepper="p" * 40,
                            bootstrap_tokens="[]", public_base_url="https://vault.test",
                            auth_issuer_url="https://issuer.test", embeddings_enabled=True,
                            embedding_model=MODEL, embedding_dimensions=384,
                            embedding_allow_download=False)
        provider = SentenceTransformerProvider(MODEL, 384, allow_download=False, retry_after_seconds=0)
        c = build_container(settings, embedder=provider)

        async def add(contents, vectors=None):
            async with c.database.sessions() as s, s.begin():
                for content in contents:
                    extra = {"embedding_state": "pending"} if vectors is None else {
                        "embedding_state": "ready", "embedding": next(vectors),
                        "embedding_model": settings.embedding_identity}
                    await s.execute(insert(AssertionRow).values(
                        id=ident(content), content=content, normalized_content=normalize_content(content),
                        content_hash=content_hash(normalize_content(content)), kind="configuration",
                        origin="user", status="current", confidence=1.0, topics=[], **extra))
                    if vectors is None:
                        await s.execute(insert(EmbeddingJobRow).values(
                            id=ident("job" + content), assertion_id=ident(content),
                            model=settings.embedding_identity))

        assert len(set(records)) == len(records)
        await add(records)
        worker = EmbeddingWorker(c.database.sessions, settings, provider, worker_id="measure")
        while await worker.process_once():
            pass
        text_of = {ident(r): r for r in records}

        async def run(query):
            page = await c.search.search(query, SearchFilters(statuses=["current"]), limit=10,
                                         purpose="maintenance")
            return page, [text_of.get(h.assertion.id, "?") for h in page.results]

        async def timed(queries, repeats=15):
            ms = []
            for q in queries:
                await run(q)
                for _ in range(repeats):
                    start = time.perf_counter()
                    await run(q)
                    ms.append(1000 * (time.perf_counter() - start))
            ms.sort()
            return {"n": len(ms), "median_ms": round(statistics.median(ms), 1),
                    "p95_ms": round(ms[int(0.95 * len(ms)) - 1], 1)}

        from knowledge_vault.services import search as m
        for q in ["What is the timeout of relay_07?", "What is the timeout of `relay_07`?"]:
            target = ident("The timeout of relay_07 is 40 seconds.")
            vector = (await provider.embed([q]))[0]
            base = c.search.filtered(SearchFilters(statuses=["current"]))
            async with c.database.sessions() as s:
                strict = func.websearch_to_tsquery("simple", q)
                fallback = func.websearch_to_tsquery("simple", m._question_subject_query(q))
                def ranked(st): return [r.id for r in st]
                strict_ids = ranked(await s.scalars(base.where(AssertionRow.search_vector.op("@@")(strict)).order_by(func.ts_rank_cd(AssertionRow.search_vector, strict).desc(), AssertionRow.id)))
                text_ids = ranked(await s.scalars(base.where(AssertionRow.search_vector.op("@@")(fallback)).order_by(func.ts_rank_cd(AssertionRow.search_vector, fallback).desc(), AssertionRow.id)))
                vec_ids = ranked(await s.scalars(base.order_by(AssertionRow.embedding.cosine_distance(vector), AssertionRow.id)))
                exact = ranked(await s.scalars(c.search._exact_identifiers(base, ["relay_07"], strict, vector, settings.embedding_identity)))
            at = lambda ids: ids.index(target) + 1 if target in ids else None
            page = await c.search.search(q, limit=50, purpose="maintenance")
            print(q, "| strict", len(strict_ids), "| question", len(text_ids), "target rank", at(text_ids),
                  "| vector rank", at(vec_ids), "of", len(vec_ids), "| exact-channel rank", at(exact), "of", len(exact),
                  "| returned rank", at([h.assertion.id for h in page.results]))
        await c.database.close()

asyncio.run(main())
