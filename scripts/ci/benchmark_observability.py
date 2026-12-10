"""Synthetic local measurement of the MCP accounting hook, not full request latency."""

import asyncio
import json
import os
import secrets
from time import perf_counter

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from testcontainers.community.postgres import PostgresContainer

from knowledge_vault.config import Settings
from knowledge_vault.container import build_container

IMAGE = (
    "pgvector/pgvector:0.8.1-pg17-trixie@"
    "sha256:137f044b0efe3d57f39b972b9b53641b1f2045b99d879e298bbf514a25787dcf"
)


async def measure(url: str) -> None:
    settings = Settings(
        environment="test", database_url=url, embeddings_enabled=False, _env_file=None
    )
    container = build_container(settings)
    try:
        samples: dict[str, dict[str, float]] = {}
        for enabled in (False, True):
            elapsed = []
            for _ in range(50):
                started = perf_counter()
                if enabled:
                    await container.analytics.record("search_knowledge", "synthetic", "ok")
                else:
                    await asyncio.sleep(0)
                elapsed.append((perf_counter() - started) * 1000)
            elapsed.sort()
            samples["enabled" if enabled else "disabled"] = {
                "p50_ms": round(elapsed[24], 3),
                "p95_ms": round(elapsed[47], 3),
            }
        async with container.database.sessions() as session:
            recorded = await session.scalar(text("SELECT sum(count) FROM usage_hourly"))
        recorded_count = int(recorded or 0)
        if recorded_count != 50:
            raise RuntimeError("benchmark accounting was incomplete")
        print(
            json.dumps(
                {"samples_per_mode": 50, "concurrency": 1, "recorded": recorded_count, **samples}
            )
        )
    finally:
        await container.database.close()


if __name__ == "__main__":
    os.environ["TESTCONTAINERS_RYUK_DISABLED"] = "true"
    Settings.model_config["env_file"] = None
    with PostgresContainer(
        IMAGE, username="test", password=secrets.token_hex(16), dbname="test"
    ) as postgres:
        url = postgres.get_connection_url(driver=None)
        os.environ["KNOWLEDGE_VAULT_ENVIRONMENT"] = "test"
        os.environ["KNOWLEDGE_VAULT_DATABASE_URL"] = url
        command.upgrade(Config("alembic.ini"), "head")
        asyncio.run(measure(url))
