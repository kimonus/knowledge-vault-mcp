"""Tests for the isolated association probe."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_root = str(ROOT)
sys.path.insert(0, _root)
try:
    from scripts.association_198.holdout import score
    from scripts.association_198.lab import measure, pool, rank, validate
finally:
    sys.path.remove(_root)

CASES = json.loads((ROOT / "scripts/association_198/cases.json").read_text())
BY_NAME = {case["name"]: case for case in CASES}


class AssociationTests(unittest.TestCase):
    def test_structural_abstentions_and_unverifiable_claim(self):
        for name in (
            "cedar-episode",
            "amber-episode",
            "wrong-direction",
            "missing",
            "malformed",
            "collision",
            "contradiction",
            "denial",
            "unknown",
            "changed",
            "private",
            "other-scope",
        ):
            case = BY_NAME[name]
            with self.subTest(name=name):
                self.assertIsNone(validate(case["rows"], case["link"], case["scope"]))
        case = BY_NAME["plausible-unrelated"]
        self.assertEqual(validate(case["rows"], case["link"], case["scope"]), ("a", "z"))

    def test_slots_discovery_and_label_independence(self):
        case = BY_NAME["cedar-positive"]
        ranking = rank(case["rows"], case["query"], case["scope"])
        edge = validate(case["rows"], case["link"], case["scope"])
        self.assertEqual(pool(ranking, edge, True), ["a", "b"])
        self.assertEqual(pool(ranking, None, False)[0], pool(ranking, edge, True)[0])
        changed = dict(case, gold=["c", "d"])
        self.assertEqual(rank(changed["rows"], changed["query"], changed["scope"]), ranking)
        self.assertEqual(validate(changed["rows"], changed["link"], changed["scope"]), edge)
        self.assertLessEqual(len(pool(ranking, edge, True)), 2)

    def test_report_and_no_merging(self):
        import copy

        before = copy.deepcopy(CASES)
        out = measure(CASES)
        self.assertEqual(CASES, before)
        self.assertEqual(out["validated"]["false_links"], 1)
        self.assertEqual(out["oracle"]["complete"], 2)
        self.assertEqual(out["derived"]["abstentions"], len(CASES))

    def test_holdout_boundaries_and_negative_expansion(self):
        path = ROOT / "scripts/association_198/holdout.json"
        cases = json.loads(path.read_text())
        result = score(cases)
        self.assertEqual(
            (result["flat"]["positive_cases"], result["flat"]["negative_cases"]), (6, 11)
        )
        self.assertEqual(result["validated"]["negative_false"], 4)
        self.assertEqual(result["validated"]["negative_link_expansions"], 4)
        self.assertTrue(all(result[arm]["slot_violations"] == 0 for arm in result))
        self.assertTrue(all(result[arm]["scope_violations"] == 0 for arm in result))
        self.assertTrue(all(result[arm]["duplicate_violations"] == 1 for arm in result))

        for case in cases:
            if case["category"] == "positive":
                self.assertNotEqual(rank(case["rows"], case["query"], case["scope"])[:1], ["a"])


if __name__ == "__main__":
    unittest.main()
