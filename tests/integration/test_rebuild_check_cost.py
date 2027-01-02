"""The rebuild check does not read every record of a healthy vault (#236)."""

from collections.abc import Iterator
from contextlib import contextmanager
from itertools import pairwise
from typing import Any

import pytest
from sqlalchemy import event, func, select, text

from knowledge_vault.persistence.embedding_space import awaiting_rebuild
from knowledge_vault.persistence.tables import AssertionRow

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


# psycopg prepares a statement after five executions, and PostgreSQL may then switch from plans
# built for the values to one generic plan. One connection has to get past both.
EXECUTIONS = 12
ROWS_READ = """
    SELECT seq_tup_read + idx_tup_fetch FROM pg_stat_xact_user_tables
    WHERE relname = 'assertions'
"""


async def rows_read(container, statement: str, parameters: Any, plan_cache_mode: str) -> list[int]:
    """Run one check repeatedly and count the assertion rows each execution touched."""
    async with container.database.engine.connect() as connection:
        await connection.exec_driver_sql(f"SET LOCAL plan_cache_mode = {plan_cache_mode}")

        async def total() -> int:
            return int((await connection.exec_driver_sql(ROWS_READ)).scalar_one())

        # The counters may still hold what this backend read in earlier transactions.
        totals = [await total()]
        for _ in range(EXECUTIONS):
            (await connection.exec_driver_sql(statement, parameters)).all()
            totals.append(await total())
        prepared = await connection.exec_driver_sql(
            "SELECT count(*) FROM pg_prepared_statements WHERE statement LIKE '%%embedding_jobs%%'"
        )
        assert prepared.scalar_one() > 0, "the statement was never prepared"
        return [after - before for before, after in pairwise(totals)]


@pytest.mark.parametrize("plan_cache_mode", ["auto", "force_generic_plan"])
async def test_healthy_vault_checks_without_reading_every_record(healthy, plan_cache_mode) -> None:
    c = healthy
    with rebuild_checks(c) as seen:
        page = await c.search.search("pump model 42", limit=5)
        checked = await c.search.check_candidates(["Synthetic candidate about a pump."])
        statistics = await c.administration.statistics()

    assert not page.embedding_degraded
    assert not checked.embedding_degraded
    assert statistics["embeddings_awaiting_rebuild"] == 0
    assert len(seen) == 3
    read = [await rows_read(c, *check, plan_cache_mode) for check in seen]
    assert read == [[0] * EXECUTIONS] * 3


async def test_an_identity_is_quoted_when_written_into_the_statement(healthy) -> None:
    statement = (
        select(func.count())
        .select_from(AssertionRow)
        .where(awaiting_rebuild("synthetic 'quoted' 100% model\\"))
    )
    async with healthy.database.sessions() as session:
        assert await session.scalar(statement) == RECORDS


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
