"""Disposable PostgreSQL quality smoke; full corpus is an explicit CLI run."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from knowledge_vault.domain.models import AssertionInput

from .corpus import cases
from .runner import run_benchmark

pytestmark = pytest.mark.integration

# Dev questions that text search misses since the corpus wording left the prefix fallback (#235).
# They are asserted to still miss, so that an improvement cannot leave this list stale.
EXPECTED_DEV_MISSES = frozenset({"multilingual-0", "multilingual-1", "multilingual-3"})


def _selected_cases():
    corpus = cases()
    split = os.environ.get("KNOWLEDGE_VAULT_QUALITY_SPLIT", "all")
    if split in {"dev", "held_out"}:
        corpus = tuple(case for case in corpus if case.split == split)
    if os.environ.get("KNOWLEDGE_VAULT_QUALITY_FULL") == "1":
        return corpus
    selected = {}
    for case in corpus:
        selected.setdefault(case.category, case)
    return tuple(selected.values())


async def test_source_first_quality_baseline(integration_container):
    selected = _selected_cases()
    for case in selected:
        assert case.source and case.id and case.split in {"dev", "held_out"}
        for claim in case.claims:
            AssertionInput.model_validate(claim.payload)
    mode = os.environ.get("KNOWLEDGE_VAULT_QUALITY_MODE", "text")
    distractors = int(os.environ.get("KNOWLEDGE_VAULT_QUALITY_DISTRACTORS", "0"))
    report = await run_benchmark(
        integration_container, selected, mode=mode, distractors=distractors
    )
    path = os.environ.get("KNOWLEDGE_VAULT_QUALITY_REPORT")
    if path:
        await asyncio.to_thread(
            Path(path).write_text, json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        )
    assert report["metadata"]["case_count"] == len(selected)
    assert report["evaluation_mode"] == "backend_only"
    assert report["summary"]["temporal_correct"] == 1.0
    assert report["summary"]["retrieval_case_count"] > 0
    assert report["metadata"]["extraction"].startswith("unmeasured")
    if (
        os.environ.get("KNOWLEDGE_VAULT_QUALITY_SPLIT") == "dev"
        and mode == "text"
        and len(selected) == 41
    ):
        assert {row["id"] for row in report["cases"]} >= EXPECTED_DEV_MISSES
        for row in report["cases"]:
            if "retrieval" in row:
                retrieval = row["retrieval"]
                if retrieval["recall_at_10"] is not None:
                    expected = 0.0 if row["id"] in EXPECTED_DEV_MISSES else 1.0
                    assert retrieval["recall_at_10"] == expected, row["id"]
                if retrieval["empty_result_correct"] is not None:
                    assert retrieval["empty_result_correct"], row["id"]
