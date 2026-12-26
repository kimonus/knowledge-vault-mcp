"""#207: the unchanged #183 baseline, plus a passive record of both candidate channels."""

import asyncio
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from . import test_memory_baseline as baseline
from .memory_cases import scenarios

FAMILIES = ("short", "indirect", "ru", "en", "pl", "exact", "absent")  # final-stage order


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("KV_MEMORY_RUN") != "1", reason="explicit local model required")
async def test_memory_channels(integration_container, serve, mcp_connect, raw_token, monkeypatch):
    calls = []
    fuse = baseline.reciprocal_rank_fusion

    def observe(text_results, vector_results):
        calls.append((list(text_results), list(vector_results)))
        return fuse(text_results, vector_results)

    monkeypatch.setattr(baseline, "reciprocal_rank_fusion", observe)
    await baseline.test_memory_growth(integration_container, serve, mcp_connect, raw_token)

    cases = scenarios()
    final = calls[-len(cases) * len(FAMILIES) :]
    counts = {
        f: dict.fromkeys(("decision_text", "decision_vector", "reason_text", "reason_vector"), 0)
        for f in FAMILIES[:5]
    }
    for index, (text, vector) in enumerate(final):
        case, family = cases[index // len(FAMILIES)], FAMILIES[index % len(FAMILIES)]
        if family not in counts:
            continue
        gold = [str(uuid5(NAMESPACE_URL, "kv183/" + c["content"])) for c in case.claims("C")]
        for record, wanted in zip(("decision", "reason"), gold, strict=True):
            for channel, ids in (("text", text), ("vector", vector)):
                counts[family][f"{record}_{channel}"] += int(wanted in map(str, ids))
    await asyncio.to_thread(
        Path(os.environ["KV_CHANNEL_REPORT"]).write_text, json.dumps(counts, indent=2) + "\n"
    )
