"""Independent constraint, ranking and matched-formulation diagnostics for #187."""

import argparse
import asyncio
import json
import random
from dataclasses import replace
from pathlib import Path

import psycopg
from scripts.retrieval_c.fixtures import growth, independent, public
from scripts.retrieval_c.prototype import P, Result, retrieve
from scripts.retrieval_c.run import DB, MODEL, Cached, evaluate, load_vectors, metric, seed
from scripts.retrieval_c.strict_delta import independent_constraints, public_real_scope
from sqlalchemy import create_engine

from knowledge_vault.config import Settings
from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.persistence.database import Database
from knowledge_vault.services.search import SearchService


def filters_test(engine, records, queries, vectors):
    report = {}
    target = records[0].id
    with engine.connect() as conn:
        for arm in ("baseline", "morph", "topic"):
            rank = []
            for q in queries[:8]:
                r = retrieve(conn, q.text, vectors[q.text], SearchFilters(), MODEL, arm)
                rank.append(r.ranked.index(target) + 1 if target in r.ranked else None)
            absent = retrieve(
                conn, queries[8].text, vectors[queries[8].text], SearchFilters(), MODEL, arm
            )
            excluded = retrieve(
                conn, queries[9].text, vectors[queries[9].text], SearchFilters(), MODEL, arm
            )
            report[arm] = {
                "public_ranks": rank,
                "absent_candidates": len(absent.pool),
                "excluded_target": target in excluded.pool,
            }
        # Every candidate path (strict, relaxed, vector, combined) sees canonical scope.
        filters = SearchFilters(
            topics=["fixture"], sensitivities=["normal"], valid_at="2025-01-01T00:00:00Z"
        )
        expected = {
            r.id
            for r in records
            if r.status == "current"
            and r.sensitivity == "normal"
            and r.valid_to is None
            and "fixture" in r.topics
        }
        paths = {q.text: vectors[q.text] for q in queries[:8]}
        # An explicit phrase without its real vector must use genuine degraded mode.
        paths['"пакет семечек"'] = None
        paths["воробьи OR семечки"] = None
        paths["воробьи AND кормушка"] = None
        paths["воробьи NOT проса"] = None
        for arm in ("baseline", "morph", "topic"):
            violations = 0
            for q, v in paths.items():
                for query_vector in ((v, None) if v is not None else (None,)):
                    r = retrieve(conn, q, query_vector, filters, MODEL, arm)
                    violations += len(r.pool - expected)
                    if arm != "baseline" and q in [query.text for query in queries[:8]]:
                        assert target in r.text and target in r.pool
                        if query_vector is not None:
                            assert target in r.semantic
            report[arm]["filter_violations"] = violations
        report["scope_queries_per_arm"] = sum(2 if v is not None else 1 for v in paths.values())
    return report


async def page_control(url, vectors):
    db = Database(url)
    service = SearchService(
        db.sessions,
        Settings(
            _env_file=None, environment="test", database_url=url, usage_tracking_enabled=False
        ),
        Cached(vectors),
    )
    q = "воробьи"
    full = await service.search(q, limit=10, purpose="maintenance", include_related=False)
    first = await service.search(q, limit=5, purpose="maintenance", include_related=False)
    second = await service.search(
        q, limit=5, cursor=first.next_cursor, purpose="maintenance", include_related=False
    )
    assert [x.assertion.id for x in full.results] == [
        x.assertion.id for x in first.results + second.results
    ]
    await db.close()
    return {
        "baseline_cursor_pages_equal": True,
        "page_size": 5,
        "prototype_cursor": "not implemented; lab results are fixed ordered pool only",
    }


def special_checks(engine, records, queries, vectors):
    normal = SearchFilters(sensitivities=["normal"], valid_at="2025-01-01T00:00:00Z")
    expected = {
        r.id
        for r in records
        if r.status == "current" and r.sensitivity == "normal" and r.valid_to is None
    }
    target = records[0].id
    report = {}
    with engine.connect() as conn:
        for arm in ("baseline", "morph", "topic"):
            res = retrieve(conn, "AZR-732", None, normal, MODEL, arm)
            odd = retrieve(conn, "AZR-73", None, normal, MODEL, arm)
            wrong_case = retrieve(conn, "azr-732", None, normal, MODEL, arm)
            phrase = retrieve(conn, '"mountain stargazing"', None, normal, MODEL, arm)
            exclusion = retrieve(conn, "telescope -cheaper", None, normal, MODEL, arm)
            boolean = retrieve(conn, "telescope OR kiln", None, normal, MODEL, arm)
            mixed = retrieve(conn, "telescope AND stargazing", None, normal, MODEL, arm)
            alias_hit = retrieve(
                conn,
                "starwatch",
                None,
                SearchFilters(topics=["starwatch"]),
                MODEL,
                arm,
                aliases={"starwatch": "stargazing"},
            )
            expected_alias = {r.id for r in records if "stargazing" in r.topics}
            report[arm] = {
                "alias_candidates": len(alias_hit.pool),
                "alias_scope_violations": len(alias_hit.pool - expected_alias),
                "collision_candidates": len(res.pool),
                "collision_target_rank": res.ranked.index(target) + 1
                if target in res.ranked
                else None,
                "partial_id_candidates": len(odd.pool),
                "case_variant_candidates": len(wrong_case.pool),
                "phrase_violations": sum(
                    "mountain stargazing" not in r.content for r in records if r.id in phrase.pool
                ),
                "exclusion_violations": sum(
                    "cheaper" in r.content for r in records if r.id in exclusion.pool
                ),
                "or_candidates": len(boolean.pool),
                "and_candidates": len(mixed.pool),
                "filter_violations": sum(
                    len(x.pool - expected)
                    for x in (res, odd, wrong_case, phrase, exclusion, boolean, mixed)
                ),
            }
    return report


def multi(engine, queries, vectors):
    # Manual matched natural language query pairs supplied by fixture/evaluation, not operational
    # translation or generated rewrites. Equal total per-channel depth (50), but 2 vectors vs 1.
    grouped = {}
    for i in range(0, len(queries), 6):
        g = {q.family: q for q in queries[i : i + 6]}
        grouped[i] = g
    stats = {}
    with engine.connect() as conn:
        for family in ("en", "pl"):
            values = []
            eligibility = []
            for g in grouped.values():
                q = g["ru"]
                a = retrieve(conn, q.text, vectors[q.text], SearchFilters(), MODEL, "baseline")
                eligibility.append(a)
                if a.text:
                    continue
                left = retrieve(
                    conn, q.text, vectors[q.text], SearchFilters(), MODEL, "baseline", depth=25
                )
                right = retrieve(
                    conn,
                    g[family].text,
                    vectors[g[family].text],
                    SearchFilters(),
                    MODEL,
                    "baseline",
                    depth=25,
                )
                scores = {}
                for r in (left, right):
                    for i, uid in enumerate(r.ranked):
                        scores[uid] = scores.get(uid, 0) + 1 / (61 + i)
                ranked = sorted(scores, key=lambda uid: (-scores[uid], str(uid)))
                both = Result(
                    left.text + right.text,
                    left.semantic + right.semantic,
                    ranked,
                    left.sql + right.sql,
                    False,
                    [],
                    raw_sql_rows=left.raw_sql_rows + right.raw_sql_rows,
                )
                values.append((metric(a, q), metric(both, q)))
            stats[family] = {
                "n": len(values),
                "eligibility_queries": len(eligibility),
                "eligibility_cached_vector_accesses": len(eligibility),
                "eligibility_candidate_sql": sum(r.sql for r in eligibility),
                "eligibility_raw_sql_rows": sum(r.raw_sql_rows for r in eligibility),
                "dual_queries": 2 * len(values),
                "dual_cached_vector_accesses": 2 * len(values),
                "dual_candidate_sql": sum(b["sql"] for a, b in values),
                "dual_raw_sql_rows": sum(b["raw_candidate_sql_rows"] for a, b in values),
                "baseline_decision5": sum(a["decision5"] for a, b in values),
                "dual_decision5": sum(b["decision5"] for a, b in values),
                "baseline_complete_pool": sum(a["complete_pool"] for a, b in values),
                "dual_complete_pool": sum(b["complete_pool"] for a, b in values),
                "mean_dual_rows": sum(b["text"] + b["semantic"] for a, b in values) / len(values)
                if values
                else 0,
                "client_server_fusion": (
                    "identical input lists and deterministic fusion (component equivalence only)"
                ),
                "budget": (
                    "2x25 per channel vs 1x50; two vs one cached vectors, "
                    "no network/translation cost"
                ),
            }
    return stats


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--cache", nargs=2, type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--disposable", action="store_true", required=True)
    args = p.parse_args()
    if not 1024 <= args.port <= 65535:
        raise ValueError("bad port")
    vectors = load_vectors(args.cache)
    url = f"postgresql://agent@127.0.0.1:{args.port}/{DB}"
    pg = psycopg.connect(url)
    with pg.cursor() as c:
        c.execute(
            "SELECT current_database(), (SELECT version_num FROM alembic_version), "
            "(SELECT count(*) FROM assertions)"
        )
        if c.fetchone() != (DB, "0008_ingestion_identity", 0):
            raise ValueError("empty disposable DB required")
    pg.commit()
    engine = create_engine(
        url.replace("postgresql://", "postgresql+psycopg://"), hide_parameters=True
    )
    P.create(engine, checkfirst=False)
    records, queries = public()
    seed(pg, engine, records, vectors)
    original_public = filters_test(engine, records, queries, vectors)
    records = [
        replace(r, sensitivity="private")
        if i == 1
        else replace(r, status="superseded")
        if i == 2
        else replace(r, valid_to="2020-01-01T00:00:00Z")
        if i == 3
        else replace(r, topics=("other",))
        if i == 4
        else r
        for i, r in enumerate(records)
    ]
    seed(pg, engine, records, vectors)
    report = {
        "original_public": original_public,
        "public_filter_ablation": filters_test(engine, records, queries, vectors),
        "pagination": asyncio.run(page_control(url, vectors)),
    }
    records, queries = public()
    report["public_real_scope_v2"] = public_real_scope(
        engine, pg, records, queries, vectors, MODEL, seed
    )
    records, queries = independent()
    seed(pg, engine, records, vectors)
    report["strict"] = special_checks(engine, records, queries, vectors)
    report["strict_v2"] = independent_constraints(engine, records, MODEL)
    records, queries = growth(145, False)
    seed(pg, engine, records, vectors)
    report["multi_manual"] = multi(engine, queries, vectors)
    rng = random.Random(183)  # noqa: S311 - reproducible synthetic stress
    noisy = []
    for r in records:
        topics = () if rng.random() < 0.35 else r.topics
        if rng.random() < 0.15:
            topics = ("unrelated",)
        kind = "user_fact" if r.kind == "decision" and rng.random() < 0.35 else r.kind
        noisy.append(replace(r, topics=topics, kind=kind))
    seed(pg, engine, noisy, vectors)
    report["sparse_wrong_metadata"] = evaluate(
        engine,
        noisy,
        [q for q in queries if q.family in ("short", "ru", "en", "pl")],
        vectors,
        ("baseline", "morph", "topic"),
    )
    for arm in ("morph", "topic"):
        public_result = report["original_public"][arm]
        assert max(public_result["public_ranks"]) <= 3
        assert not public_result["absent_candidates"] and not public_result["excluded_target"]
        assert not report["public_filter_ablation"][arm]["filter_violations"]
        strict = report["strict"][arm]
        assert strict["and_candidates"] and strict["or_candidates"]
        assert strict["alias_candidates"] and not strict["alias_scope_violations"]
        assert not any(
            strict[x]
            for x in (
                "filter_violations",
                "phrase_violations",
                "exclusion_violations",
                "partial_id_candidates",
                "case_variant_candidates",
            )
        )
    args.report.write_text(json.dumps(report, indent=2))
    pg.close()
    engine.dispose()


if __name__ == "__main__":
    main()
