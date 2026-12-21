"""Exercise new contracts through authenticated HTTP and Streamable HTTP MCP."""

from uuid import uuid4

import httpx2
import pytest

from knowledge_vault.api.app import create_app

pytestmark = [pytest.mark.contract, pytest.mark.integration]


async def test_ingestion_revision_and_temporal_replay_across_transports(
    integration_container, raw_token, serve, mcp_connect
):
    base = await serve(create_app(integration_container))
    payload = {
        "content": "The synthetic fixture is enabled.",
        "kind": "configuration",
        "origin": "user",
        "claim_key": str(uuid4()),
        "confidence": 0.3,
        "temporal": {
            "identity": {
                "subject": "fixture",
                "property": "mode",
                "scope": "test",
                "state_type": "configuration",
            },
            "evidence_key": "transport-first",
            "value": "enabled",
            "mode": "snapshot",
        },
    }
    async with (
        mcp_connect(base, raw_token) as mcp,
        httpx2.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {raw_token}"}) as http,
    ):

        async def call(name, arguments):
            error, data = await mcp.call(name, arguments)
            assert not error, data
            return data

        async def flush_mcp(item):
            batch = await call(
                "begin_knowledge_flush",
                {"idempotency_key": str(uuid4()), "declared_parts": 1, "declared_items": 1},
            )
            batch_id = batch["batch_id"]
            await call(
                "append_knowledge", {"batch_id": batch_id, "part_number": 1, "assertions": [item]}
            )
            return await call("commit_knowledge_flush", {"batch_id": batch_id})

        first = await flush_mcp(payload)
        aid = first["assertion_ids"][0]
        before = await call("get_knowledge", {"assertion_id": aid, "purpose": "maintenance"})
        enriched = {
            **payload,
            "confidence": 1.0,
            "sources": [{"url": "https://example.test/transport"}],
            "temporal": {**payload["temporal"], "evidence_key": "transport-second"},
        }
        result = await flush_mcp(enriched)
        batch = await http.post(
            "/api/v1/flushes",
            json={"idempotency_key": str(uuid4()), "declared_parts": 1, "declared_items": 1},
        )
        assert batch.status_code == 201
        path = f"/api/v1/flushes/{batch.json()['batch_id']}"
        assert (
            await http.put(f"{path}/parts/1", json={"assertions": [enriched]})
        ).status_code == 200
        replay = (await http.post(f"{path}/commit")).json()
        assert (
            replay["items"][0]["ignored_fields"]
            == result["items"][0]["ignored_fields"]
            == ["confidence"]
        )
        assert (
            replay["items"][0]["identity_basis"]
            == result["items"][0]["identity_basis"]
            == "claim_key"
        )
        assert replay["readback_ids"] == [aid]
        stale = {
            "assertion_id": aid,
            "expected_revision": before["revision"],
            "idempotency_key": str(uuid4()),
            "changes": {"sources": []},
        }
        assert (await http.post("/api/v1/metadata", json=stale)).status_code == 409
        error, message = await mcp.call("update_knowledge_metadata", {"request": stale})
        assert error and "revision changed" in message
        after = (
            await http.get(f"/api/v1/assertions/{aid}", params={"purpose": "maintenance"})
        ).json()
        assert after["revision"] == before["revision"] + 1
        assert len(after["sources"]) == 1


async def test_maintenance_transports_and_scope_boundaries(
    integration_container, raw_token, reader_token, serve, mcp_connect
):
    c = integration_container
    base = await serve(create_app(c))
    context_id = str(uuid4())
    async with (
        mcp_connect(base, raw_token) as mcp,
        httpx2.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {raw_token}"}) as http,
    ):

        async def call(name, arguments=None):
            error, data = await mcp.call(name, arguments)
            assert not error, data
            return data

        context = {"id": context_id, "name": "Synthetic test room", "aliases": ["test room"]}
        assert (await call("create_knowledge_context", {"context": context}))["id"] == context_id
        assert (await call("get_knowledge_context", {"context_id": context_id}))["name"] == context[
            "name"
        ]
        assert (await http.post("/api/v1/contexts", json=context)).json()["id"] == context_id
        assert (await http.get(f"/api/v1/contexts/{context_id}")).json()["id"] == context_id
        batch = await call(
            "begin_knowledge_flush",
            {
                "idempotency_key": str(uuid4()),
                "declared_parts": 1,
                "declared_items": 2,
            },
        )
        await call(
            "append_knowledge",
            {
                "batch_id": batch["batch_id"],
                "part_number": 1,
                "assertions": [
                    {
                        "content": "Synthetic question about the test room.",
                        "kind": "open_question",
                        "origin": "user",
                        "context_id": context_id,
                        "workflow_state": "unresolved",
                    },
                    {
                        "content": "Synthetic observation answers the room question.",
                        "kind": "artifact_observation",
                        "origin": "user",
                        "context_id": context_id,
                    },
                ],
            },
        )
        ids = (await call("commit_knowledge_flush", {"batch_id": batch["batch_id"]}))[
            "assertion_ids"
        ]
        update = {
            "assertion_id": ids[1],
            "expected_revision": 1,
            "idempotency_key": str(uuid4()),
            "changes": {"confidence": 0.6, "evidence_state": "reported"},
            "dry_run": True,
        }
        assert (await call("update_knowledge_metadata", {"request": update}))["dry_run"]
        update["dry_run"] = False
        assert (await http.post("/api/v1/metadata", json=update)).json()["revision"] == 2
        assert (await call("update_knowledge_metadata", {"request": update}))["replayed"]
        bad_revision = {**update, "idempotency_key": str(uuid4())}
        assert (await http.post("/api/v1/metadata", json=bad_revision)).status_code == 409
        link = {"source_id": ids[0], "target_id": ids[1], "kind": "resolves"}
        assert (await call("link_knowledge", {"link": link}))["kind"] == "resolves"
        assert (await http.post("/api/v1/links", json=link)).json()["kind"] == "resolves"
        assert len((await call("get_related_knowledge", {"assertion_id": ids[0]}))["links"]) == 1
        assert len((await http.get(f"/api/v1/assertions/{ids[0]}/related")).json()["links"]) == 1
        alias = {"alias": "комната", "canonical": "room"}
        assert (await call("add_knowledge_topic_alias", {"alias": alias}))["aliases"] == {
            "комната": "room"
        }
        assert (await http.post("/api/v1/topic-aliases", json=alias)).status_code == 200
        assert (await call("list_knowledge_topic_aliases"))["aliases"] == (
            await http.get("/api/v1/topic-aliases")
        ).json()["aliases"]
        assert (await call("review_knowledge"))["items"] == (
            await http.get("/api/v1/review")
        ).json()["items"]
        assert (await call("find_knowledge_curation_candidates", {"context_id": context_id}))[
            "inspected"
        ] == 2
        assert (
            await http.get("/api/v1/curation-candidates", params={"context_id": context_id})
        ).json()["inspected"] == 2
        report = {"assertion_ids": ids, "event_id": str(uuid4())}
        assert (await call("report_knowledge_usage", {"report": report}))["recorded"] == 2
        assert (await http.post("/api/v1/usage", json=report)).json()["recorded"] == 0
        assert (
            await http.get(f"/api/v1/assertions/{ids[0]}", params={"purpose": "maintenance"})
        ).json()["usage"]["use_count"] == 1
        assert (
            await http.post("/api/v1/metadata", json={**update, "extra": "forbidden"})
        ).status_code == 422

    async with (
        mcp_connect(base, reader_token) as mcp,
        httpx2.AsyncClient(
            base_url=base, headers={"Authorization": f"Bearer {reader_token}"}
        ) as http,
    ):
        for name, arguments in (
            ("create_knowledge_context", {"context": context}),
            ("update_knowledge_metadata", {"request": update}),
            ("link_knowledge", {"link": link}),
            ("add_knowledge_topic_alias", {"alias": alias}),
            ("report_knowledge_usage", {"report": report}),
        ):
            error, result = await mcp.call(name, arguments)
            assert error and "forbidden" in result
        for path, body in (
            ("contexts", context),
            ("metadata", update),
            ("links", link),
            ("topic-aliases", alias),
            ("usage", report),
        ):
            assert (await http.post(f"/api/v1/{path}", json=body)).status_code == 403
        assert (await http.get("/api/v1/review")).status_code == 200
