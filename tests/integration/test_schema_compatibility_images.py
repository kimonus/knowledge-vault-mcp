"""Run every older application the head revision claims to support against its schema (#234).

Opt-in: CI builds one image per revision from the commit in tests/fixtures/schema_images.json and
names them in KNOWLEDGE_VAULT_COMPAT_IMAGES as a JSON object of revision to image.
"""

import hashlib
import hmac
import json
import os
import secrets
import time
from uuid import uuid4

import docker
import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from testcontainers.community.postgres import PostgresContainer

from conftest import POSTGRES_IMAGE

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("KNOWLEDGE_VAULT_COMPAT_IMAGES"),
        reason="images built from the pinned commits required",
    ),
]


def _claimed() -> list[str]:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    chain = [item.revision for item in script.walk_revisions()][::-1]
    floor = script.get_revision(chain[-1]).module.OLDEST_COMPATIBLE_REVISION
    return chain[chain.index(floor) : -1]


def _until(check, message: str) -> None:
    for _attempt in range(150):
        try:
            if check():
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    pytest.fail(message)


@pytest.mark.parametrize("revision", _claimed())
def test_older_application_reads_and_writes_on_head(monkeypatch, revision) -> None:
    image = json.loads(os.environ["KNOWLEDGE_VAULT_COMPAT_IMAGES"])[revision]
    client = docker.from_env()
    # The image must really be an application of that head, or it proves nothing.
    heads = client.containers.run(image, ["heads"], entrypoint="alembic", remove=True)
    assert heads.decode().split()[0] == revision
    network = client.networks.create("kv-compat-" + uuid4().hex[:12])
    password, token, pepper = (secrets.token_urlsafe(32) for _ in range(3))
    containers = []
    try:
        with (
            PostgresContainer(
                POSTGRES_IMAGE,
                username="compat",
                password=password,
                dbname="compat",
                driver="psycopg",
            )
            .with_network(network)
            .with_network_aliases("database") as db
        ):
            url = db.get_connection_url(driver=None)
            monkeypatch.setenv("KNOWLEDGE_VAULT_DATABASE_URL", url)
            monkeypatch.setenv("KNOWLEDGE_VAULT_ENVIRONMENT", "test")
            command.upgrade(Config("alembic.ini"), "head")
            environment = {
                "KNOWLEDGE_VAULT_ENVIRONMENT": "test",
                "KNOWLEDGE_VAULT_DATABASE_URL": f"postgresql+psycopg://compat:{password}@database:5432/compat",
                "KNOWLEDGE_VAULT_TOKEN_PEPPER": pepper,
                "KNOWLEDGE_VAULT_BOOTSTRAP_TOKENS": json.dumps(
                    [
                        {
                            "principal_id": "compat-probe",
                            "sha256": hmac.new(
                                pepper.encode(), token.encode(), hashlib.sha256
                            ).hexdigest(),
                            "scopes": ["knowledge:read", "knowledge:write", "knowledge:admin"],
                        }
                    ]
                ),
                "KNOWLEDGE_VAULT_EMBEDDINGS_ENABLED": "false",
                "KNOWLEDGE_VAULT_PUBLIC_BASE_URL": "https://compat.test",
                "KNOWLEDGE_VAULT_AUTH_ISSUER_URL": "https://compat.test",
            }
            options = {
                "detach": True,
                "network": network.name,
                "read_only": True,
                "tmpfs": {"/tmp": "rw,size=64m"},  # noqa: S108 - private container tmpfs
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "environment": environment,
            }
            api = client.containers.run(image, ports={"8000/tcp": None}, **options)
            containers.append(api)
            containers.append(
                client.containers.run(image, entrypoint="knowledge-vault-worker", **options)
            )
            api.reload()
            port = api.attrs["NetworkSettings"]["Ports"]["8000/tcp"][0]["HostPort"]
            with httpx.Client(
                base_url="http://127.0.0.1:" + port,
                headers={"Authorization": f"Bearer {token}"},
                timeout=5,
            ) as http:
                _until(
                    lambda: http.get("/health/ready").status_code == 200,
                    "older API did not become ready",
                )

                def save(content: str) -> str:
                    begun = http.post(
                        "/api/v1/flushes",
                        json={
                            "idempotency_key": str(uuid4()),
                            "declared_parts": 1,
                            "declared_items": 1,
                        },
                    )
                    assert begun.status_code == 201
                    ident = begun.json()["batch_id"]
                    item = {"content": content, "kind": "preference", "origin": "user"}
                    appended = http.put(
                        f"/api/v1/flushes/{ident}/parts/1", json={"assertions": [item]}
                    )
                    assert appended.status_code == 200
                    committed = http.post(f"/api/v1/flushes/{ident}/commit")
                    assert committed.status_code == 200
                    return committed.json()["assertion_ids"][0]

                first = save("Synthetic preference written by an older release.")
                corrected = http.post(
                    "/api/v1/corrections",
                    json={
                        "idempotency_key": str(uuid4()),
                        "correction": {
                            "content": "Synthetic preference corrected by an older release.",
                            "kind": "preference",
                            "origin": "user",
                            "supersedes_id": first,
                        },
                    },
                )
                assert corrected.status_code == 200
                second = corrected.json()["assertion_ids"][0]
                assert http.get(f"/api/v1/assertions/{second}").status_code == 200
                assert (
                    http.post("/api/v1/search", json={"query": "older release"}).status_code == 200
                )
                preview = http.post("/api/v1/forget/preview", json={"assertion_ids": [second]})
                assert preview.status_code == 200
                confirmed = http.post(
                    "/api/v1/forget/confirm",
                    json={"confirmation_token": preview.json()["confirmation_token"]},
                )
                assert confirmed.status_code == 200
                assert http.get(f"/api/v1/assertions/{second}").status_code == 404
            engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://"))
            try:

                def beat() -> bool:
                    with engine.connect() as connection:
                        return bool(
                            connection.scalar(
                                text(
                                    "SELECT count(*) FROM operational_heartbeats "
                                    "WHERE name = 'worker'"
                                )
                            )
                        )

                _until(beat, "older worker did not finish a maintenance pass")
            finally:
                engine.dispose()
    finally:
        for container in containers:
            container.remove(force=True)
        network.remove()
        client.close()
