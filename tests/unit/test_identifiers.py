"""Which query tokens are treated as case-sensitive identifiers (issue #214)."""

import re

import pytest

from knowledge_vault.services.identifiers import (
    MAX_IDENTIFIERS,
    exact_case_tier,
    only_other_case,
    protected_identifiers,
    whole_token_pattern,
)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Valve-X3 threshold", ["Valve-X3"]),
        ("What is valve-x3's limit?", ["valve-x3"]),
        ("set MAX_RETRIES and max_retries.", ["MAX_RETRIES", "max_retries"]),
        ("where is __init__ in src/app_v2.py:", ["__init__", "src/app_v2.py"]),
        ("`PATH` variable", ["PATH"]),
        ("`Set` or `set`", ["Set", "set"]),
        ("`getValue()`", ["getValue"]),
        ("`items[0]`, please", ["items[0]"]),
        ("узел_7, порог", ["узел_7"]),
        # Ordinary language, numbers and quantities are not identifiers.
        ("Warsaw weather in May", []),
        ("GitHub and PostgreSQL", []),
        ("5GB in 2026 at 10:30, 3rd floor", []),
        ("well-known e-mail address", []),
        ("`two words`", []),
        ("", []),
    ],
)
def test_protected_identifiers(query, expected):
    assert protected_identifiers(query) == expected


def test_work_per_query_is_bounded():
    query = " ".join(f"id_{n}" for n in range(50))
    assert len(protected_identifiers(query)) == MAX_IDENTIFIERS


@pytest.mark.parametrize(
    ("content", "found"),
    [
        ("valve-x3", True),
        ("Stop valve-x3.", True),
        ("(valve-x3): off", True),
        ("`valve-x3`,", True),
        ("valve-x30", False),
        ("valve-x3b", False),
        ("myvalve-x3", False),
        ("valve-x3-old", False),
        ("valve-x3.bak", False),
        ("pre.valve-x3", False),
        ("lib::valve-x3", True),
        ("Valve-X3", False),
    ],
)
def test_whole_token_boundaries(content, found):
    assert bool(re.search(whole_token_pattern("valve-x3"), content)) is found


def test_tiers_prefer_unambiguous_exact_case():
    asked = ["valve-x3"]
    assert exact_case_tier("valve-x3 is 36", asked) == (2, 1)
    assert exact_case_tier("Valve-X3 and valve-x3 differ", asked) == (1, 1)
    assert exact_case_tier("Valve-X3 is 24", asked) == (0, 0)
    assert exact_case_tier("Valve-X3 and valve-x3", ["Valve-X3", "valve-x3"]) == (2, 2)
    assert only_other_case("Valve-X3 is 24", asked)
    assert not only_other_case("unrelated", asked)
