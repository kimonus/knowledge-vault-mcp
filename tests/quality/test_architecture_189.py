"""Stdlib regressions for the isolated #189 architecture probe."""

import sys
import unittest
from collections import Counter
from pathlib import Path

_root = str(Path(__file__).resolve().parents[2])
sys.path.insert(0, _root)
try:
    from scripts.architecture_189.core import (
        PRIOR,
        Row,
        competitor_pairs,
        corrupt_kind,
        exact_pairs,
        groups,
        identifiers,
        rank,
        shared_centroid,
        shared_max,
        shuffled_pairs,
        visible,
        without_kind,
    )
    from scripts.architecture_189.fixtures import DENSITIES, growth
finally:
    sys.path.remove(_root)


class ArchitectureScopeTests(unittest.TestCase):
    def test_exact_protected_identifiers(self):
        self.assertEqual(
            identifiers("Ref XZ-12, C7.A2, Z9_T3, zz/81, R62. A23 is distinct from a23 and A23N."),
            {"XZ-12", "C7.A2", "Z9_T3", "zz/81", "R62", "A23", "a23", "A23N"},
        )
        self.assertEqual(identifiers("plain 3787 model at ŻA-32 and XZ-12 and XZ-12"), {"XZ-12"})
        self.assertEqual(exact_pairs([Row("a", "U8-X2"), Row("b", "X2")])[0], [])

    def test_hidden_members_do_not_affect_projection_or_rank(self):
        base = [Row("a", "use M42"), Row("b", "M42 because green"), Row("d", "use D2")]
        hidden = [
            Row("aa", "M42", "decision", "superseded"),
            Row("bb", "M42", "decision", sensitivity="private"),
            Row("cc", "M42", "decision", "deleted"),
            Row("a", "M42", "decision", sensitivity="private"),
        ]
        assert visible(base + hidden) == visible(base)
        expected_pairs = exact_pairs(visible(base))
        assert exact_pairs(visible(base + hidden)) == expected_pairs
        assert expected_pairs[0] == [(0, 1)]
        for rows in (base, base + hidden, list(reversed(base + hidden))):
            eligible = visible(rows)
            pool, _, _ = rank(eligible, shared_max([0.72, 0.1, 0.5], [(0, 1)]), use_prior=True)
            assert pool == ["a", "b", "d"]
        with self.assertRaisesRegex(ValueError, "duplicate visible"):
            visible([*base, Row("a", "new public row")])

    def test_collisions_and_overlaps_do_not_link(self):
        rows = [Row("a", "T9 U8"), Row("b", "T9 W7"), Row("c", "T9"), Row("d", "W7")]
        pairs, info = exact_pairs(visible(rows))
        assert pairs == []
        assert info["identifiers_with_three_or_more_rows"] == 1
        rows = [Row("a", "T9 W7"), Row("b", "T9"), Row("c", "W7")]
        pairs, info = exact_pairs(visible(rows))
        assert pairs == []
        assert info["rows_with_multiple_candidate_partners"] == 1
        assert exact_pairs(visible([Row("a", "T9 T9"), Row("b", "T9")]))[0] == [(0, 1)]


class ArchitectureRankingTests(unittest.TestCase):
    def test_fixed_prior_and_singletons(self):
        rows = [Row("a", "one"), Row("b", "two", "decision"), Row("c", "three", "other")]
        scores = [0.71, 0.69, 0.1]
        assert rank(rows, scores, use_prior=False)[0] == ["a", "b", "c"]
        order, adjusted, _ = rank(rows, scores, use_prior=True)
        assert order == ["b", "a", "c"]
        self.assertAlmostEqual(adjusted[0], scores[1] + PRIOR)
        assert rank(without_kind(rows), scores, use_prior=True) == rank(
            rows, scores, use_prior=False
        )
        assert shared_max(scores, []) == scores
        assert shared_centroid(scores, groups(3, []), 3) == scores

    def test_pair_members_pay_for_distinct_slots_with_stable_boundary(self):
        rows = [Row("a", "first"), Row("b", "second"), Row("c", "singleton")]
        pairs = [(0, 1)]
        scores = [0.8, 0.1, 0.7]
        for combined in (
            shared_max(scores, pairs),
            shared_centroid([0.75, 0.7], groups(3, pairs), 3),
        ):
            assert rank(rows, combined, use_prior=True, depth=2)[0] == ["a", "b"]
            ids, _, tie = rank(rows, combined, use_prior=True, depth=1)
            assert ids == ["a"]
            assert tie
        with self.assertRaisesRegex(ValueError, "disjoint"):
            groups(3, [(0, 1), (0, 2)])

    def test_placebos_and_corruption_are_deterministic(self):
        original = [(0, 1), (2, 3), (4, 5)]
        shuffled = shuffled_pairs(original)
        assert shuffled == shuffled_pairs(original)
        assert not set(shuffled) & set(original)
        assert Counter(i for pair in shuffled for i in pair) == Counter(range(6))
        equalized = competitor_pairs(11, original)
        assert set(original) <= set(equalized)
        assert len(equalized) == 5
        assert len(groups(11, equalized)) == 6
        rows = [Row(str(i), str(i), "decision" if i < 40 else "external_fact") for i in range(120)]
        changed, counts = corrupt_kind(rows)
        assert counts == {"decisions_hidden": 14, "nondecisions_mislabeled_as_decision": 12}
        assert [row.id for row in changed] == [row.id for row in rows]
        assert sum(not row.kind for row in changed[:40]) == 14
        assert sum(row.kind == "decision" for row in changed[40:]) == 12
        assert (changed, counts) == corrupt_kind(rows)

    def test_growth_shape_and_reference_labels(self):
        for fixed in (False, True):
            for density in DENSITIES:
                with self.subTest(fixed=fixed, density=density):
                    rows, trials = growth(density, fixed=fixed)
                    eligible = visible(rows)
                    size = 5800 if fixed else density * 40
                    assert len(rows) == size + 200
                    assert len(eligible) == size + 120
                    assert len(exact_pairs(eligible)[0]) == 40
                    assert len(trials) == 200
                    assert len({trial.text for trial in trials}) == 200
                    assert len({(trial.family, trial.formulation) for trial in trials}) == 50
                    by_id = {row.id: row for row in eligible}
                    for trial in trials:
                        decision, reason = [by_id[item] for item in trial.required]
                        assert decision.kind == "decision"
                        assert identifiers(decision.text) == identifiers(reason.text)
