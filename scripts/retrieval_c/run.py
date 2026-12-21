"""Disposable PostgreSQL runner, synthetic fixtures only. No production DSN accepted."""

import argparse
import asyncio
import hashlib
import json
import resource
import time
from collections import defaultdict
from pathlib import Path
from statistics import median
from unittest.mock import patch

import numpy as np
import psycopg
from scripts.retrieval_c.fixtures import growth, independent, public
from scripts.retrieval_c.prototype import P, cues, rerank, retrieve
from scripts.retrieval_c.syntax import identifiers
from sqlalchemy import create_engine

from knowledge_vault.config import Settings
from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.persistence.database import Database
from knowledge_vault.services.ranking import reciprocal_rank_fusion
from knowledge_vault.services.search import SearchService

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DB = "kv_stage_c"
CACHE_SHA = (
    "1565e9ae03c680530e0b064315ae9165498df8c8bf2a0d45cb93a9e9e96e0836",
    "259649342ad3a75e6cbe091cc845af6c67c3ee33ab1d154cd71031a401ac66ce",
)


def load_vectors(paths):
    vectors = {}
    for path, digest in zip(paths, CACHE_SHA, strict=True):
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("unexpected cache SHA256")
        with np.load(path, allow_pickle=False) as z:
            if z["v"].shape != (len(z["k"]), 384) or not np.isfinite(z["v"]).all():
                raise ValueError("bad vectors")
            vectors.update({str(q): v.tolist() for q, v in zip(z["k"], z["v"], strict=True)})
    return vectors


def seed(pg, engine, records, vectors):
    # Fresh named DB and explicit CLI authorization checked before any writes.
    # No product schema modification: only synthetic rows and separate disposable projection.
    with pg.cursor() as cur:
        cur.execute("TRUNCATE assertions CASCADE")
        with cur.copy(
            "COPY assertions (id,content,normalized_content,content_hash,kind,origin,status,"
            "confidence,topics,sensitivity,valid_to,confirmation_count,embedding_state,"
            "embedding_model,embedding) FROM STDIN"
        ) as copy:
            for r in records:
                v = vectors.get(r.content)
                copy.write_row(
                    (
                        r.id,
                        r.content,
                        r.content.casefold(),
                        hashlib.sha256(r.content.encode()).hexdigest(),
                        r.kind,
                        "user",
                        r.status,
                        1.0,
                        list(r.topics),
                        r.sensitivity,
                        r.valid_to,
                        1,
                        "ready" if v is not None else "pending",
                        MODEL if v is not None else None,
                        str(v) if v is not None else None,
                    )
                )
        cur.execute("TRUNCATE kv_c_projection_v1")
        with cur.copy(
            "COPY kv_c_projection_v1 (id,cues,topic_cues,identifiers) FROM STDIN"
        ) as copy:
            for r in records:
                copy.write_row(
                    (r.id, cues(r.content), cues(" ".join(r.topics)), identifiers(r.content))
                )
        cur.execute("ANALYZE assertions")
        cur.execute("ANALYZE kv_c_projection_v1")
    pg.commit()
    return sum(r.content in vectors for r in records)


def metric(result, q, order=None):
    from math import log2

    ranked = result.ranked if order is None else order
    top = ranked[:5]
    gold = set(q.required)
    gain = sum(1 / log2(i + 2) for i, x in enumerate(ranked[:10]) if x in gold)
    ideal = sum(1 / log2(i + 2) for i in range(min(10, len(gold))))
    return {
        "decision1": int(bool(q.decision and ranked and ranked[0] == q.decision)),
        "decision3": int(q.decision in ranked[:3]),
        "decision5": int(q.decision in top),
        "decision10": int(q.decision in ranked[:10]),
        "decision25": int(q.decision in ranked[:25]),
        "complete5": int(bool(gold) and gold.issubset(top)),
        "complete_pool": int(bool(gold) and gold.issubset(result.pool)),
        "decision_pool": int(q.decision in result.pool),
        "mrr25": next((1 / (i + 1) for i, x in enumerate(ranked[:25]) if x == q.decision), 0),
        "ndcg10": gain / ideal if ideal else 0,
        "candidate_nonempty": int(bool(ranked)),
        "irrelevant_top5_count": sum(x not in gold for x in top),
        "returned_top5_count": len(top),
        "literal_match_nonempty": int(bool(result.literal_matches)),
        "single_literal_row": int(result.single_literal_row),
        "multiple_literal_rows": int(result.literal_count_lower_bound > 1),
        "abstained_proxy": int(not result.literal_matches),
        "text": len(result.text),
        "semantic": len(result.semantic),
        "pool_size": len(result.pool),
        "sql": result.sql,
        "raw_candidate_sql_rows": result.raw_sql_rows,
        "cached_query": int(not result.degraded),
    }


def summarize(rows):
    report = {}
    for key, vals in rows.items():
        times = sorted(v[1] for v in vals)
        n = len(vals)
        report[key] = {
            "n": n,
            **{k: round(sum(v[0][k] for v in vals) / n, 5) for k in vals[0][0]},
            "median_ms": round(median(times), 2),
            "p95_ms": round(times[(95 * n - 1) // 100], 2),
        }
    return report


def evaluate(engine, records, queries, vectors, arms, *, filters=None):
    filters = filters or SearchFilters()
    rows = defaultdict(list)
    with engine.connect() as conn:
        for q in queries:
            for arm in arms:
                start = time.perf_counter()
                r = retrieve(conn, q.text, vectors.get(q.text), filters, MODEL, arm)
                assert len(r.text) + len(r.semantic) <= 100
                elapsed = (time.perf_counter() - start) * 1000
                rows[f"{arm}/{q.family}"].append((metric(r, q), elapsed))
                if arm == "topic":
                    started = time.perf_counter()
                    fixed_rank = rerank(conn, q.text, r, filters)
                    fixed_elapsed = (time.perf_counter() - started) * 1000
                    assert set(fixed_rank) == r.pool
                    rows[f"intent_fixed/{q.family}"].append(
                        (metric(r, q, fixed_rank), elapsed + fixed_elapsed)
                    )
    return summarize(rows)


class Cached:
    dimensions = 384
    model_id = MODEL

    def __init__(self, vectors):
        self.vectors = vectors

    async def embed(self, texts):
        return [self.vectors[t] for t in texts]


async def service_control(url, engine, vectors, queries):
    db = Database(url)
    settings = Settings(
        _env_file=None, environment="test", database_url=url, usage_tracking_enabled=False
    )
    service = SearchService(db.sessions, settings, Cached(vectors))
    captured = {}

    def capture(text, semantic):
        captured.update(text=text, semantic=semantic)
        return reciprocal_rank_fusion(text, semantic)

    out = []
    with (
        patch("knowledge_vault.services.search.reciprocal_rank_fusion", capture),
        engine.connect() as conn,
    ):
        for q in queries:
            start = time.perf_counter()
            page = await service.search(
                q.text, limit=10, purpose="maintenance", include_related=False
            )
            elapsed = (time.perf_counter() - start) * 1000
            component = retrieve(conn, q.text, vectors.get(q.text), SearchFilters(), MODEL)
            assert captured["text"] == component.text and captured["semantic"] == component.semantic
            assert [h.assertion.id for h in page.results] == component.ranked[:10]
            out.append(elapsed)
    await db.close()
    return {
        "matched": len(out),
        "median_ms": median(out),
        "p95_ms": sorted(out)[(95 * len(out) - 1) // 100],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cache", type=Path, nargs=2, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        raise ValueError("loopback port required")
    vectors = load_vectors(args.cache)
    url = f"postgresql://agent@127.0.0.1:{args.port}/{DB}"
    engine = create_engine(
        url.replace("postgresql://", "postgresql+psycopg://"), hide_parameters=True
    )
    pg = psycopg.connect(url)
    with pg.cursor() as c:
        c.execute(
            "SELECT current_database(), (SELECT version_num FROM alembic_version), "
            "(SELECT count(*) FROM assertions), version(), "
            "(SELECT extversion FROM pg_extension WHERE extname='vector')"
        )
        db, schema, n, version, vector_version = c.fetchone()
        if db != DB or schema != "0008_ingestion_identity" or n:
            raise ValueError("requires empty disposable named schema 0008 database")
    pg.commit()
    P.create(engine, checkfirst=False)
    report = {
        "db_version": version,
        "pgvector": vector_version,
        "cache_sha256": CACHE_SHA,
        "results": {},
    }
    start = time.perf_counter()
    for dataset, (records, queries) in [
        ("public", public()),
        ("independent_degraded", independent()),
    ]:
        n = seed(pg, engine, records, vectors)
        report["results"][dataset] = {
            "rows": len(records),
            "ready": n,
            "metrics": evaluate(engine, records, queries, vectors, ("baseline", "morph", "topic")),
        }
        if dataset == "public":
            report["public_control"] = asyncio.run(service_control(url, engine, vectors, queries))
        args.report.write_text(json.dumps(report, indent=2))
        print(dataset, n, flush=True)
    for fixed in (False, True):
        for density in (0, 145) if args.quick else (0, 1, 3, 5, 10, 20, 50, 100, 145):
            records, queries = growth(density, fixed)
            if not all(r.content in vectors for r in records):
                raise ValueError("missing real growth record vector")
            # Exact IDs run only at endpoints; missing cached query vectors counted separately.
            if density not in (0, 145):
                queries = [q for q in queries if q.family != "exact"]
            n = seed(pg, engine, records, vectors)
            name = f"{'fixed' if fixed else 'growing'}_{density}"
            report["results"][name] = {
                "rows": len(records),
                "ready": n,
                "metrics": evaluate(
                    engine, records, queries, vectors, ("baseline", "morph", "topic")
                ),
            }
            if not fixed and density in (0, 145):
                report[f"service_control_{density}"] = asyncio.run(
                    service_control(url, engine, vectors, queries[:12])
                )
            args.report.write_text(json.dumps(report, indent=2))
            print(name, n, flush=True)
    report["runtime"] = {
        "wall_s": time.perf_counter() - start,
        "process_cpu_s": time.process_time(),
        "max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }
    args.report.write_text(json.dumps(report, indent=2))
    pg.close()
    engine.dispose()


if __name__ == "__main__":
    main()
