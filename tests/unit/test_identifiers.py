"""Which query tokens are treated as case-sensitive identifiers (issue #214)."""

import re

import pytest

from knowledge_vault.services.identifiers import (
    MAX_IDENTIFIERS,
    exact_before_conflicting,
    protected_identifiers,
    replace_with_exact,
    spelling,
    whole_token_pattern,
)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Valve-X3 threshold", ["Valve-X3"]),
        ("What is valve-x3's limit?", ["valve-x3"]),
        ("set MAX_RETRIES and max_retries.", ["MAX_RETRIES", "max_retries"]),
        ("where is __init__ in src/app_v2.py:", ["__init__", "src/app_v2.py"]),
        ("is UTF-8 or COVID-19 meant", ["UTF-8", "COVID-19"]),
        ("узел_7, порог", ["узел_7"]),
        # Backticks are literal: nothing is trimmed from them.
        ("`PATH` variable", ["PATH"]),
        ("`Set` or `set`", ["Set", "set"]),
        ("`A5`, `getValue()`, `foo::`", ["A5", "getValue()", "foo::"]),
        # Single words and quantities need backticks.
        ("A5 binder, x86, sha256, ipv6, mp3", []),
        ("GitHub and PostgreSQL in Warsaw", []),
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
        ("lib::valve-x3", True),
        ("valve-x30", False),
        ("valve-x3b", False),
        ("myvalve-x3", False),
        ("valve-x3-old", False),
        ("valve-x3.bak", False),
        ("pre.valve-x3", False),
        ("Valve-X3", False),
    ],
)
def test_whole_token_boundaries(content, found):
    assert bool(re.search(whole_token_pattern("valve-x3"), content)) is found


@pytest.mark.parametrize(
    ("content", "level", "wrong_only"),
    [
        ("Relay_07 and PumpCtl-2 are wired", 2, False),
        ("Relay_07 timeout is 10", 2, False),
        ("Relay_07 pumpctl-2 timeout is 10", 1, True),
        ("Relay_07 (formerly relay_07)", 1, False),
        ("pumpctl-2 only", 0, True),
        ("Relay_070 is another part", 0, False),
        ("nothing related", None, False),
    ],
)
def test_each_identifier_is_judged_on_its_own(content, level, wrong_only):
    found = spelling(content, ["Relay_07", "PumpCtl-2"])
    assert (found.level, found.wrong_only) == (level, wrong_only)


def test_asking_for_both_spellings_makes_neither_wrong():
    found = spelling("Valve-X3 and valve-x3 differ", ["Valve-X3", "valve-x3"])
    assert (found.level, found.wrong_only) == (2, False)


def _order(records: dict[str, str], asked: list[str]) -> list[str]:
    spellings = {name: spelling(content, asked) for name, content in records.items()}
    return exact_before_conflicting(list(records), spellings)


def test_exact_records_rise_only_past_conflicting_ones():
    records = {
        "answer": "the limit is 36",
        "wrong": "Valve-X3 limit",
        "note": "unrelated",
        "mixed": "Valve-X3 and valve-x3 differ",
        "exact": "valve-x3 limit",
    }
    assert _order(records, ["valve-x3"]) == ["answer", "exact", "mixed", "wrong", "note"]


def _replace(ranked: list[str], incoming: list[str], records: dict[str, str]):
    spellings = {name: spelling(text, ["valve-x3"]) for name, text in records.items()}
    return replace_with_exact(ranked, incoming, spellings)


RECOVERY = {
    "note": "unrelated",
    "wrong": "Valve-X3",
    "mixed": "valve-x3 Valve-X3",
    "mixed2": "valve-x3, not VALVE-X3",
    "pure": "valve-x3",
    "pure2": "valve-x3 again",
}


@pytest.mark.parametrize(
    ("ranked", "incoming", "result"),
    [
        # A pure record replaces the lowest mixed one when nothing weaker is retained.
        (["mixed", "mixed2"], ["pure"], ["mixed", "pure"]),
        # A mixed record never replaces a pure or an equally mixed one.
        (["pure", "mixed"], ["mixed2"], ["pure", "mixed"]),
        (["pure", "wrong"], ["mixed"], ["pure", "mixed"]),
        (["mixed", "note"], ["mixed2"], ["mixed", "mixed2"]),
        # Lowest-ranked weaker record first; a recovered record is not replaced again.
        (["note", "pure2", "mixed"], ["pure", "mixed2"], ["pure2", "pure", "mixed2"]),
    ],
)
def test_recovery_replaces_only_weaker_records(ranked, incoming, result):
    candidates, added = _replace(ranked, incoming, RECOVERY)
    assert candidates == result
    assert len(candidates) == len(ranked)
    assert added == [item for item in result if item not in ranked]


def test_the_number_of_identifiers_alone_moves_nothing():
    records = {"one": "Relay_07 timeout", "both": "Relay_07 and PumpCtl-2"}
    assert _order(records, ["Relay_07", "PumpCtl-2"]) == ["one", "both"]


def test_nothing_moves_without_a_conflict():
    records = {"other": "tidy the shelf", "plain": "nothing here", "exact": "uses UTF-8"}
    assert _order(records, ["UTF-8"]) == list(records)
