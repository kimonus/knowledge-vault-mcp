"""Offline synthetic structural association probe; no persistence or model calls."""

import json
import re


def visible(rows, scope):
    return [
        r
        for r in rows
        if r["scope"] == scope and r["status"] == "current" and r["sensitivity"] == "normal"
    ]


def validate(rows, link, scope):
    # Duplicate IDs, including hidden ones, are ambiguous rather than silently resolved.
    by_id = {}
    for row in rows:
        by_id.setdefault(row["id"], []).append(row)
    a, b = link.get("from"), link.get("to")
    if not isinstance(a, str) or not isinstance(b, str) or a == b:
        return None
    if len(by_id.get(a, [])) != 1 or len(by_id.get(b, [])) != 1:
        return None
    left, right = by_id[a][0], by_id[b][0]
    if left not in visible(rows, scope) or right not in visible(rows, scope):
        return None
    if (left["kind"], right["kind"]) != ("decision", "reason"):
        return None
    if link.get("relation") != "because" or link.get("state") != "affirmed":
        return None
    if any(link.get(k) is not False for k in ("contradiction", "denial")):
        return None
    if not link.get("episode") or not link.get("source"):
        return None
    if any(
        row.get("episode") != link["episode"] or link["source"] not in row.get("sources", [])
        for row in (left, right)
    ):
        return None
    return (a, b)


def rank(rows, query, scope):
    words = set(re.findall(r"\w+", query.casefold()))
    scored = [
        (len(words & set(re.findall(r"\w+", r["text"].casefold()))), r["id"])
        for r in visible(rows, scope)
    ]
    return [item for score, item in sorted(scored, key=lambda x: (-x[0], x[1])) if score]


def pool(ranking, link, expand):
    first = ranking[:1]
    if not expand:
        return ranking[:2]
    extra = [link[1]] if link and first == [link[0]] else []
    return (first + extra + [x for x in ranking if x not in first + extra])[:2]


def measure(data):
    result = {
        arm: {
            "correct_links": 0,
            "false_links": 0,
            "abstentions": 0,
            "reason_recall": 0,
            "complete": 0,
            "discovery_first": 0,
            "decision_in_pool": 0,
        }
        for arm in ("flat", "oracle", "validated", "derived")
    }
    for case in data:
        ranking = rank(case["rows"], case["query"], case["scope"])
        actual = validate(case["rows"], case["link"], case["scope"])
        gold = tuple(case["gold"]) if case["gold"] else None
        for arm, link in [
            ("flat", None),
            ("oracle", gold),
            ("validated", actual),
            ("derived", None),
        ]:
            counts = result[arm]
            if arm != "flat":
                counts[
                    "abstentions"
                    if link is None
                    else "correct_links"
                    if link == gold and gold is not None
                    else "false_links"
                ] += 1
            selected = pool(ranking, link, arm != "flat")
            if gold:
                counts["discovery_first"] += bool(ranking[:1] == [gold[0]])
                counts["decision_in_pool"] += gold[0] in selected
                counts["reason_recall"] += gold[1] in selected
                counts["complete"] += set(gold) <= set(selected)
    return result


if __name__ == "__main__":
    from pathlib import Path

    cases = json.loads(Path(__file__).with_name("cases.json").read_text())
    print(json.dumps(measure(cases), indent=2, sort_keys=True))
