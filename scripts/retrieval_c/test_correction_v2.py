"""Standalone narrow tests: python -m unittest scripts.retrieval_c.test_correction_v2."""

import unittest

from scripts.retrieval_c.correction_v2 import audit
from scripts.retrieval_c.syntax import explicit_query, identifiers, query_identifiers


class CorrectionTests(unittest.TestCase):
    def test_explicit_syntax(self):
        for query, expected in (
            ("telescope or kiln", "telescope OR kiln"),
            ("telescope Or kiln", "telescope OR kiln"),
            ("telescope AND stargazing", "telescope stargazing"),
            ("telescope not cheaper", "telescope -cheaper"),
            ('"mountain stargazing"', '"mountain stargazing"'),
            ('"rock or roll"', '"rock or roll"'),
        ):
            with self.subTest(query=query):
                self.assertEqual(explicit_query(query), expected)
        self.assertIsNone(explicit_query("Which telescope?"))

    def test_explicit_rejects_unsupported(self):
        for query in (
            "telescope -AZR-732",
            "AZR-732 OR telescope",
            '"AZR-732"',
            "telescope NOT AZR-732",
            "telescope or",
            "OR telescope",
            "telescope AND OR kiln",
            "telescope AND (kiln OR vessel)",
            '"unfinished',
            '"one"two',
            "telescope | vessel",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                explicit_query(query)

    def test_protected_identifier_detection(self):
        self.assertEqual(query_identifiers("telescope -AZR-732"), ["AZR-732"])
        self.assertEqual(identifiers("AZR-732 AZR-73 azr-732"), ["AZR-732", "AZR-73", "azr-732"])
        self.assertIsNone(explicit_query("AZR-732"))

    def test_corrected_negative_denominators(self):
        corrected = audit()
        for arm in ("baseline", "morph", "topic", "intent_fixed"):
            report = corrected["corrected_negative"][arm]["by_category"]
            self.assertEqual(report["insufficient_information"]["n"], 3)
            self.assertEqual(report["insufficient_information"]["nonempty"], 0)
            self.assertEqual(report["supported_negative"]["evidence_hit"], int(arm != "baseline"))
            self.assertEqual(report["other_actor"]["evidence_hit"], 0)
        self.assertFalse(corrected["semantic_false_support_measured"])
        self.assertFalse(corrected["collision_control"]["identity_established"])


if __name__ == "__main__":
    unittest.main()
