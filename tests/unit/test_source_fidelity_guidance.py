"""The fidelity rules every ingesting client is given (#216). Behaviour is not measured here."""

from pathlib import Path

import pytest

from knowledge_vault.config import Settings
from knowledge_vault.ingestion_policy import (
    CORE_INSTRUCTIONS,
    METADATA_INSTRUCTIONS,
    build_ingestion_instructions,
)

SKILL = Path(__file__).parents[2] / "plugin/knowledge-vault/skills/flush-knowledge/SKILL.md"


def _plain(text: str) -> str:
    return " ".join(text.replace("`", "").split()).lower()


def _instructions(policy: str) -> str:
    settings = Settings(environment="test", ingestion_policy=policy)
    return build_ingestion_instructions(
        policy=settings.ingestion_policy,
        version=settings.ingestion_policy_version,
        max_batch_items=10,
        max_part_items=5,
        max_parts=2,
        artifact_max_chunk_chars=100,
        artifact_max_chunks=2,
        max_check_candidates=5,
    )


@pytest.mark.parametrize(
    "rule",
    [
        "language of the statement it comes from",
        "only when the user explicitly asks to store that text translated",
        "asking for a translation in conversation permits nothing else",
        "a proposal is not the user's",
        "a negation stays negated",
        "borrowing is not renting",
        "with its stated reason",
        "invent no dates, provenance, links or supersession",
        "not that it is confirmed",
    ],
)
def test_server_rules_cannot_be_replaced_by_operator_policy(rule):
    assert rule in _plain(_instructions("Keep only quantities."))


def test_clients_that_keep_only_the_opening_still_see_language_and_actor():
    opening = _plain(CORE_INSTRUCTIONS[:512])
    assert "source language, actor, modality" in opening


def test_language_rule_is_general_and_stated_once():
    # It used to sit only among the temporal identity rules.
    assert "keep original" not in _plain(METADATA_INSTRUCTIONS)
    assert _plain(_instructions("x")).count("language of the statement it comes from") == 1


@pytest.mark.parametrize(
    "rule",
    [
        "language of the statement it comes from",
        "only when the user explicitly asks to store that text translated",
        "asking for a translation in conversation permits nothing else",
        "a proposal is not the user's decision",
        "borrowing is not renting",
        "stated reason",
    ],
)
def test_flush_skill_says_the_same(rule):
    assert rule in _plain(SKILL.read_text(encoding="utf-8"))
