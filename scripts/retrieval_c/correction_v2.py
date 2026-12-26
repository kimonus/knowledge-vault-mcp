"""Offline C1 label correction; only the frozen degraded aggregate and synthetic fixtures."""

import argparse
import ast
import hashlib
import json
import re
from math import ceil, sqrt
from pathlib import Path

from scripts.retrieval_c.fixtures import Record, independent
from scripts.retrieval_c.syntax import identifiers

ROOT = Path(__file__).resolve().parents[2]


def wilson(hits, n):
    z = 1.959963984540054
    p = hits / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    width = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return [round(max(0, center - width), 5), round(min(1, center + width), 5)]


def static_assignment(path, name):
    node = next(
        n
        for n in ast.parse(path.read_text()).body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
    )
    return node.value


def cue_function():
    # Static literal extraction only; no import of DB-dependent product/prototype code.
    question = static_assignment(ROOT / "src/knowledge_vault/services/search.py", "_QUESTION_TERMS")
    stop = static_assignment(ROOT / "scripts/retrieval_c/prototype.py", "STOP")
    assert isinstance(question, ast.Call) and isinstance(stop, ast.BinOp)
    assert isinstance(stop.right, ast.Call)
    terms = frozenset(ast.literal_eval(question.args[0])) | frozenset(
        ast.literal_eval(stop.right.args[0])
    )

    def cues(text):
        return list(
            dict.fromkeys(
                w[:5] if len(w) >= 5 else w
                for w in re.findall(r"[^\W\d_]+", text.casefold())
                if len(w) >= 3 and w not in terms
            )
        )

    return cues


def negative_labels(records, queries):
    ember = next(r for r in records if r.content.startswith("I did not buy the Ember"))
    orchard = next(r for r in records if "nie był to nasz zakup" in r.content)
    cases = []
    for q in queries:
        if q.family != "absent":
            continue
        if q.group == "fermentation":
            cases.append((q, "supported_negative", (ember.id,)))
        elif q.group == "orchard":
            cases.append((q, "other_actor", (orchard.id,)))
        else:
            cases.append((q, "insufficient_information", ()))
    assert len(cases) == 5
    return cases


def audit():
    records, queries = independent()
    cues = cue_function()
    path = ROOT / "scripts/retrieval_c/results/independent_degraded.json"
    frozen = json.loads(path.read_text())["metrics"]
    results = {}
    for arm in ("baseline", "morph", "topic", "intent_fixed"):
        rows = []
        for q, label, evidence in negative_labels(records, queries):
            words = set(cues(q.text)[:8])
            minimum = max(1, ceil(len(words) * 0.6) if len(words) >= 3 else len(words) - 1)
            # Original baseline aggregate 0/5 means each lexical list was empty.
            # Original new-family vectors were all absent. Reconstruct relaxed membership only.
            candidates = []
            if arm != "baseline" and not identifiers(q.text) and words:
                for record in records:
                    if record.status != "current":
                        continue
                    content = set(cues(record.content))
                    topics = set(cues(" ".join(record.topics)))
                    matched = content if arm == "morph" else content | topics
                    if len(words & matched) >= minimum:
                        candidates.append(record.id)
            hit = bool(set(evidence) & set(candidates))
            rows.append(
                {
                    "query": q.text,
                    "category": label,
                    "candidate_count": len(candidates),
                    "evidence_hit": hit,
                    "evidence_top5": len(candidates) <= 5 and hit,
                }
            )
        original = frozen[f"{arm}/absent"]
        assert sum(bool(row["candidate_count"]) for row in rows) == round(
            original["candidate_nonempty"] * 5
        )
        assert sum(row["candidate_count"] for row in rows) == round(original["text"] * 5)
        aggregates = {}
        for label in ("supported_negative", "other_actor", "insufficient_information"):
            selected = [r for r in rows if r["category"] == label]
            n = len(selected)
            nonempty = sum(bool(r["candidate_count"]) for r in selected)
            aggregate = {
                "n": n,
                "nonempty": nonempty,
                "nonempty_wilson95": wilson(nonempty, n),
            }
            if label != "insufficient_information":
                hits = sum(r["evidence_hit"] for r in selected)
                aggregate.update(
                    evidence_hit=hits,
                    evidence_top5=sum(r["evidence_top5"] for r in selected),
                    evidence_wilson95=wilson(hits, n),
                )
            aggregates[label] = aggregate
        results[arm] = {"cases": rows, "by_category": aggregates}
    target = records[0]
    competing = Record("A different Arcadia AZR-732 was catalogued in another workshop.")
    earlier_uuid = Record("AZR-732 in a different workshop.")
    assert target.kind == competing.kind == earlier_uuid.kind
    assert target.id < competing.id and earlier_uuid.id < target.id
    counts = [
        sum(r.status == "current" and q.text in identifiers(r.content) for r in records)
        for q in queries
        if q.exact and q.family == "exact"
    ]
    return {
        "provenance": "offline delta from frozen degraded aggregate and cue reconstruction",
        "frozen_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "corrected_negative": results,
        "collision_control": {
            "original_target_first_by_uuid": True,
            "alternative_target_first_by_uuid": False,
            "literal_rows_each": 2,
            "identity_established": False,
        },
        "independent_exact_literal_rows_default_scope": counts,
        "semantic_false_support_measured": False,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    args.report.write_text(json.dumps(audit(), indent=2) + "\n")


if __name__ == "__main__":
    main()
