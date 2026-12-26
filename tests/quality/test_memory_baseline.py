"""Opt-in synthetic benchmark. Only runs on the repository's disposable fixture."""

import asyncio
import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import pytest
from sqlalchemy import event, func, select

from knowledge_vault.api.app import create_app
from knowledge_vault.domain.maintenance import ContextInput, LinkInput
from knowledge_vault.embeddings.providers import SentenceTransformerProvider
from knowledge_vault.persistence.tables import AssertionRow
from knowledge_vault.services.ranking import reciprocal_rank_fusion
from knowledge_vault.services.search import SearchService
from knowledge_vault.worker.jobs import EmbeddingWorker

from .memory_cases import scenarios
from .memory_metrics import aggregate, score


class LocalOnnx:
    """Optional offline diagnostic provider. Model files must already exist locally."""

    dimensions = 384

    def __init__(self, path, model):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model_id = model
        self.t = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.t.enable_padding()
        self.t.enable_truncation(max_length=128)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        self.session = ort.InferenceSession(
            str(path / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"]
        )

    async def embed(self, texts):
        import numpy as np

        batch = self.t.encode_batch(texts)
        mask = np.array([t.attention_mask for t in batch], dtype=np.int64)
        values = {
            "input_ids": np.array([t.ids for t in batch], dtype=np.int64),
            "attention_mask": mask,
            "token_type_ids": np.zeros_like(mask),
        }
        out = self.session.run(None, {k.name: values[k.name] for k in self.session.get_inputs()})[0]
        pooled = (out * mask[:, :, None]).sum(1) / mask.sum(1)[:, None]
        return (pooled / np.linalg.norm(pooled, axis=1)[:, None]).tolist()


def stable_id(_mapper, _conn, row):
    row.id = uuid5(NAMESPACE_URL, "kv183/" + row.content)


async def seed(container, tag, items):
    ids = []
    for offset in range(0, len(items), 100):
        part = items[offset : offset + 100]
        svc = container.ingestion
        batch = await svc.begin("test-user", f"memory-{tag}-{offset}", 1, len(part))
        accepted, rejected, _ = await svc.append("test-user", batch.id, 1, part)
        assert not rejected and accepted == len(part)
        result = await svc.commit("test-user", batch.id)
        ids.extend(item.assertion_id for item in result.items)
    assert len(set(ids)) == len(items)
    return ids


def extract_template(source):
    match = re.fullmatch(
        r"We discussed \w+\. My final (\w+) for (\w+) is (\w+) because of (.+)\.", source
    )
    if not match:
        raise ValueError("unrecognized synthetic source")
    device, place, code, reason = match.groups()
    return [
        {"kind": "decision", "content": f"I selected {code} as the {device} for {place}."},
        {"kind": "user_fact", "content": f"The deciding factor for {code} was {reason}."},
    ]


def record(s, claim):
    return dict(claim, origin="user", context_id=str(s.context), topics=[s.en, s.place.lower()])


async def populate(c, stage, cases, previous, noise):
    if stage == "alternatives":
        items = [
            record(
                s,
                {
                    "kind": "considered_option",
                    "content": f"I considered {s.code('B')} as the {s.en} for {s.place}.",
                },
            )
            for s in cases
        ]
        await seed(c, stage, items)
        return previous
    if stage == "growth":
        items = []
        for i in range(noise):
            s = cases[i % len(cases)]
            items.append(
                record(
                    s,
                    {
                        "kind": "external_fact",
                        "content": f"Catalogue item REF{i:05d} for {s.place}: {s.en} option "
                        f"with {cases[(i // len(cases) + i) % len(cases)].reason}.",
                    },
                )
            )
        await seed(c, stage, items)
        return previous
    items = []
    for s in cases:
        if not previous:
            await c.maintenance.context(ContextInput(id=s.context, name=f"{s.place} {s.en}"))
        revision = "C" if previous else "A"
        extracted = extract_template(s.source(revision))
        assert extracted == s.claims(revision)
        for j, claim in enumerate(extracted):
            item = record(s, claim)
            if previous:
                item["supersedes_id"] = str(previous[2 * s.n + j])
            items.append(item)
    ids = await seed(c, stage, items)
    for a, b in zip(ids[::2], ids[1::2], strict=True):
        await c.maintenance.link(LinkInput(source_id=b, target_id=a, kind="supports"))
    return ids


async def measure(c, stage, cases, ids, old):
    pool = {}

    def observe(text_results, vector_results):
        pool.update(text=text_results, vector=vector_results)
        return reciprocal_rank_fusion(text_results, vector_results)

    rows = defaultdict(list)
    elapsed = []
    with patch("knowledge_vault.services.search.reciprocal_rank_fusion", observe):
        for s in cases:
            pair = ids[2 * s.n : 2 * s.n + 2]
            queries = s.queries()
            if stage != "growth":
                queries = {k: queries[k] for k in ("short", "indirect")}
            else:
                queries.update(exact=s.code("C"), absent=f"KVXZ{9000 + s.n}")
            for family, q in queries.items():
                pool.clear()
                t = time.perf_counter()
                page = await c.search.search(q, limit=10, purpose="maintenance")
                elapsed.append((time.perf_counter() - t) * 1000)
                assert not page.embedding_degraded and pool["vector"]
                ranked = [h.assertion.id for h in page.results]
                assert not old.intersection(ranked)
                groups = [{x} for x in pair]
                if family == "exact":
                    groups = [set(pair)]
                if family == "absent":
                    groups = []
                row = score(groups, ranked)
                if groups:
                    row.pop("hit25")
                    row.pop("all50")
                    row.pop("recall50")
                    row["mrr10"] = row.pop("mrr25")
                    for name, channel in pool.items():
                        row[name + "_all50"] = score(groups, channel)["all50"]
                    union = list(dict.fromkeys(pool["text"] + pool["vector"]))
                    row["pool_complete"] = int(all(g.intersection(union) for g in groups))
                    row["decision5"] = int(pair[0] in ranked[:5])
                    row["reason5"] = int(pair[1] in ranked[:5])
                    row["empty_text"] = int(not pool["text"])
                rows[family].append(row)
    report = {k: aggregate(r) for k, r in rows.items()}
    report["p95_ms"] = round(sorted(elapsed)[(95 * len(elapsed) - 1) // 100], 2)
    return report


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("KV_MEMORY_RUN") != "1", reason="explicit local model required")
async def test_memory_growth(integration_container, serve, mcp_connect, raw_token):
    c = integration_container
    assert c.settings.environment == "test"
    path = os.getenv("KV_MEMORY_ONNX")
    model = c.settings.embedding_model
    provider = (
        LocalOnnx(Path(path), model)
        if path
        else SentenceTransformerProvider(
            model, c.settings.embedding_dimensions, allow_download=False
        )
    )
    c.embedder = provider
    c.search = SearchService(c.database.sessions, c.settings, provider)
    worker = EmbeddingWorker(c.database.sessions, c.settings, provider)
    cases = scenarios()
    ids = []
    old = set()
    report = {"provider": type(provider).__name__, "template_sources": 2 * len(cases)}
    noise = int(os.getenv("KV_MEMORY_NOISE", "5800"))
    assert 0 <= noise <= 24800
    event.listen(AssertionRow, "before_insert", stable_id)
    try:
        for stage in ("initial", "alternatives", "changed", "growth"):
            if stage == "changed":
                old = set(ids)
            ids = await populate(c, stage, cases, ids, noise)
            while await worker.process_once():
                pass
            async with c.database.sessions() as session:
                total = await session.scalar(select(func.count()).select_from(AssertionRow))
                ready = await session.scalar(
                    select(func.count())
                    .select_from(AssertionRow)
                    .where(
                        AssertionRow.embedding_state == "ready",
                        AssertionRow.embedding.is_not(None),
                        AssertionRow.embedding_model == c.settings.embedding_identity,
                    )
                )
            assert total == ready
            report[stage] = dict(await measure(c, stage, cases, ids, old), total=total, ready=ready)
    finally:
        event.remove(AssertionRow, "before_insert", stable_id)
    base = await serve(create_app(c))
    via = []
    scripted = []
    control = []
    async with mcp_connect(base, raw_token) as client:
        for s in cases:
            err, page = await client.call(
                "search_knowledge", dict(query=s.queries()["ru"], purpose="maintenance", limit=10)
            )
            assert not err and not page.get("embedding_degraded", False)
            texts = [h["assertion"]["content"] for h in page["results"][:5]]
            # Fixed first-page reader, blind to the gold ID and expected reason.
            chosen = next(
                (
                    t.split()[2]
                    for t in texts
                    if t.startswith("I selected ") and t.endswith(f"as the {s.en} for {s.place}.")
                ),
                None,
            )
            prefix = f"The deciding factor for {chosen} was "
            why = next((t[len(prefix) :] for t in texts if t.startswith(prefix)), None)
            scripted.append(
                {
                    "choice": int(chosen == s.code("C")),
                    "complete": int(chosen == s.code("C") and why == s.reason + "."),
                    "abstain": int(not chosen or not why),
                }
            )
            negative = f"KVXZ{9000 + s.n}"
            error, empty = await client.call(
                "search_knowledge", dict(query=negative, purpose="maintenance", limit=10)
            )
            assert not error
            control.append(
                {
                    "abstain": int(
                        all(negative not in h["assertion"]["content"] for h in empty["results"])
                    )
                }
            )
            via.append(
                score(
                    [{str(i)} for i in ids[2 * s.n : 2 * s.n + 2]],
                    [h["assertion"]["id"] for h in page["results"]],
                )
            )
    report["mcp_ru_all5"] = aggregate(via)["all5"]
    report["scripted_reader"] = aggregate(scripted)
    report["scripted_absent"] = aggregate(control)
    assert report["mcp_ru_all5"] == report["growth"]["ru"]["all5"]
    await asyncio.to_thread(
        Path(os.environ["KV_MEMORY_REPORT"]).write_text, json.dumps(report, indent=2) + "\n"
    )
