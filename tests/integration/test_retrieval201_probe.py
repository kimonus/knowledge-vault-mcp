"""Issue 201 bounded synthetic retrieval probe: three cells, real model, actual MCP."""
import json
import math
import time
from pathlib import Path

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.shared.memory import create_client_server_memory_streams
from sqlalchemy import text

from knowledge_vault.container import build_container
from knowledge_vault.embeddings.providers import SentenceTransformerProvider
from knowledge_vault.mcp.server import create_mcp_server

FROZEN = json.loads(Path("scripts/retrieval201/frozen.json").read_text())
FIXTURE = json.loads(Path("scripts/client200/fixture.json").read_text())
# Gold labels are strictly evaluator-only; never sent to MCP or inserted in stored records.
GOLD = [["A0"], ["A0"], ["B0", "B1"], ["B1"], ["C1"], ["C0", "C1"],
        ["D2"], ["D0"], ["E1"], ["E0"], ["F2"], ["F3"], [], [], [], []]

@pytest.mark.integration
async def test_probe(postgres_url, settings):
    assert len(FROZEN["queries"]) == 16
    assert len(FROZEN["thematic"]) == len(FROZEN["controls"]) == 30
    original = []
    labels = {}
    for case in FIXTURE["scenarios"]:
        for index, row in enumerate(case["planned_calls"][2]["arguments"]["assertions"]):
            original.append(row)
            labels[row["content"]] = case["scenario"] + str(index)
    assert len(original) == 19 and len(labels) == 19
    all_texts = [x["content"] for x in original] + FROZEN["thematic"] + FROZEN["controls"]
    assert len(set(all_texts)) == 79
    model = "/tmp/kv201-model"
    cfg = settings.model_copy(update={"database_url": postgres_url, "embedding_model": model,
                                      "rate_read_per_minute": 1000, "rate_write_per_minute": 1000})
    provider = SentenceTransformerProvider(model, 384, allow_download=False)
    container = build_container(cfg, embedder=provider)
    vectors = await provider.embed(all_texts)
    assert len(vectors) == 79
    for v in vectors:
        assert len(v) == 384 and all(math.isfinite(x) for x in v)
        assert abs(sum(x*x for x in v) - 1) < 0.0001
    vectors_by_content = dict(zip(all_texts, vectors, strict=True))
    print("PROBE201_MODEL " + json.dumps({"snapshot":"bf3bf13ab40c3157080a7ab344c831b9ad18b5eb",
          "dimensions":384, "normalized":True, "vectors":len(vectors), "worker":"manual provider vector insertion; not worker",
          "limit":20, "candidate_limit_per_source":100, "statuses":["current","uncertain"],
          "raw_candidate_recall":"not measured"}), flush=True)
    token = AccessToken(token="synthetic", client_id="probe", subject="test-user",
                        scopes=["knowledge:read", "knowledge:write"])
    context = auth_context_var.set(AuthenticatedUser(token))
    try:
        for cell, extra in [("baseline", []), ("thematic5", FROZEN["thematic"]),
                            ("control30", FROZEN["controls"])]:
            async with container.database.engine.begin() as conn:
                await conn.execute(text("TRUNCATE confirmation_tokens, deletion_audit, knowledge_conflicts, "
                    "embedding_jobs, flush_parts, flush_batches, assertion_sources, assertions, artifacts, "
                    "knowledge_contexts, topic_aliases RESTART IDENTITY CASCADE"))
            records = original + [{"content": s, "kind":"user_fact", "origin":"user",
                                   "evidence_state":"reported"} for s in extra]
            server = create_mcp_server(container)
            async with create_client_server_memory_streams() as (client_streams, server_streams), anyio.create_task_group() as tasks:
                tasks.start_soon(server._lowlevel_server.run, *server_streams,
                                 server._lowlevel_server.create_initialization_options())
                async with ClientSession(*client_streams) as client:
                    await client.initialize()
                    async def call(name, args):
                        result = await client.call_tool(name, args)
                        if result.is_error:
                            raise RuntimeError(f"{name}: {result.content}")
                        return result.structured_content
                    begin = await call("begin_knowledge_flush", {"idempotency_key":"probe201-"+cell,
                                        "declared_parts":1,"declared_items":len(records)})
                    batch = begin["batch_id"]
                    appended = await call("append_knowledge", {"batch_id":batch,"part_number":0,
                                                               "assertions":records})
                    assert appended["accepted"] == len(records) and not appended["rejected"], appended
                    commit = await call("commit_knowledge_flush", {"batch_id":batch})
                    assert commit["counts"]["inserted"] == len(records), commit
                    async with container.database.engine.begin() as conn:
                        rows = (await conn.execute(text("SELECT content FROM assertions"))).scalars().all()
                        assert len(rows) == len(records) and set(rows) == {x["content"] for x in records}
                        for content in rows:
                            vector = "[" + ",".join(map(str, vectors_by_content[content])) + "]"
                            result = await conn.execute(text("UPDATE assertions SET embedding=CAST(:vector AS vector), "
                                "embedding_state='ready', embedding_model=:model WHERE content=:content"),
                                {"vector":vector,"model":model,"content":content})
                            assert result.rowcount == 1
                        ready = (await conn.execute(text("SELECT count(*) FROM assertions WHERE embedding_state='ready' "
                            "AND embedding IS NOT NULL AND embedding_model=:model"), {"model":model})).scalar_one()
                        assert ready == len(records)
                    aggregate = {"hit1":0,"hit5":0,"hit20":0,"complete1":0,"complete5":0,"complete20":0}
                    for i, query in enumerate(FROZEN["queries"]):
                        t0 = time.perf_counter()
                        result = await call("search_knowledge", {"query":query,"limit":20,
                                               "filters":{"statuses":["current","uncertain"]},
                                               "purpose":"maintenance"})
                        elapsed = time.perf_counter()-t0
                        assert not result["embedding_degraded"]
                        hits = result["results"]
                        ranked = [labels.get(h["assertion"]["content"], "distractor") for h in hits]
                        ranks = {label: (ranked.index(label)+1 if label in ranked else None) for label in labels.values()}
                        required = GOLD[i]
                        metrics = {}
                        if required:
                            for k in (1,5,20):
                                metrics["hit"+str(k)] = any(ranks[x] is not None and ranks[x] <= k for x in required)
                                metrics["complete"+str(k)] = all(ranks[x] is not None and ranks[x] <= k for x in required)
                                aggregate["hit"+str(k)] += metrics["hit"+str(k)]
                                aggregate["complete"+str(k)] += metrics["complete"+str(k)]
                        print("PROBE201_QUERY " + json.dumps({"cell":cell,"query_index":i,"query":query,
                              "gold":required,"ranks":ranks,"ranked":ranked,"result_count":len(hits),
                              "latency_seconds":elapsed,"metrics":metrics}, ensure_ascii=False), flush=True)
                    print("PROBE201_CELL " + json.dumps({"cell":cell,"rows":len(records),"positive_queries":12,
                          "aggregate":aggregate,"unknown_queries":4}, ensure_ascii=False), flush=True)
                tasks.cancel_scope.cancel()
    finally:
        auth_context_var.reset(context)
        await container.database.close()
