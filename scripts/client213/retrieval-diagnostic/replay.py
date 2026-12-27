"""Reconstruct the 27 saved synthetic rows and explain the text channel. No LLM, disposable stack only."""

import asyncio
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "holdout-v2-run"))
import pilot  # noqa: E402

bridge, lab, audit, require = pilot.bridge, pilot.lab, pilot.audit, pilot.require
from knowledge_vault.services import search as product  # noqa: E402

CAPTURE = HERE.parent / "holdout-v2-run/results/2026-12-27/pilot"
# Columns the worker rewrites; everything else must equal the saved row.
REGENERATED = {"updated_at"}


def restore(url, rows, identity):
    engine = lab.create_engine(url)
    try:
        with engine.begin() as conn:
            for row in rows:
                require(row["embedding_model"] == identity, "embedding identity differs from the capture")
                pending = {**row, "embedding_state": "pending", "embedding_model": None}
                columns = ", ".join(f'"{c}"' for c in pending)
                conn.execute(lab.text(
                    f"INSERT INTO assertions ({columns}) SELECT {columns} "  # noqa: S608
                    "FROM jsonb_populate_record(NULL::assertions, CAST(:row AS jsonb))"),
                    {"row": json.dumps(pending)})
                conn.execute(lab.text(
                    "INSERT INTO embedding_jobs (id, assertion_id, model, replace_existing, state, attempts) "
                    "VALUES (:id, :assertion, :model, false, 'pending', 0)"),
                    {"id": uuid.uuid4(), "assertion": row["id"], "model": identity})
    finally:
        engine.dispose()


def lexical(url, query, number):
    """Explain each text stage with the product's own helper functions and SQL operators."""
    engine = lab.create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(lab.text("SET TRANSACTION READ ONLY"))

            def hits(function, value):
                found = conn.execute(lab.text(
                    f"SELECT id::text FROM assertions WHERE status = 'current' AND search_vector @@ {function}('simple', :q)"),  # noqa: S608
                    {"q": value}).scalars().all()
                return sorted(number[i] for i in found)

            def one(sql, **params):
                return conn.execute(lab.text(sql), params).scalar()

            words = one("SELECT coalesce(tsvector_to_array(to_tsvector('simple', :q)), '{}')", q=query)
            coverage, per_row = {}, {}
            for word in words:
                exact = one("SELECT coalesce(array_agg(id::text), '{}') FROM assertions "
                            "WHERE search_vector @@ plainto_tsquery('simple', :w)", w=word)
                prefix = one("SELECT coalesce(array_agg(id::text), '{}') FROM assertions WHERE EXISTS "
                             "(SELECT 1 FROM unnest(tsvector_to_array(search_vector)) l WHERE starts_with(l, :w))",
                             w=word[:5])
                coverage[word] = {"exact_rows": sorted(number[i] for i in exact),
                                  "prefix5_rows": sorted(number[i] for i in prefix)}
                for ident in exact:
                    per_row[ident] = per_row.get(ident, 0) + 1
            stages = {"strict": {"query": one("SELECT websearch_to_tsquery('simple', :q)::text", q=query),
                                 "hits": hits("websearch_to_tsquery", query)}}
            for name, helper, function in (
                ("question", product._question_subject_query, "websearch_to_tsquery"),
                ("prefix", product._multilingual_prefix_query, "to_tsquery"),
                ("relaxed", product._relaxed_prefix_query, "to_tsquery"),
            ):
                built = helper(query)
                stages[name] = {"query": built, "hits": None if built is None else hits(function, built)}
            terms = [t for t in dict.fromkeys(__import__("re").findall(r"[^\W_]+", query.casefold()))
                     if len(t) >= 2 and t not in product._QUESTION_TERMS]
            return {"words": words, "word_coverage": coverage,
                    "most_query_words_in_one_row": max(per_row.values(), default=0),
                    "has_question_mark": "?" in query,
                    "starts_as_question": bool(product._QUESTION_START.match(query)),
                    "has_digit": any(c.isdigit() for c in query),
                    "relaxed_terms": len(terms), "stages": stages}
    finally:
        engine.dispose()


def index_check(url):
    engine = lab.create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(lab.text("SET TRANSACTION READ ONLY"))
            return conn.execute(lab.text(
                "SELECT count(*) FROM assertions WHERE search_vector IS DISTINCT FROM "
                "to_tsvector('simple', content || ' ' || coalesce(array_to_string(topics, ' '), ''))")).scalar()
    finally:
        engine.dispose()


async def run(gate, model_path, provider):
    saved = json.loads((CAPTURE / "persisted.json").read_text())["assertions"]
    number = {r["id"]: i for i, r in enumerate(saved, 1)}
    controls = json.loads((HERE / "controls.json").read_text())
    original = {e["query"]: e for e in map(json.loads, (CAPTURE / "trace.jsonl").read_text().splitlines())
                if e["event"] == "candidates"}
    require({c["query"] for c in controls if c["variant"] == "original"} == set(original), "recorded queries differ")
    async with pilot.stack("diagnostic", model_path, provider) as s:
        restore(s["url"], saved, s["settings"].embedding_identity)
        bridge.write("ready.json", await pilot.drain(s["url"], s["worker"], s["settings"].embedding_identity))
        rebuilt = pilot.state(s["url"])["assertions"]
        differences = sorted({k for a, b in zip(saved, rebuilt, strict=True) for k in a if a[k] != b[k]})
        require(set(differences) <= REGENERATED, f"reconstruction differs: {differences}")
        mismatch = index_check(s["url"])
        bridge.write("reconstruction.json", {
            "rows": len(rebuilt), "differing_columns": differences, "search_vector_mismatches": mismatch,
            "database": s["database"], "commit": lab.server_commit(), "postgres_image": lab.IMAGE,
            "persisted_sha256": hashlib.sha256((CAPTURE / "persisted.json").read_bytes()).hexdigest()})
        results, drift = [], {}
        async with bridge.mcp_client(s["endpoint"], s["read"]) as (session, _):
            call = bridge.mcp_handler(session, bridge.READ)
            sys.settrace(pilot.observe_candidates())
            try:
                for index, control in enumerate(controls):
                    pilot.CURRENT.update(phase="diagnostic", case=control["case"], ordinal=index)
                    ok, body, _ = await call("search_knowledge",
                                             {"query": control["query"], "limit": 10, "purpose": "normal"})
                    require(ok, f"search failed: {body[:200]}")
                    page = json.loads(body)
                    events = [json.loads(x) for x in (bridge.OUT / "trace.jsonl").read_text().splitlines()]
                    seen = [e for e in events if e["event"] == "candidates" and e["ordinal"] == index]
                    # The observed line holds a comprehension, so it repeats once per text row with the same state.
                    require(seen and all((e["text"], e["vector"], e["text_stage"]) ==
                                         (seen[0]["text"], seen[0]["vector"], seen[0]["text_stage"]) for e in seen),
                            "candidate observer state differs or is missing")
                    vector = [number[i] for i, _ in seen[0]["vector"]]
                    text = [number[i] for i in seen[0]["text"]]
                    returned = [number[x["assertion"]["id"]] for x in page["results"]]
                    rank = lambda ids, n: ids.index(n) + 1 if n in ids else None  # noqa: E731
                    results.append({**control, "support": page["support"], "text_stage": seen[0]["text_stage"],
                                    "text_candidates": text, "vector_candidates": len(vector),
                                    "target_ranks": {n: {"text": rank(text, n), "vector": rank(vector, n),
                                                         "returned": rank(returned, n)} for n in control["targets"]},
                                    "returned": returned, "lexical": lexical(s["url"], control["query"], number)})
                    if control["variant"] == "original":
                        before = dict(original[control["query"]]["vector"])
                        after = dict(seen[0]["vector"])
                        require(before.keys() == after.keys(), "vector pool differs from the capture")
                        drift[control["case"]] = {
                            "max_abs_distance_difference": max(abs(before[k] - after[k]) for k in before),
                            "same_order": [i for i, _ in original[control["query"]]["vector"]] == [i for i, _ in seen[0]["vector"]],
                            "text_empty_both": not original[control["query"]]["text"] and not text}
            finally:
                sys.settrace(None)
        bridge.write("fidelity.json", drift)
        bridge.write("results.json", results)


async def main():
    bridge.OUT = Path(os.environ["KV213_OUT"]) / sys.argv[1]
    bridge.OUT.mkdir(parents=True)
    Path(os.environ["KV213_GATE"]).mkdir(mode=0o700, exist_ok=True)
    lab.check_semantic_capacity(lab.check_host())
    model_path = Path(os.environ["KV213_MODEL_PATH"])
    manifest = model_path.with_suffix(".json")
    require(json.loads(manifest.read_text()) == json.loads((bridge.ROOT / "scripts/ci/fixtures/arm64-real-model.json").read_text()),
            "manifest mismatch")
    bridge.write("snapshot.json", lab.verify_snapshot(model_path, manifest))
    with lab.offline_environment(Path(os.environ["KV213_LAB"]) / f"cache-{sys.argv[1]}-{os.getpid()}"):
        provider = lab.SentenceTransformerProvider(str(model_path), lab.DIMENSIONS, allow_download=False,
                                                   retry_after_seconds=0)
        await provider.embed(["offline model readiness probe"])
        await run(Path(os.environ["KV213_GATE"]), model_path, provider)


if __name__ == "__main__":
    asyncio.run(main())
