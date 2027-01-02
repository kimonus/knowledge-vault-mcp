"""The rebuild check does not read every record of a healthy vault (#236)."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import event, text

pytestmark = pytest.mark.integration

RECORDS = 5_000
SEED = text("""
    INSERT INTO assertions (id, content, normalized_content, content_hash, kind, origin, status,
        confidence, topics, sensitivity, embedding_state, embedding_model, embedding,
        confirmation_count)
    SELECT gen_random_uuid(), t, lower(t), md5(t) || md5(t), 'configuration', 'user', 'current',
        1.0, ARRAY['synthetic'], 'normal', 'ready', :identity,
        (SELECT array_agg(random() - 0.5) FROM generate_series(1, 384) WHERE n = n)::vector, 1
    FROM generate_series(1, :records) AS n,
    LATERAL (SELECT 'Synthetic record ' || n || ' describes pump model ' || (n % 97) AS t) AS c
""")


@pytest.fixture
async def healthy(integration_container):
    c = integration_container
    async with c.database.engine.begin() as connection:
        await connection.execute(
            SEED, {"identity": c.settings.embedding_identity, "records": RECORDS}
        )
        await connection.execute(text("ANALYZE assertions"))
    yield c
    async with c.database.engine.begin() as connection:
        await connection.execute(text("TRUNCATE assertions CASCADE"))


@contextmanager
def rebuild_checks(container) -> Iterator[list[tuple[str, Any]]]:
    """Collect the statements that ask whether any record awaits a rebuild."""
    seen: list[tuple[str, Any]] = []
    engine = container.database.engine.sync_engine

    def record(conn, cursor, statement, parameters, context, executemany) -> None:
        if "embedding_jobs" in statement and "FROM assertions" in statement:
            seen.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from nodes(child)


async def records_examined(container, statement: str, parameters: Any) -> int:
    async with container.database.engine.connect() as connection:
        result = await connection.exec_driver_sql(
            "EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters
        )
        plan = result.scalar_one()[0]["Plan"]
    return sum(
        int(node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
        for node in nodes(plan)
        if node.get("Relation Name") == "assertions"
    )


async def test_healthy_vault_checks_without_reading_every_record(healthy) -> None:
    c = healthy
    with rebuild_checks(c) as seen:
        page = await c.search.search("pump model 42", limit=5)
        checked = await c.search.check_candidates(["Synthetic candidate about a pump."])
        statistics = await c.administration.statistics()

    assert not page.embedding_degraded
    assert not checked.embedding_degraded
    assert statistics["embeddings_awaiting_rebuild"] == 0
    assert len(seen) == 3
    for statement, parameters in seen:
        assert await records_examined(c, statement, parameters) == 0


# One identity sorts before the configured one and one after it.
@pytest.mark.parametrize("other", ["aaa-synthetic-model", "zzz-synthetic-model"])
async def test_a_record_of_another_identity_is_still_reported(healthy, other) -> None:
    c = healthy
    async with c.database.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE assertions SET embedding_model = :other "
                "WHERE id = (SELECT id FROM assertions LIMIT 1)"
            ),
            {"other": other},
        )
    page = await c.search.search("pump model 42", limit=5)
    checked = await c.search.check_candidates(["Synthetic candidate about a pump."])
    statistics = await c.administration.statistics()

    assert page.embedding_degraded
    assert checked.embedding_degraded
    assert statistics["embeddings_awaiting_rebuild"] == 1
