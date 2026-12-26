"""Score the frozen supervisor-specified holdout without modifying the lab scorer."""

import json
from collections import Counter
from pathlib import Path

from scripts.association_198.lab import pool, rank, validate, visible


def score(cases):
    arms = ("flat", "oracle", "validated", "derived")
    results = {arm: Counter() for arm in arms}
    for case in cases:
        rows = case["rows"]
        ranking = rank(rows, case["query"], case["scope"])
        actual = validate(rows, case["link"], case["scope"])
        gold = tuple(case["gold"]) if case["gold"] else None
        for arm, edge in (
            ("flat", None),
            ("oracle", gold),
            ("validated", actual),
            ("derived", None),
        ):
            out = results[arm]
            category = case["category"]
            out[f"{category}_cases"] += 1
            if arm != "flat":
                outcome = "abstain" if edge is None else "correct" if edge == gold else "false"
                out[f"{category}_{outcome}"] += 1
            selected = pool(ranking, edge, arm != "flat")
            out["slot_violations"] += len(selected) > 2
            ids = [row["id"] for row in rows]
            visible_ids = [row["id"] for row in visible(rows, case["scope"])]
            out["duplicate_violations"] += len(selected) != len(set(selected)) or any(
                ids.count(item) != 1 for item in selected
            )
            out["scope_violations"] += any(item not in visible_ids for item in selected)
            if gold:
                out["discovery_top1"] += ranking[:1] == [gold[0]]
                out["decision_in_pool"] += gold[0] in selected
                out["reason_recall"] += gold[1] in selected
                out["complete"] += set(gold) <= set(selected)
            elif edge and ranking[:1] == [edge[0]] and edge[1] in selected:
                out["negative_link_expansions"] += 1
    keys = (
        "positive_cases",
        "negative_cases",
        "positive_correct",
        "positive_false",
        "positive_abstain",
        "negative_correct",
        "negative_false",
        "negative_abstain",
        "discovery_top1",
        "decision_in_pool",
        "reason_recall",
        "complete",
        "negative_link_expansions",
        "slot_violations",
        "scope_violations",
        "duplicate_violations",
    )
    return {arm: {key: counts[key] for key in keys} for arm, counts in results.items()}


if __name__ == "__main__":
    fixture = Path(__file__).with_name("holdout.json")
    print(json.dumps(score(json.loads(fixture.read_text())), indent=2, sort_keys=True))
