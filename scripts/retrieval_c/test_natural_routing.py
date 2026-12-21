"""Offline routing regression over frozen fixture inputs and independent syntax probes."""

import ast
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from scripts.retrieval_c.fixtures import growth, independent, public
from scripts.retrieval_c.syntax import explicit_query

ROOT = Path(__file__).resolve().parents[2]


def frozen_public_queries():
    # public() imports the integration suite only to read FIXTURE. Extract its literal
    # unchanged to run the actual fixture query generator without DB/test dependencies.
    module_name = "tests.quality.test_memory_regressions"
    source = ROOT / "tests/quality/test_memory_regressions.py"
    tree = ast.parse(source.read_text())
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "FIXTURE" for t in node.targets)
    )
    module = ModuleType(module_name)
    module.FIXTURE = ast.literal_eval(assignment.value)
    with patch.dict(sys.modules, {module_name: module}):
        return public()[1]


class NaturalRoutingTests(unittest.TestCase):
    def test_all_frozen_inputs(self):
        # The query manifest is invariant with corpus density and control size.
        groups = {
            "public": frozen_public_queries(),
            "independent": independent()[1],
            "growth": growth(0, False)[1],
        }
        self.assertEqual(groups["growth"], growth(145, True)[1])
        counts = {"natural": 0, "identifier": 0, "explicit": 0}
        for group, queries in groups.items():
            for query in queries:
                with self.subTest(group=group, family=query.family, text=query.text):
                    if query.family == "exclusion":
                        self.assertEqual(explicit_query(query.text), query.text)
                        counts["explicit"] += 1
                    elif query.exact:
                        self.assertIsNone(explicit_query(query.text))
                        counts["identifier"] += 1
                    else:
                        counts["natural"] += 1
                        self.assertIsNone(explicit_query(query.text))
        self.assertEqual(counts, {"natural": 230, "identifier": 48, "explicit": 1})

    def test_unseen_natural_conjunction(self):
        for query in (
            "Which fern did we choose and why?",
            "Which fern did we choose and why",
            "compare two types of moss and fern",
            "fern and moss",
            "And what about the moss?",
            "What is fir and pine, exactly?",
            "Jaki mech i paproć (w ogrodzie)?",
        ):
            with self.subTest(query=query):
                self.assertIsNone(explicit_query(query))

    def test_explicit_controls(self):
        for query, normalized in (
            ("fern OR moss", "fern OR moss"),
            ("fern or moss", "fern OR moss"),
            ("fern oR moss", "fern OR moss"),
            ("fern AND moss", "fern moss"),
            ("fern and moss or pine", "fern moss OR pine"),
            ("fern nOt moss", "fern -moss"),
            ("fern -moss", "fern -moss"),
            ('"fern and moss"', '"fern and moss"'),
            ('fern and "green moss"', 'fern "green moss"'),
        ):
            with self.subTest(query=query):
                self.assertEqual(explicit_query(query), normalized)

    def test_explicit_invalid_never_relaxes(self):
        for query in (
            "fern AND",
            "AND fern",
            "fern AND OR moss",
            "fern or",
            "fern or moss?",
            "fern or (moss and pine)",
            "fern nOt",
            '"fern and moss',
            "fern and -ZX-72",
            "fern AND ZX-72",
            "fern OR ZX-72",
            '"ZX-72"',
            "fern | moss",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                explicit_query(query)


if __name__ == "__main__":
    unittest.main()
