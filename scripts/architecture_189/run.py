"""Reproduce the two offline probes. Only the numerical driver requires NumPy."""

import argparse
import hashlib
import json
import platform
import re
import resource
import sys
from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter, process_time

import numpy as np
from scripts.architecture_189.core import (
    ARMS,
    DEPTH,
    PRIOR,
    SEED,
    Row,
    competitor_pairs,
    corrupt_kind,
    exact_pairs,
    groups,
    rank,
    shared_centroid,
    shared_max,
    shuffled_pairs,
    visible,
    without_kind,
)
from scripts.architecture_189.fixtures import DENSITIES, Trial, growth

CACHE_HASHES = (
    "1565e9ae03c680530e0b064315ae9165498df8c8bf2a0d45cb93a9e9e96e0836",
    "259649342ad3a75e6cbe091cc845af6c67c3ee33ab1d154cd71031a401ac66ce",
)
HOLDOUT_HASH = "79217f1fc6bc64cbaab60b6f3b40e0409ce9d25bd897a7c2d103157e8be45c28"
TOKEN = re.compile(r"[^\W_]+")
CLASSES = {"decision": 2, "denial": 1, "unknown": 0, "ambiguous": 0}
COUNTS = (
    "queries",
    "raw_slots",
    "decision_in_pool",
    "evidence_rows_in_pool",
    "evidence_rows_required",
    "any_evidence_in_pool",
    "complete_pool",
    "decision_at_5",
    "both_at_5",
    "complete_at_5",
    "decision_at_10",
    "complete_at_10",
    "denial_at_5",
    "denial_at_10",
    "pool_boundary_ties",
    "at_5_boundary_ties",
    "at_10_boundary_ties",
)


def verified_bytes(path: Path, expected: str) -> bytes:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"{path.name}: content hash does not match the frozen input")
    return data


def load_caches(paths: list[Path]) -> dict[str, np.ndarray]:
    vectors = {}
    for path, digest in zip(paths, CACHE_HASHES, strict=True):
        verified_bytes(path, digest)
        with np.load(path, allow_pickle=False) as archive:
            for key, vector in zip(archive["k"], archive["v"], strict=True):
                if key in vectors and not np.array_equal(vectors[key], vector):
                    raise ValueError("the caches disagree on an exact vector key")
                vectors[str(key)] = vector
    return vectors


def normalized(values: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(values, axis=-1, keepdims=True)
    return np.divide(values, norm, out=np.zeros_like(values), where=norm != 0)


def embedding_matrix(texts: list[str], vectors: dict[str, np.ndarray]) -> np.ndarray:
    values = np.asarray([vectors[text] for text in texts], dtype=np.float64)
    if values.shape != (len(texts), 384) or not np.isfinite(values).all():
        raise ValueError("invalid cached MiniLM vector matrix")
    if np.any(np.linalg.norm(values, axis=1) == 0):
        raise ValueError("zero cached MiniLM vector")
    return normalized(values)


def lexical_matrices(rows: list[Row], queries: list[str]) -> tuple[np.ndarray, np.ndarray]:
    bag = [Counter(TOKEN.findall(text.casefold())) for text in [*(r.text for r in rows), *queries]]
    vocabulary = {token: i for i, token in enumerate(sorted(set().union(*bag)))}
    counts = np.zeros((len(bag), len(vocabulary)), dtype=np.float64)
    for i, distribution in enumerate(bag):
        for token, count in distribution.items():
            counts[i, vocabulary[token]] = count
    return normalized(counts[: len(rows)]), normalized(counts[len(rows) :])


def cosine(matrix: np.ndarray, query: np.ndarray) -> list[float]:
    return np.clip(matrix @ query, -1.0, 1.0).tolist()


def centroid_matrix(matrix: np.ndarray, layout: list[tuple[int, ...]]) -> np.ndarray:
    return np.array(
        [
            matrix[group[0]] if len(group) == 1 else normalized(matrix[list(group)].sum(axis=0))
            for group in layout
        ]
    )


def score_trial(
    arm: str,
    rows: list[Row],
    matrix: np.ndarray,
    query: np.ndarray,
    pairs: list[tuple[int, int]],
    layout: list[tuple[int, ...]],
    centroids: np.ndarray | None,
    depth: int,
) -> tuple[list[str], list[float], bool]:
    if arm == "H":
        assert centroids is not None
        scores = shared_centroid(cosine(centroids, query), layout, len(rows))
    else:
        scores = cosine(matrix, query)
        if arm == "C":
            scores = shared_max(scores, pairs)
    return rank(rows, scores, use_prior=arm != "A", depth=depth)


def summarize_trial(trial: Trial, pool: list[str], boundary_tie: bool) -> Counter:
    counts = Counter({"queries": 1, "raw_slots": len(pool), "pool_boundary_ties": boundary_tie})
    if not trial.required:
        return counts
    required = set(trial.required)
    in_pool = set(pool)
    counts.update(
        {
            "evidence_rows_in_pool": len(required & in_pool),
            "evidence_rows_required": len(required),
            "any_evidence_in_pool": bool(required & in_pool),
            "complete_pool": required <= in_pool,
        }
    )
    for depth in (5, 10):
        counts[f"complete_at_{depth}"] = required.issubset(pool[:depth])
    if trial.category == "decision":
        decision = trial.required[0]
        counts["decision_in_pool"] = decision in in_pool
        counts["decision_at_5"] = decision in pool[:5]
        counts["decision_at_10"] = decision in pool[:10]
        counts["both_at_5"] = counts["complete_at_5"]
    if trial.category == "denial":
        counts["denial_at_5"] = counts["complete_at_5"]
        counts["denial_at_10"] = counts["complete_at_10"]
    return counts


def evaluate(
    rows: list[Row],
    trials: list[Trial],
    matrix: np.ndarray,
    query_matrix: np.ndarray,
    pairs: list[tuple[int, int]],
    *,
    holdout: bool = False,
) -> dict:
    layout = groups(len(rows), pairs)
    wall_start, cpu_start = perf_counter(), process_time()
    centroids = centroid_matrix(matrix, layout)
    centroid_cost = {
        "wall_s": round(perf_counter() - wall_start, 6),
        "cpu_s": round(process_time() - cpu_start, 6),
        "numeric_bytes": int(centroids.nbytes),
        "zero_centroids": int(np.count_nonzero(~np.any(centroids, axis=1))),
    }
    permitted = {row.id for row in rows}
    if any(not set(trial.required) <= permitted for trial in trials):
        raise ValueError("an expected evidence row is outside the visible snapshot")
    arm_results = {}
    detail: list[dict] = []
    depth = 11 if holdout else DEPTH
    reported_depth = 10 if holdout else DEPTH
    if holdout:
        detail = [
            {
                "query_number": i + 1,
                "class": trial.category,
                "required": list(trial.required),
                "positive_cosine_rows": sum(score > 0 for score in cosine(matrix, query)),
                "arms": {},
            }
            for i, (trial, query) in enumerate(zip(trials, query_matrix, strict=True))
        ]
    for arm in ARMS:
        total: Counter = Counter()
        slices: dict[str, Counter] = defaultdict(Counter)
        wall_s = cpu_s = 0.0
        for i, (trial, query) in enumerate(zip(trials, query_matrix, strict=True)):
            wall_start, cpu_start = perf_counter(), process_time()
            pool, scores, tie = score_trial(
                arm, rows, matrix, query, pairs, layout, centroids, depth
            )
            cpu_s += process_time() - cpu_start
            wall_s += perf_counter() - wall_start
            if len(pool) != min(depth, len(rows)) or len(set(pool)) != len(pool):
                raise ValueError("ranker violated the raw-slot budget or produced duplicate rows")
            if not set(pool) <= permitted:
                raise ValueError("ranker returned an out-of-scope row")
            if holdout:
                tie = len(scores) > 10 and scores[9] == scores[10]
            counts = summarize_trial(trial, pool[:reported_depth], tie)
            for k in (5, 10):
                counts[f"at_{k}_boundary_ties"] = len(scores) > k and scores[k - 1] == scores[k]
            total.update(counts)
            for label in (trial.category, trial.family, trial.formulation):
                if label:
                    slices[label].update(counts)
            if holdout:
                detail[i]["arms"][arm] = {
                    "top_10": pool[:10],
                    "scores_top_10": [round(x, 8) for x in scores[:10]],
                    "tie_at_5": bool(counts["at_5_boundary_ties"]),
                    "tie_at_10": bool(counts["at_10_boundary_ties"]),
                    "required_ranks_within_10": {
                        item: pool[:10].index(item) + 1 if item in pool[:10] else None
                        for item in trial.required
                    },
                }
        work = {
            "index_groups": len(layout) if arm in {"C", "H"} else len(rows),
            "paired_groups": len(pairs) if arm in {"C", "H"} else 0,
            "row_cosines_per_query": len(rows) if arm != "H" else 0,
            "centroid_cosines_per_query": len(layout) if arm == "H" else 0,
            "pair_max_reductions_per_query": len(pairs) if arm == "C" else 0,
            "rows_ranked_per_query": len(rows),
            "max_returned_slots": reported_depth,
            "score_wall_s": round(wall_s, 6),
            "score_cpu_s": round(cpu_s, 6),
        }
        arm_results[arm] = {
            "metrics": {key: int(total[key]) for key in COUNTS},
            "slices": {
                name: {
                    key: int(counts[key])
                    for key in (
                        "queries",
                        "decision_in_pool",
                        "complete_pool",
                        "complete_at_5",
                        "complete_at_10",
                    )
                }
                for name, counts in sorted(slices.items())
            },
            "work": work,
        }
    result = {
        "rows": len(rows),
        "visible_vector_bytes": int(matrix.nbytes),
        "pairs": len(pairs),
        "centroid_build": centroid_cost,
        "scope_or_slot_violations": 0,
        "arms": arm_results,
    }
    if holdout:
        result["query_detail"] = detail
        result["diagnostic_ranking_depth"] = depth
    return result


def growth_probe(vectors: dict[str, np.ndarray]) -> dict:
    results = {}
    for mode in ("fixed", "growing"):
        for density in DENSITIES:
            records, trials = growth(density, fixed=mode == "fixed")
            rows = visible(records)
            supported = [trial for trial in trials if trial.text in vectors]
            matrix = embedding_matrix([row.text for row in rows], vectors)
            query_matrix = embedding_matrix([trial.text for trial in supported], vectors)
            pairs, pair_info = exact_pairs(rows)
            variants = {"clean": (rows, pairs)}
            metadata = {}
            if density == 145:
                corrupted, metadata = corrupt_kind(rows)
                variants.update(
                    {
                        "missing_kind": (without_kind(rows), pairs),
                        "corrupt_kind": (corrupted, pairs),
                        "shuffled": (rows, shuffled_pairs(pairs)),
                        "equalized": (rows, competitor_pairs(len(rows), pairs)),
                    }
                )
            cells = {}
            for name, (variant_rows, variant_pairs) in variants.items():
                cells[name] = evaluate(variant_rows, supported, matrix, query_matrix, variant_pairs)
            results[f"{mode}_{density}"] = {
                "records_before_scope": len(records),
                "visibility_exclusions": len(records) - len(rows),
                "planned_natural_queries": len(trials),
                "missing_natural_vectors_by_formulation": dict(
                    Counter(trial.formulation for trial in trials if trial.text not in vectors)
                ),
                "exact_routes_outside_protocol": len(trials) // 5,
                "pair_diagnostics": pair_info,
                "kind_perturbation": metadata,
                "variants": cells,
            }
    return results


def holdout_probe(path: Path) -> dict:
    doc = json.loads(verified_bytes(path, HOLDOUT_HASH))
    if len(doc["records"]) != 49 or len(doc["queries"]) != 16:
        raise ValueError("the holdout row or query count changed")
    records = [
        Row(str(item["id"]), item["text"], item["kind"], item["status"], item["sensitivity"])
        for item in doc["records"]
    ]
    trials = [Trial(q["text"], q["class"], tuple(map(str, q["required"]))) for q in doc["queries"]]
    if any(
        len(set(t.required)) != CLASSES[t.category] or len(t.required) != len(set(t.required))
        for t in trials
    ):
        raise ValueError("holdout labels do not match the frozen class schema")
    rows = visible(records)
    matrix, query_matrix = lexical_matrices(rows, [trial.text for trial in trials])
    pairs, diagnostics = exact_pairs(rows)
    result = evaluate(rows, trials, matrix, query_matrix, pairs, holdout=True)
    result["records_before_scope"] = len(records)
    result["visibility_exclusions"] = len(records) - len(rows)
    result["pair_diagnostics"] = diagnostics
    return result


def metric(cell: dict, arm: str, key: str) -> int:
    return cell["arms"][arm]["metrics"][key]


def strongest_flat(cell: dict, key: str) -> int:
    return max(metric(cell, flat, key) for flat in ("A", "B"))


def shortlist(growth_cells: dict, holdout: dict) -> dict:
    peak = [growth_cells[f"{mode}_145"]["variants"] for mode in ("fixed", "growing")]
    discovery_cells = [
        cell
        for snapshot in growth_cells.values()
        for variant, cell in snapshot["variants"].items()
        if variant != "shuffled"
    ]
    candidates = {}
    for arm in ("C", "H"):
        gates = {}
        for variant in ("clean", "equalized"):
            gates[f"peak_{variant}_gain_at_least_10pp"] = all(
                (metric(cell, arm, "complete_pool") - strongest_flat(cell, "complete_pool")) * 10
                >= metric(cell, arm, "queries")
                > 0
                for cell in (point[variant] for point in peak)
            )
        gates["peak_clean_beats_shuffled"] = all(
            metric(point["clean"], arm, "complete_pool")
            > metric(point["shuffled"], arm, "complete_pool")
            for point in peak
        )
        gates["growth_decision_discovery_not_lower"] = all(
            metric(cell, arm, "decision_in_pool") >= strongest_flat(cell, "decision_in_pool")
            for cell in discovery_cells
        )
        gates["holdout_decision_and_denial_at_5_not_lower"] = all(
            holdout["arms"][arm]["slices"][category]["complete_at_5"]
            >= max(
                holdout["arms"][flat]["slices"][category]["complete_at_5"] for flat in ("A", "B")
            )
            for category in ("decision", "denial")
        )
        candidates[arm] = {"gates": gates, "shortlisted": all(gates.values())}
    return candidates


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", nargs=2, type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
    args = parser.parse_args()
    wall_start, cpu_start = perf_counter(), process_time()
    growth_cells = growth_probe(load_caches(args.cache))
    holdout = holdout_probe(args.holdout)
    result = {
        "protocol": {"depth": DEPTH, "seed": SEED, "decision_prior": PRIOR},
        "cache_sha256": CACHE_HASHES,
        "heldout_sha256": HOLDOUT_HASH,
        "environment": {"python": platform.python_version(), "numpy": np.__version__},
        "growth": growth_cells,
        "heldout": holdout,
        "screen": shortlist(growth_cells, holdout),
        "runtime": {
            "cpu_s": round(process_time() - cpu_start, 6),
            "wall_s": round(perf_counter() - wall_start, 6),
            "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            * (1 if sys.platform == "darwin" else 1024),
        },
    }
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
