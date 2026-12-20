"""Private, memory-only adapter. Only aggregate fixed-schema outputs may leave the lab."""

from collections import defaultdict

from .memory_metrics import aggregate, score


async def replay(cards, search):
    """Use a trusted local search callback returning ordered IDs, or None on failure.

    One card per independent scenario. No file discovery or logging. Query slots must
    have the same meaning and order across cards. Pass a frozen snapshot to both arms.
    """
    if not cards or len({c["intent"] for c in cards}) != len(cards):
        raise ValueError("invalid intent set")
    count = len(cards[0]["queries"])
    if not count or any(len(c["queries"]) != count for c in cards):
        raise ValueError("inconsistent query variants")
    arms = defaultdict(list)
    failed = defaultdict(int)
    totals = defaultdict(int)
    for c in cards:
        groups = [set(group) for group in c["groups"]]
        for j, q in enumerate(c["queries"]):
            key = ("positive" if groups else "negative", j)
            totals[key] += 1
            if type(q) is not str or not q.strip():
                raise ValueError("invalid query")
            try:
                result = await search(q, limit=25, purpose="maintenance")
            except Exception:
                result = None
            if result is None:
                failed[key] += 1
                continue
            row = score(groups, result[:25])
            for unavailable in ("recall50", "all50"):
                row.pop(unavailable, None)
            arms[key].append(row)
    return [
        {
            "kind": kind,
            "variant": j,
            "attempted": totals[k],
            "errors": failed[k],
            "metrics": aggregate(arms[k]) if arms[k] else None,
        }
        for k in totals
        for kind, j in [k]
    ]


def paired(reference, candidate):
    """Refuse a confounded comparison before looking at outcomes."""
    required = {
        "corpus",
        "cases",
        "model",
        "representation",
        "query",
        "retriever",
        "ranker",
        "expansion",
        "client",
        "budget",
    }
    if set(reference) != required or set(candidate) != required:
        raise ValueError("missing run controls")
    changed = {key for key in required if reference[key] != candidate[key]}
    if len(changed) != 1 or changed & {"corpus", "cases", "budget"}:
        raise ValueError("need a single change on frozen inputs")
    return changed.pop()
