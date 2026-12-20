"""Offline grouped evidence scoring. No storage, network calls or text in summaries."""

from math import log2
from statistics import mean


def score(groups, ranked):
    """IDs in one group are interchangeable. Different groups are all required."""
    if len(set(ranked)) != len(ranked):
        raise ValueError("duplicate result")
    if not groups:
        return {"nonempty": int(bool(ranked))}
    if any(not g for g in groups):
        raise ValueError("empty evidence group")
    first = [next((i for i, x in enumerate(ranked, 1) if x in g), 0) for g in groups]
    ranks = [r for r in first if r]
    best = min(ranks, default=0)
    out = {f"hit{k}": int(0 < best <= k) for k in (1, 5, 10, 25)}
    for k in (5, 10, 50):
        covered = sum(r <= k for r in ranks)
        out[f"all{k}"] = int(covered == len(groups))
        out[f"recall{k}"] = covered / len(groups)
    out["mrr25"] = 1 / best if 0 < best <= 25 else 0
    # Binary gains, credit an equivalent assertion only once.
    ideal = sum(1 / log2(i + 2) for i in range(min(10, len(groups))))
    out["ndcg10"] = sum(1 / log2(i + 1) for i in set(ranks) if i <= 10) / ideal
    return out


def aggregate(rows):
    if not rows or any(row.keys() != rows[0].keys() for row in rows):
        raise ValueError("separate answerable and no-answer runs")
    return {"n": len(rows), **{k: round(mean(r[k] for r in rows), 5) for k in rows[0]}}


def lifecycle(labels):
    """One independently adjudicated intent. None means unobserved, never a pass."""
    stages = (
        "extracted",
        "faithful",
        "indexed",
        "query_preserves_intent",
        "evidence_complete",
        "correct",
        "grounded",
        "current",
        "citations_valid",
        "abstained",
    )
    if not labels or any(
        set(row) != set(stages) or any(x is not None and type(x) is not bool for x in row.values())
        for row in labels
    ):
        raise ValueError("invalid adjudication")
    return {
        s: {
            "yes": sum(r[s] is True for r in labels),
            "observed": sum(r[s] is not None for r in labels),
        }
        for s in stages
    }
