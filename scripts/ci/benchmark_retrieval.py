"""Benchmark retrieval against synthetic data in a new loopback-only PostgreSQL."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import random
import re
import resource
import secrets
import subprocess
from collections.abc import Callable
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from math import ceil, log2, sqrt
from pathlib import Path
from statistics import mean
from time import perf_counter, sleep
from uuid import UUID

import docker
import psycopg
from alembic import command
from alembic.config import Config
from psycopg.conninfo import make_conninfo
from sqlalchemy import create_engine, event

from knowledge_vault.config import Settings
from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.domain.normalization import content_hash, normalize_content
from knowledge_vault.embeddings.identity import embedding_identity
from knowledge_vault.observability.metrics import SEARCH_LATENCY
from knowledge_vault.persistence.database import Database, async_database_url
from knowledge_vault.services.search import SearchService

IMAGE = (
    "pgvector/pgvector:0.8.1-pg17-trixie@"
    "sha256:137f044b0efe3d57f39b972b9b53641b1f2045b99d879e298bbf514a25787dcf"
)
SIZES = (5_000, 10_000, 25_000, 50_000, 100_000, 250_000)
MODEL = "benchmark-clusters-v1"
# What search filters on; the configured model above stays the load path.
IDENTITY = embedding_identity(MODEL)
DIMENSIONS = 384
CLUSTERS = 32
K = 10
INDEX = "benchmark_cosine_hnsw"
INSERT = """
COPY assertions (id, content, normalized_content, content_hash, kind, origin, status,
    confidence, topics, sensitivity, embedding_state, embedding_model, embedding,
    confirmation_count)
FROM STDIN
"""
VOCABULARY = (
    "router disk inverter thermostat kettle printer pump switch",
    "current backup restore rotation firmware cooling calibration commissioning",
)


@contextmanager
def disposable_database():
    # Explicit connection settings and container-owned storage. Never consume a configured DSN.
    password = secrets.token_hex(24)
    with closing(docker.DockerClient(base_url="unix:///var/run/docker.sock")) as client:
        container = client.containers.run(
            IMAGE,
            [
                "postgres",
                "-c",
                "shared_buffers=128MB",
                "-c",
                "maintenance_work_mem=768MB",
                "-c",
                "max_parallel_maintenance_workers=0",
                "-c",
                "track_io_timing=on",
                "-c",
                "statement_timeout=15min",
                "-c",
                "hnsw.ef_search=100",
                "-c",
                "hnsw.iterative_scan=strict_order",
            ],
            detach=True,
            ports={"5432/tcp": ("127.0.0.1", None)},
            environment={"POSTGRES_PASSWORD": password, "POSTGRES_DB": "retrieval_benchmark"},
            mem_limit="1500m",
            nano_cpus=2_000_000_000,
            shm_size="256m",
        )
        try:
            container.reload()
            port = container.attrs["NetworkSettings"]["Ports"]["5432/tcp"][0]["HostPort"]
            uri = (
                f"postgresql://postgres:{password}@127.0.0.1:{port}/retrieval_benchmark"
                "?hostaddr=127.0.0.1&connect_timeout=3"
            )
            conninfo = make_conninfo(uri, connect_timeout=3)
            for attempt in range(60):
                try:
                    with psycopg.connect(conninfo) as connection:
                        connection.execute("SELECT 1")
                    break
                except psycopg.OperationalError:
                    if attempt == 59:
                        raise RuntimeError("disposable PostgreSQL failed to start") from None
                    sleep(0.5)
            yield uri, conninfo, container
        finally:
            container.remove(force=True, v=True)


def terms(group):
    subjects, subjects_detail = [part.split() for part in VOCABULARY]
    return f"{subjects[group % 8]} {subjects_detail[group // 8]}"


def query_id(group, filtered):
    return f"{terms(group)} {'workshop' if filtered else 'record'}"


def fixture_text(group, topic, n):
    return (
        f"The {terms(group)} procedure was validated in the {topic}."
        f" Synthetic record {n} lists acceptable operating conditions."
    )


def axis(group, similarity=1.0, variant=0):
    values = [0.0] * DIMENSIONS
    values[group] = similarity
    values[CLUSTERS + variant] = sqrt(1 - similarity**2)
    return values


class FixtureProvider:
    model_id = IDENTITY
    dimensions = DIMENSIONS

    def __init__(self):
        self.vectors = {query_id(g, f): axis(g) for g in range(CLUSTERS) for f in (False, True)}
        self.vectors.update(
            {f"Synthetic candidate probe {n}": axis(n % CLUSTERS) for n in range(50)}
        )
        self.vectors[fixture_text(0, "workshop", 0)] = axis(0)

    async def embed(self, texts):
        return [self.vectors[text] for text in texts]


def noise_vectors():
    rng = random.Random(179)  # noqa: S311 - reproducible synthetic fixtures
    # Each distractor has a bounded cluster contribution and a dense, deterministic noise tail.
    # The tail is kept orthogonal to the dedicated boundary coordinates used by gold records.
    for _ in range(8192):
        noise = [rng.gauss(0, 1) for _ in range(DIMENSIONS - CLUSTERS - 8)]
        norm = sqrt(sum(value**2 for value in noise))
        similarity = rng.uniform(0.25, 0.62)
        amplitude = sqrt(1 - similarity**2) / norm
        yield similarity, ",".join(f"{amplitude * value:.6f}" for value in noise)


def bulk_load(conn, tails, first, last):
    with conn.cursor().copy(INSERT) as copy:
        for n in range(first, last):
            group = n % CLUSTERS
            probe = n // CLUSTERS
            rare = probe < 4 or (probe + group * 7) % 97 == 0
            topic = "workshop" if rare else "general"
            status = "superseded" if probe >= 8 and n % 23 == 0 else "current"
            model = "previous-model" if probe >= 8 and n % 31 == 0 else IDENTITY
            state = "pending" if probe >= 8 and n % 29 == 0 else "ready"
            content = fixture_text(group, topic, n)
            normalized = normalize_content(content)
            if probe < 8:
                # Near-threshold positives and negatives, including identical distances.
                similarity = (0.95, 0.95, 0.65_1, 0.64_9, 0.66, 0.65_1, 0.64_9, 0.64)[probe]
                embedding = json.dumps(axis(group, similarity, probe), separators=(",", ":"))
            else:
                similarity, tail = tails[n % len(tails)]
                prefix = ["0"] * (CLUSTERS + 8)
                prefix[group] = f"{similarity:.6f}"
                embedding = f"[{','.join(prefix)},{tail}]" if state == "ready" else None
            copy.write_row(
                (
                    UUID(int=n + 1),
                    content,
                    normalized,
                    content_hash(normalized),
                    "external_fact",
                    "user",
                    status,
                    0.95,
                    [topic],
                    "normal",
                    state,
                    model,
                    embedding,
                    1,
                )
            )
    conn.execute(
        "INSERT INTO assertion_sources (id, assertion_id, url, title) "
        "SELECT id, id, 'https://benchmark.invalid/' || id, 'Synthetic service manual' "
        "FROM assertions WHERE id > %s AND id <= %s AND get_byte(uuid_send(id), 15) %% 4 = 1",
        (UUID(int=first), UUID(int=last)),
    )


@dataclass
class Sample:
    statements: dict = field(default_factory=dict)
    sql_ms: float = 0.0
    sql_calls: int = 0
    account_ms: float = 0.0
    embedding_ms: float = 0.0


SAMPLE = ContextVar("sample", default=None)
USE_ANN = ContextVar("use_ann", default=False)


def statement_kind(statement):
    if "ORDER BY assertions.embedding <=>" in statement:
        return "candidate" if "assertions.content_hash !=" in statement else "vector"
    if "ts_rank_cd(" in statement:
        return "lexical"
    if "WHERE assertions.id =" in statement:
        return "fetch"
    return None


def ann_sql(statement):
    # Give HNSW a pure distance ORDER BY inside LIMIT, then deterministically sort the
    # returned pool. Ties at the inner limit can still change membership, so measure recall.
    before, found, after = statement.rpartition(", assertions.id")
    if not found or not after.strip().startswith("LIMIT"):
        raise ValueError("the app's distance/ID ordering changed")
    # Only SQLAlchemy's compiled statement is rewritten. All values remain bound parameters.
    return f"SELECT * FROM ({before}{after}) AS pool ORDER BY distance, id"  # noqa: S608


def install_probe(database):
    event.listen(database.engine.sync_engine, "before_cursor_execute", before_cursor, retval=True)

    @event.listens_for(database.engine.sync_engine, "after_cursor_execute")
    def after(_conn, _cursor, _statement, _params, context, _executemany):
        sample = SAMPLE.get()
        if sample is not None:
            sample.sql_ms += (perf_counter() - context.retrieval_probe_start) * 1000
            sample.sql_calls += 1


def before_cursor(_conn, _cursor, statement, params, context, _executemany):
    kind = statement_kind(statement)
    if USE_ANN.get() and kind in {"vector", "candidate"}:
        statement = ann_sql(statement)
    if (sample := SAMPLE.get()) is not None:
        if kind:
            sample.statements.setdefault(kind, (statement, params))
        context.retrieval_probe_start = perf_counter()
    return statement, params


class TimedSearch(SearchService):
    async def _account(self, *args, **kwargs):
        started = perf_counter()
        await super()._account(*args, **kwargs)
        if (sample := SAMPLE.get()) is not None:
            sample.account_ms += (perf_counter() - started) * 1000


class TimedProvider(FixtureProvider):
    async def embed(self, texts):
        started = perf_counter()
        vectors = await super().embed(texts)
        if (sample := SAMPLE.get()) is not None:
            sample.embedding_ms += (perf_counter() - started) * 1000
        return vectors


def latency(values):
    ordered = sorted(values)
    return {f"p{p}_ms": round(ordered[ceil(len(ordered) * p / 100) - 1], 3) for p in (50, 95, 99)}


def metric_totals():
    return {
        f"{metric.labels['mode']}.{metric.name.rsplit('_', 1)[-1]}": metric.value
        for family in SEARCH_LATENCY.collect()
        for metric in family.samples
        if metric.name.endswith(("_count", "_sum"))
    }


def explain(conn, captured):
    statement, params = captured
    # Captured statements contain only generated vectors and text. Strip those constants
    # from the report so plans stay readable and small.
    plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, params).fetchone()[
        0
    ][0]

    def clean(node):
        fields = (
            "Node Type",
            "Index Name",
            "Relation Name",
            "Plan Rows",
            "Actual Rows",
            "Actual Loops",
            "Actual Total Time",
            "Rows Removed by Filter",
            "Sort Key",
            "Sort Method",
            "Order By",
            "Shared Hit Blocks",
            "Shared Read Blocks",
            "Shared Dirtied Blocks",
            "I/O Read Time",
            "Shared I/O Read Time",
        )
        result = {key: node[key] for key in fields if key in node}
        for key in ("Sort Key", "Order By"):
            if key in result:
                expressions = result[key]
                if isinstance(expressions, str):
                    expressions = [expressions]
                result[key] = [
                    re.sub(r"'\[[^']+\]'::vector", "<query vector>", item) for item in expressions
                ]
        if "Plans" in node:
            result["Plans"] = [clean(child) for child in node["Plans"]]
        return result

    return {
        "planning_ms": plan["Planning Time"],
        "execution_ms": plan["Execution Time"],
        "plan": clean(plan["Plan"]),
    }


def relations(conn):
    return dict(
        conn.execute(
            "SELECT relname, pg_relation_size(oid) FROM pg_class WHERE relname IN "
            "('assertions','assertion_sources') OR oid IN (SELECT indexrelid FROM pg_index "
            "WHERE indrelid IN ('assertions'::regclass,'assertion_sources'::regclass))"
        )
    )


def stats(container):
    data = container.stats(stream=False, one_shot=True)
    memory = data["memory_stats"]
    current = memory.get("usage")
    peak_file = container.exec_run(["cat", "/sys/fs/cgroup/memory.peak"])
    peak = int(peak_file.output) if peak_file.exit_code == 0 else memory.get("max_usage")
    return data["cpu_stats"]["cpu_usage"]["total_usage"] / 1e9, current, peak


def ndcg(indices, truth):
    actual = sum(1 / log2(i + 2) for i, index in enumerate(indices[:K]) if index in truth)
    ideal = sum(1 / log2(i + 2) for i in range(min(len(truth), K)))
    return actual / ideal


def candidate_text(count):
    return [f"Synthetic candidate probe {n}" for n in range(count)]


def hit_ids(page):
    return [item.assertion.id.int for item in page.results]


def candidate_ids(page):
    return [{match.id.int for match in row.matches if not match.exact} for row in page.results]


def migrate(url):
    config = Config("alembic.ini")
    engine = create_engine(async_database_url(url), hide_parameters=True)
    try:
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()


class Benchmark:
    def __init__(self, url, conninfo, container, samples):
        self.url = url
        self.conninfo = conninfo
        self.container = container
        self.samples = samples
        self.tails = list(noise_vectors())

    async def phase(self, conn, size, mode, exact=None):
        database = Database(self.url)
        install_probe(database)
        settings = Settings(
            environment="test",
            database_url=self.url,
            embeddings_enabled=True,
            embedding_model=MODEL,
            usage_tracking_enabled=True,
            _env_file=None,
        )
        hybrid = TimedSearch(database.sessions, settings, TimedProvider())
        text_search = TimedSearch(database.sessions, settings, None)
        conn.execute("SET hnsw.ef_search = 100")
        conn.execute("SET hnsw.iterative_scan = strict_order")
        outputs, plans, quality = {}, {}, {}
        token = USE_ANN.set(mode == "ann")

        async def search(group, filtered, service=hybrid, **kwargs):
            filters = SearchFilters(topics=["workshop"]) if filtered else SearchFilters()
            return await service.search(query_id(group, filtered), filters, limit=K, **kwargs)

        async def one(call):
            sample = Sample()
            marker = SAMPLE.set(sample)
            try:
                started = perf_counter()
                result = await call()
                elapsed = (perf_counter() - started) * 1000
                started = perf_counter()
                result.model_dump_json()
                serialization = (perf_counter() - started) * 1000
                return elapsed, serialization, result, sample
            finally:
                SAMPLE.reset(marker)

        async def record(name, call: Callable, *, first_page=False):
            # First invocation, then a second sample after warming the same path. The other
            # warm samples vary query groups on the same corpus.
            first = await one(lambda: call(0))
            await one(lambda: call(0))
            series = [await one(lambda n=n: call(n % CLUSTERS)) for n in range(self.samples)]
            total = sum(row[0] for row in series)
            outputs[name] = {
                **latency([row[0] for row in series]),
                "first_ms": round(first[0], 3),
                "operations_per_s": round(self.samples * 1000 / total, 2),
                "mean_serialization_ms": round(mean(row[1] for row in series), 3),
                "mean_driver_sql_ms": round(mean(row[3].sql_ms for row in series), 3),
                "mean_sql_calls": mean(row[3].sql_calls for row in series),
                "mean_accounting_ms": round(mean(row[3].account_ms for row in series), 3),
                "mean_embedding_lookup_ms": round(mean(row[3].embedding_ms for row in series), 3),
            }
            plans[name] = {
                kind: explain(conn, query) for kind, query in first[3].statements.items()
            }
            if first_page:
                return first
            return None

        async def vector_results(label, captured):
            statement, params = captured
            times = []
            for _ in range(self.samples):
                start = perf_counter()
                conn.execute(statement, params).fetchall()
                times.append((perf_counter() - start) * 1000)
            outputs[label] = {**latency(times), "operations_per_s": round(1000 / mean(times), 2)}

        try:
            before = stats(self.container)
            metrics_before = metric_totals()
            await record("fetch", lambda g: hybrid.get(UUID(int=g + 1)))
            for filtered in (False, True):
                label = "filtered" if filtered else "unfiltered"
                await record(f"lexical_{label}", lambda g, f=filtered: search(g, f, text_search))
                first = await record(
                    f"hybrid_{label}", lambda g, f=filtered: search(g, f), first_page=True
                )
                await vector_results(f"vector_{label}", first[3].statements["vector"])
                cursors = [
                    (g, cursor)
                    for g in range(CLUSTERS)
                    if (cursor := (await search(g, filtered)).next_cursor) is not None
                ]
                if cursors:

                    async def next_page(n, f=filtered, pages=cursors):
                        group, cursor = pages[n % len(pages)]
                        return await search(group, f, cursor=cursor)

                    await record(f"page2_{label}", next_page)
                outputs.setdefault(f"page2_{label}", {})["available_cases"] = len(cursors)

                evaluations = []
                exact_queries = []
                for g in range(CLUSTERS):
                    _, _, page, sample = await one(lambda g=g, f=filtered: search(g, f))
                    sql_query, params = sample.statements["vector"]
                    pool = [row[0].int for row in conn.execute(sql_query, params)]
                    hits = hit_ids(page)
                    second = (
                        hit_ids(await search(g, filtered, cursor=page.next_cursor))
                        if page.next_cursor is not None
                        else []
                    )
                    truth = {g + 1 + CLUSTERS * n for n in range(4)}
                    evaluations.append(
                        (len(truth.intersection(hits)) / len(truth), ndcg(hits, truth))
                    )
                    exact_queries.append((pool, hits, second))
                quality[label] = {
                    "hybrid_recall_at_10": mean(row[0] for row in evaluations),
                    "hybrid_ndcg_at_10": mean(row[1] for row in evaluations),
                    "query_count": len(evaluations),
                    "missing_second_pages": sum(not row[2] for row in exact_queries),
                    "pagination_overlap": sum(
                        len(set(row[1]) & set(row[2])) for row in exact_queries
                    ),
                }
                if exact:
                    baseline = exact[label]
                    quality[label].update(
                        {
                            "vector_recall_at_10": mean(
                                len(set(got[0][:K]) & set(want[0][:K])) / K
                                for got, want in zip(exact_queries, baseline, strict=True)
                            ),
                            "full_pool_recall": mean(
                                len(set(got[0]) & set(want[0])) / len(want[0])
                                for got, want in zip(exact_queries, baseline, strict=True)
                            ),
                            "page2_exact_overlap": mean(
                                len(set(got[2]) & set(want[2])) / K
                                for got, want in zip(exact_queries, baseline, strict=True)
                            ),
                        }
                    )
                quality[label]["rows"] = exact_queries

            for count in (1, 10, 50):
                await record(
                    f"check_{count}", lambda _g, n=count: hybrid.check_candidates(candidate_text(n))
                )
            page = await hybrid.check_candidates(candidate_text(50), limit=5)
            matches = candidate_ids(page)
            known = [
                {n % CLUSTERS + 1 + CLUSTERS * probe for probe in (0, 1, 2, 4, 5)}
                for n in range(50)
            ]
            expected = exact["duplicates"] if exact else known
            quality["duplicates"] = {
                "returned": sum(map(len, matches)),
                "false_negatives": sum(
                    len(want - got) for got, want in zip(matches, expected, strict=True)
                ),
                "false_positives": sum(
                    len(got - want) for got, want in zip(matches, expected, strict=True)
                ),
                "rows": matches,
            }
            exact_duplicate = await hybrid.check_candidates([fixture_text(0, "workshop", 0)])
            quality["duplicates"]["exact_hash_match"] = any(
                hit.exact and hit.id.int == 1 for hit in exact_duplicate.results[0].matches
            )

            # Mixed workload: a separate connection commits a small batch while four readers
            # use the application service. Insert only synthetic rows that cannot affect the probes.
            async def writer():
                return await asyncio.to_thread(self.write_probe, size)

            start = perf_counter()
            mixed = await asyncio.gather(
                *(self.read_lane(one, search, lane) for lane in range(4)), writer()
            )
            writes = mixed[-1]
            reads = [item for lane in mixed[:-1] for item in lane]
            mixed_ms = (perf_counter() - start) * 1000
            after = stats(self.container)
            metrics_after = metric_totals()
            return {
                "latency": outputs,
                "plans": plans,
                "quality": quality,
                "mixed": {
                    **latency(reads),
                    "reads": len(reads),
                    "writes": 100,
                    "reads_per_s": round(len(reads) * 1000 / mixed_ms, 2),
                    "commit_insert_ms": writes,
                },
                "resources": {
                    "db_cpu_s": round(after[0] - before[0], 3),
                    "db_memory_bytes": after[1],
                    "container_peak_bytes": after[2],
                    "client_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    "relation_bytes": relations(conn),
                },
                "observability_delta": {
                    key: round(value - metrics_before.get(key, 0), 6)
                    for key, value in metrics_after.items()
                },
            }
        finally:
            USE_ANN.reset(token)
            await database.close()

    async def read_lane(self, one, search, lane):
        result = []
        for n in range(self.samples):
            sample = await one(lambda n=n: search((n + lane) % CLUSTERS, bool(n % 2)))
            result.append(sample[0])
        return result

    def write_probe(self, size):
        with psycopg.connect(self.conninfo) as conn:
            first = size + 1_000_000
            start = perf_counter()
            bulk_load(conn, self.tails, first, first + 100)
            conn.commit()
            elapsed = (perf_counter() - start) * 1000
            conn.execute("DELETE FROM assertions WHERE id > %s", (UUID(int=first),))
        return round(elapsed, 3)

    async def run(self, sizes, ann_sizes, on_result):
        with psycopg.connect(self.conninfo, autocommit=True) as conn:
            previous = 0
            for size in sizes:
                print(f"{size}: loading synthetic assertions", flush=True)
                with conn.transaction():
                    bulk_load(conn, self.tails, previous, size)
                conn.execute("VACUUM (ANALYZE) assertions")
                conn.execute("ANALYZE assertion_sources")
                print(f"{size}: exact workload", flush=True)
                exact = await self.phase(conn, size, "exact")
                exact_rows = {key: metrics.pop("rows") for key, metrics in exact["quality"].items()}
                result = {"assertions": size, "exact": exact}
                if size in ann_sizes:
                    print(f"{size}: building HNSW", flush=True)
                    start = perf_counter()
                    conn.execute(
                        f"CREATE INDEX {INDEX} ON assertions USING hnsw "
                        "(embedding vector_cosine_ops) WITH (m=8, ef_construction=32)"
                    )
                    result["index_build_ms"] = round((perf_counter() - start) * 1000, 3)
                    conn.execute("ANALYZE assertions")
                    for label in ("hybrid_unfiltered", "hybrid_filtered", "check_50"):
                        # Representative baseline SQL replay with the index installed, preserving
                        # the original ORDER BY distance, id.
                        result.setdefault("index_only_plans", {})[
                            label
                        ] = await self.index_only_plan(conn, label)
                    print(f"{size}: HNSW workload", flush=True)
                    result["ann"] = await self.phase(conn, size, "ann", exact_rows)
                    for metrics in result["ann"]["quality"].values():
                        metrics.pop("rows")
                    conn.execute(f"DROP INDEX {INDEX}")
                on_result(result)
                previous = size

    async def index_only_plan(self, conn, label):
        database = Database(self.url)
        install_probe(database)
        settings = Settings(
            environment="test",
            database_url=self.url,
            embeddings_enabled=True,
            embedding_model=MODEL,
            usage_tracking_enabled=False,
            _env_file=None,
        )
        service = TimedSearch(database.sessions, settings, TimedProvider())
        sample = Sample()
        token = SAMPLE.set(sample)
        try:
            if label == "check_50":
                await service.check_candidates(candidate_text(1))
                kind = "candidate"
            else:
                filtered = label == "hybrid_filtered"
                await service.search(
                    query_id(0, filtered),
                    SearchFilters(topics=["workshop"] if filtered else []),
                    limit=K,
                )
                kind = "vector"
            return explain(conn, sample.statements[kind])
        finally:
            SAMPLE.reset(token)
            await database.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=SIZES)
    parser.add_argument("--ann-sizes", nargs="*", type=int, default=(5_000, 50_000, 250_000))
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sizes = sorted(set(args.sizes))
    if not 1024 <= min(sizes) <= max(sizes) <= 1_000_000 or not 1 <= args.samples <= 1000:
        parser.error("sizes must be between 1024 and 1000000, and samples between 1 and 1000")
    with disposable_database() as (url, conninfo, container):
        migrate(url)
        with psycopg.connect(conninfo) as conn:
            metadata = conn.execute(
                "SELECT version(), (SELECT extversion FROM pg_extension WHERE extname='vector'), "
                "(SELECT version_num FROM alembic_version)"
            ).fetchone()
            indexes = dict(
                conn.execute(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE tablename='assertions' ORDER BY indexname"
                )
            )
        result = {
            "revision": subprocess.check_output(
                ["/usr/bin/git", "rev-parse", "HEAD"], text=True
            ).strip(),
            "image": IMAGE,
            "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "postgresql": metadata[0],
            "pgvector": metadata[1],
            "migration": metadata[2],
            "assertion_indexes": indexes,
            "host": {
                "architecture": platform.machine(),
                "logical_cpus": os.cpu_count(),
                "python": platform.python_version(),
            },
            "database_limits": {"cpu": 2, "memory_bytes": 1_572_864_000},
            "configuration": {
                "shared_buffers": "128MB",
                "maintenance_work_mem": "768MB",
                "max_parallel_maintenance_workers": 0,
                "track_io_timing": True,
                "ann_m": 8,
                "ann_ef_construction": 32,
                "ann_ef_search": 100,
                "ann_iterative_scan": "strict_order",
            },
            "samples_per_operation": args.samples,
            "results": [],
        }

        def append(row):
            result["results"].append(row)
            args.output.write_text(json.dumps(result, indent=2) + "\n")

        asyncio.run(
            Benchmark(url, conninfo, container, args.samples).run(sizes, args.ann_sizes, append)
        )


if __name__ == "__main__":
    main()
