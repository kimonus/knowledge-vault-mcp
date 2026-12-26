"""#204 rerun of the bounded #201 probe: real weights, real worker, actual MCP and pgvector.

Both tokenizer paths run at equal budgets on the frozen 19 assertions and queries. Gold labels are
evaluator-only. Nothing here is tuned to them.
"""

import json
import os
from pathlib import Path

import anyio
import numpy as np
import pytest
from mcp.client.session import ClientSession
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.shared.memory import create_client_server_memory_streams
from sqlalchemy import text

from knowledge_vault.container import build_container
from knowledge_vault.embeddings import providers
from knowledge_vault.mcp.server import create_mcp_server
from knowledge_vault.worker.jobs import EmbeddingWorker

DATA = Path(os.environ["KV204_DATA"])
FROZEN = json.loads((DATA / "frozen.json").read_text())
FIXTURE = json.loads((DATA / "fixture.json").read_text())
ENGLISH = json.loads((DATA / "en.json").read_text())
GOLD = [["A0"], ["A0"], ["B0", "B1"], ["B1"], ["C1"], ["C0", "C1"],
        ["D2"], ["D0"], ["E1"], ["E0"], ["F2"], ["F3"]]  # fmt: skip


def score(ranked, required, totals):
    for k in (1, 5, 20):
        totals[f"hit{k}"] += any(label in ranked[:k] for label in required)
        totals[f"complete{k}"] += all(label in ranked[:k] for label in required)


def empty():
    return {f"{kind}{k}": 0 for kind in ("hit", "complete") for k in (1, 5, 20)}


@pytest.mark.integration
@pytest.mark.parametrize("tokenizer", ["stock", "corrected"])
async def test_probe(tokenizer, postgres_url, settings, monkeypatch):
    if tokenizer == "stock":
        monkeypatch.setattr(providers, "apply_tokenizer_contract", lambda *_: None)
    original, labels = [], {}
    for case in FIXTURE["scenarios"]:
        for index, row in enumerate(case["planned_calls"][2]["arguments"]["assertions"]):
            original.append(row)
            labels[row["content"]] = case["scenario"] + str(index)
    assert len(labels) == 19
    model = os.environ["MODEL_DIR"]
    cfg = settings.model_copy(update={"database_url": postgres_url, "embedding_model": model,
                                      "rate_read_per_minute": 10000,
                                      "rate_write_per_minute": 10000})  # fmt: skip
    provider = providers.SentenceTransformerProvider(model, 384)
    container = build_container(cfg, embedder=provider)
    worker = EmbeddingWorker(container.database.sessions, cfg, provider)
    token = AccessToken(token="synthetic", client_id="probe", subject="test-user",
                        scopes=["knowledge:read", "knowledge:write"])  # fmt: skip
    context = auth_context_var.set(AuthenticatedUser(token))
    queries = {"ru": FROZEN["queries"][:12], "en": ENGLISH}
    unknown = FROZEN["queries"][12:]
    try:
        for cell, extra in [("baseline", []), ("thematic5", FROZEN["thematic"]),
                            ("control30", FROZEN["controls"])]:  # fmt: skip
            async with container.database.engine.begin() as conn:
                await conn.execute(text(
                    "TRUNCATE confirmation_tokens, deletion_audit, knowledge_conflicts, "
                    "embedding_jobs, flush_parts, flush_batches, assertion_sources, assertions, "
                    "artifacts, knowledge_contexts, topic_aliases RESTART IDENTITY CASCADE"))
            records = original + [{"content": s, "kind": "user_fact", "origin": "user",
                                   "evidence_state": "reported"} for s in extra]  # fmt: skip
            server = create_mcp_server(container)
            async with (
                create_client_server_memory_streams() as (client_streams, server_streams),
                anyio.create_task_group() as tasks,
            ):
                tasks.start_soon(server._lowlevel_server.run, *server_streams,
                                 server._lowlevel_server.create_initialization_options())
                async with ClientSession(*client_streams) as client:
                    await client.initialize()

                    async def call(name, args):
                        result = await client.call_tool(name, args)
                        assert not result.is_error, result.content
                        return result.structured_content

                    begin = await call("begin_knowledge_flush", {
                        "idempotency_key": f"probe204-{tokenizer}-{cell}",
                        "declared_parts": 1, "declared_items": len(records)})  # fmt: skip
                    batch = begin["batch_id"]
                    appended = await call("append_knowledge", {
                        "batch_id": batch, "part_number": 1, "assertions": records})  # fmt: skip
                    assert appended["accepted"] == len(records) and not appended["rejected"]
                    commit = await call("commit_knowledge_flush", {"batch_id": batch})
                    assert commit["counts"]["inserted"] == len(records)
                    while await worker.process_once():
                        pass
                    async with container.database.engine.connect() as conn:
                        ready = (await conn.execute(text(
                            "SELECT count(*) FROM assertions WHERE embedding_state='ready' "
                            "AND embedding_model=:model"
                        ), {"model": cfg.embedding_identity})).scalar_one()  # fmt: skip
                    assert ready == len(records)
                    contents = [row["content"] for row in records]
                    stored = np.array(await provider.embed(contents))
                    names = [labels.get(c, "distractor") for c in contents]
                    for language, asked in queries.items():
                        actual, direct, ranks = empty(), empty(), []
                        for index, query in enumerate(asked):
                            result = await call("search_knowledge", {
                                "query": query, "limit": 20, "purpose": "maintenance",
                                "filters": {"statuses": ["current", "uncertain"]}})  # fmt: skip
                            assert not result["embedding_degraded"]
                            ranked = [labels.get(h["assertion"]["content"], "distractor")
                                      for h in result["results"]]  # fmt: skip
                            score(ranked, GOLD[index], actual)
                            vector = np.array((await provider.embed([query]))[0])
                            order = np.argsort(-(stored @ vector), kind="stable")
                            score([names[n] for n in order], GOLD[index], direct)
                            ranks.append({g: ranked.index(g) + 1 if g in ranked else None
                                          for g in GOLD[index]})  # fmt: skip
                        print("PROBE204 " + json.dumps({
                            "tokenizer": tokenizer, "cell": cell, "language": language,
                            "rows": len(records), "queries": 12, "mcp": actual,
                            "direct_cosine": direct, "mcp_gold_ranks": ranks}))  # fmt: skip
                    counts = []
                    for query in unknown:
                        result = await call("search_knowledge", {
                            "query": query, "limit": 20, "purpose": "maintenance"})  # fmt: skip
                        counts.append(len(result["results"]))
                    print("PROBE204_UNKNOWN " + json.dumps(
                        {"tokenizer": tokenizer, "cell": cell, "result_counts": counts}))
                tasks.cancel_scope.cancel()
    finally:
        auth_context_var.reset(context)
        await container.database.close()
