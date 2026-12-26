"""Independent issue 201 baseline-only vector and retrieval diagnostic."""
import hashlib
import json
import math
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
from knowledge_vault.embeddings.providers import SentenceTransformerProvider
from knowledge_vault.mcp.server import create_mcp_server

@pytest.mark.integration
async def test_diagnostic(postgres_url, settings):
    fixture = json.loads(Path("scripts/client200/fixture.json").read_text())
    frozen = json.loads(Path("scripts/retrieval201/frozen.json").read_text())
    rows, labels = [], {}
    for case in fixture["scenarios"]:
        for index, row in enumerate(case["planned_calls"][2]["arguments"]["assertions"]):
            rows.append(row)
            labels[row["content"]] = case["scenario"] + str(index)
    assert len(rows) == len(labels) == 19
    by_label = {label: content for content, label in labels.items()}
    texts = [row["content"] for row in rows]
    queries = [by_label["A0"], by_label["D2"], by_label["F2"],
               frozen["queries"][0], frozen["queries"][6], frozen["queries"][10]]
    # The extra frozen workshop formulation is a related-query comparison only.
    diagnostic_texts = texts + queries + [frozen["queries"][1]]
    model = "/tmp/kv201-model"
    provider = SentenceTransformerProvider(model, 384, allow_download=False)
    batch = np.asarray(await provider.embed(diagnostic_texts), dtype=np.float64)
    single = np.asarray([(await provider.embed([value]))[0] for value in diagnostic_texts], dtype=np.float64)
    assert batch.shape == single.shape == (len(diagnostic_texts), 384)
    assert np.isfinite(batch).all() and np.isfinite(single).all()
    assert np.max(np.abs(np.linalg.norm(batch, axis=1)-1)) < .0001
    cosine = np.sum(batch * single, axis=1)/(np.linalg.norm(batch, axis=1)*np.linalg.norm(single, axis=1))
    weights = Path(model)/"model.safetensors"
    digest = hashlib.sha256(weights.read_bytes()).hexdigest()
    qb = batch[19:]
    print("DIAG201_MODEL " + json.dumps({"snapshot":"bf3bf13ab40c3157080a7ab344c831b9ad18b5eb",
      "weights_sha256":digest,"provider_model_id":provider.model_id,"dimensions":384,
      "batch_single_max_abs":float(np.max(np.abs(batch-single))),
      "batch_single_min_cosine":float(np.min(cosine)),
      "query_names":["exact_A0","exact_D2","exact_F2","natural_A0","natural_D2","natural_F2","related_workshop"],
      "query_cosines":(qb @ qb.T).tolist()}), flush=True)
    cfg = settings.model_copy(update={"database_url":postgres_url,"embedding_model":model,
                                      "rate_read_per_minute":1000,"rate_write_per_minute":1000})
    container = build_container(cfg, embedder=provider)
    token=AccessToken(token="synthetic",client_id="diagnostic",subject="test-user",
                      scopes=["knowledge:read","knowledge:write"])
    context=auth_context_var.set(AuthenticatedUser(token))
    try:
        server=create_mcp_server(container)
        async with create_client_server_memory_streams() as (client_streams, server_streams), anyio.create_task_group() as tasks:
            tasks.start_soon(server._lowlevel_server.run,*server_streams,server._lowlevel_server.create_initialization_options())
            async with ClientSession(*client_streams) as client:
                await client.initialize()
                async def call(name,args):
                    result=await client.call_tool(name,args)
                    if result.is_error: raise RuntimeError(f"{name}: {result.content}")
                    return result.structured_content
                begin=await call("begin_knowledge_flush",{"idempotency_key":"diag201","declared_parts":1,"declared_items":19})
                batch_id=begin["batch_id"]
                appended=await call("append_knowledge",{"batch_id":batch_id,"part_number":1,"assertions":rows})
                assert appended["accepted"]==19 and not appended["rejected"], appended
                commit=await call("commit_knowledge_flush",{"batch_id":batch_id})
                assert commit["counts"]["inserted"]==19, commit
                async with container.database.engine.connect() as conn:
                    for idx, row in enumerate(rows):
                        vec="[" + ",".join(map(str,batch[idx].tolist())) + "]"
                        result=await conn.execute(text("UPDATE assertions SET embedding=CAST(:v AS vector), "
                          "embedding_state='ready', embedding_model=:model WHERE content=:content"),
                          {"v":vec,"model":model,"content":row["content"]})
                        assert result.rowcount==1
                    await conn.commit()
                    stored=(await conn.execute(text("SELECT content, embedding::text AS vec, embedding_model, "
                      "embedding_state FROM assertions"))).mappings().all()
                    assert len(stored)==19
                    differences=[]
                    for row in stored:
                        assert row["embedding_model"]==model and row["embedding_state"]=="ready"
                        vector=np.array(json.loads(row["vec"]),dtype=np.float64)
                        idx=texts.index(row["content"])
                        differences.append(float(np.max(np.abs(vector-batch[idx]))))
                    print("DIAG201_ROUNDTRIP " + json.dumps({"rows":len(stored),"max_abs_delta":max(differences),
                      "content_identity":len({r["content"] for r in stored})==19}), flush=True)
                    for i, query in enumerate(queries):
                        q=qb[i]
                        direct=(batch[:19] @ q)
                        order=np.argsort(-direct,kind="stable")
                        vector="[" + ",".join(map(str,q.tolist())) + "]"
                        sql=(await conn.execute(text("SELECT content, 1-(embedding <=> CAST(:v AS vector)) AS sim "
                          "FROM assertions WHERE embedding_state='ready' AND embedding_model=:model "
                          "ORDER BY embedding <=> CAST(:v AS vector), id"),
                          {"v":vector,"model":model})).mappings().all()
                        fts=(await conn.execute(text("SELECT count(*) FROM assertions WHERE search_vector "
                          "@@ websearch_to_tsquery('simple', :q)"),{"q":query})).scalar_one()
                        search=await call("search_knowledge",{"query":query,"limit":20,
                             "filters":{"statuses":["current","uncertain"]},"purpose":"maintenance"})
                        assert not search["embedding_degraded"] and len(search["results"])==19
                        target=["A0","D2","F2"][i%3]
                        direct_labels=[labels[texts[j]] for j in order]
                        sql_labels=[labels[x["content"]] for x in sql]
                        mcp_labels=[labels[x["assertion"]["content"]] for x in search["results"]]
                        sql_scores={labels[x["content"]]:x["sim"] for x in sql}
                        direct_scores={labels[texts[j]]:float(direct[j]) for j in range(19)}
                        print("DIAG201_QUERY " + json.dumps({"index":i,"target":target,
                          "exact":i<3,"direct_rank":direct_labels.index(target)+1,
                          "sql_rank":sql_labels.index(target)+1,"mcp_rank":mcp_labels.index(target)+1,
                          "direct_top":direct_labels[0],"sql_top":sql_labels[0],"mcp_top":mcp_labels[0],
                          "direct_order":direct_labels,"sql_order":sql_labels,"mcp_order":mcp_labels,
                          "direct_target_cosine":direct_scores[target],"sql_target_cosine":sql_scores[target],
                          "max_sql_dot_delta":max(abs(direct_scores[k]-sql_scores[k]) for k in direct_scores),
                          "fts_strict_count":fts},ensure_ascii=False),flush=True)
            tasks.cancel_scope.cancel()
    finally:
        auth_context_var.reset(context)
        await container.database.close()
