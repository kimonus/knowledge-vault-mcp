"""#214: identical corpora, real MiniLM, SearchService from whichever src is on PYTHONPATH.

Usage: measure.py <out.json> <controls213.json> <persisted213.json> <model-path>; cwd = that source tree.
Expected answers live only here; the service never sees them.
"""
import asyncio, hashlib, json, os, random, statistics, sys, time, uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import insert, text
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
# Ordinary technical wording, mixed spellings and pattern characters. Frozen with the baseline run.
records += ["The club prints inventory sheets on a5 paper for the small binder.", "A5 is also a road near the depot.",
            "The build server is x86 and the label printer is offline.", "Exports are written as UTF-8 text.",
            "Pick the encoding that keeps Polish letters readable.", "Checksums use SHA256.",
            "The COVID-19 archive box is on the top shelf.", "Archive boxes are labelled by year.",
            "Relay_07 pumpctl-2 handover time is 11 minutes.", "Relay_07 PumpCtl-2 handover time is 25 minutes."]
upper_row, lower_row = records[19], records[17]
assert "датчик давления" in upper_row and "симулятор" in lower_row
for query, row in [("Relay_07 PumpCtl-2 handover time", records[-1]), ("`Relay_07` `PumpCtl-2` handover", records[-1]),
                   ("Valve-X3 порог", upper_row), ("valve-x3 порог", lower_row),
                   ("`Valve-X3` порог", upper_row), ("`valve-x3` порог", lower_row),
                   ("What is the threshold of valve-x3?", lower_row),
                   ("What is the threshold of Valve-X3?", upper_row),
                   ("Какой порог у `valve-x3`?", lower_row)]:
    expected[query] = row
controls = [c["query"] for c in json.load(open(CONTROLS))]
ordinary = [q for q in controls if "x3" not in q.lower()]
ordinary += ["A5 binder", "x86 label printer", "which encoding keeps letters readable, UTF-8", "utf-8 export",
             "sha256 checksums", "COVID-19 archive box"]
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

        pools = []
        inner = c.search._log_diagnostics

        def record_pool(query, **seen):
            vector = {row.id for row, _ in seen["vector_rows"]}
            union = seen.get("candidates") or len(set(seen["text_ids"]) | vector)
            pools.append({"text": len(seen["text_ids"]), "vector": len(vector), "candidates": union,
                          "exact_added": seen.get("exact_added", 0), "displaced": seen.get("displaced", 0)})
            inner(query, **seen)

        c.search._log_diagnostics = record_pool
        c.search._settings = settings.model_copy(update={"search_diagnostics": True})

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

        result = {"records": len(records), "identifier": [], "ordinary": {}, "ambiguous": {}}
        for query, row in expected.items():
            page, got = await run(query)
            result["identifier"].append({"query": query, "rank": got.index(row) + 1 if row in got else None,
                                         "support": page.support, "embedding_degraded": page.embedding_degraded,
                                         "pool": pools[-1]})
        for query in ordinary:
            page, got = await run(query)
            result["ordinary"][query] = [page.support, [[t, h.match, round(h.score, 8)] for t, h in zip(got, page.results)]]
        for query in ambiguous:
            page, got = await run(query)
            result["ambiguous"][query] = [page.support, [[t, h.match] for t, h in zip(got[:4], page.results)]]
        result["pools"] = {}
        for query in [*expected, *ordinary, *ambiguous]:
            await run(query)
            result["pools"][query] = pools[-1]
        c.search._log_diagnostics = inner
        c.search._settings = settings
        identifier_queries = ["Valve-X3 порог", "relay_07 timeout", "`cache_ttl` default"]
        plain_queries = ["workshop shelf", "small binder brand", "what was tidied"]
        result["latency_small"] = {"identifier": await timed(identifier_queries), "ordinary": await timed(plain_queries)}

        # Scale: 20,000 filler rows with random unit vectors (latency and plan only, not relevance).
        rng = random.Random(214)

        def unit():
            while True:
                v = [rng.gauss(0, 1) for _ in range(384)]
                n = sum(x * x for x in v) ** 0.5
                yield [x / n for x in v]

        filler = [f"Archive entry {n}: batch {n % 97} was reviewed." for n in range(18000)]
        filler += [f"relay_07 archive entry {n}." for n in range(2000)]
        stream = unit()
        for start in range(0, len(filler), 2000):
            await add(filler[start:start + 2000], stream)
        async with c.database.engine.connect() as conn:
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text("VACUUM ANALYZE assertions"))
        result["latency_20k"] = {
            "rare identifier": await timed(["Valve-X3 порог"]),
            "identifier in 2,000 rows": await timed(["relay_07 timeout"]),
            "ordinary": await timed(plain_queries)}
        if hasattr(c.search, "_exact_identifiers"):
            from sqlalchemy import func
            from sqlalchemy.dialects import postgresql
            plans = {}
            for name in ("Valve-X3", "relay_07"):
                statement = c.search._exact_identifiers(
                    c.search.filtered(SearchFilters(statuses=["current"])), [name],
                    func.websearch_to_tsquery("simple", name), (await provider.embed([name]))[0], settings.embedding_identity).limit(50)
                compiled = statement.compile(dialect=postgresql.psycopg.dialect(), compile_kwargs={"render_postcompile": True})
                async with c.database.engine.connect() as conn:
                    rows = await conn.exec_driver_sql("EXPLAIN (ANALYZE, COSTS OFF) " + str(compiled),
                                                      {k: (str(v) if isinstance(v, list) and len(v) == 384 else v) for k, v in compiled.construct_params().items()})
                    plans[name] = [line[0][:160] for line in rows]
            result["plans"] = plans
        await c.database.close()
        json.dump(result, open(OUT, "w"), ensure_ascii=False, indent=1)

asyncio.run(main())
