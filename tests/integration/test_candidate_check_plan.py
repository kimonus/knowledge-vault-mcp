"""The word pass of the candidate check is planned for the candidate it is given."""

from contextlib import contextmanager

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from knowledge_vault.embeddings.providers import DeterministicFakeProvider
from knowledge_vault.services.search import SearchService

pytestmark = pytest.mark.integration

SEED = text("""
    INSERT INTO assertions (id, content, normalized_content, content_hash, kind, origin, status,
        confidence, topics, sensitivity, embedding_state, embedding_model, embedding,
        confirmation_count)
    SELECT gen_random_uuid(), t, lower(t), md5(t) || md5(t), 'configuration', 'user', 'current',
        1.0, ARRAY['synthetic'], 'normal', 'ready', 'synthetic previous model',
        array_fill(0.1, ARRAY[384])::vector, 1
    FROM generate_series(1, 5000) AS n,
    LATERAL (SELECT 'Synthetic record ' || n || ' describes pump model ' || (n % 97) AS t) AS c
""")

# psycopg prepares a statement after five executions in a transaction, and PostgreSQL needs five
# more before it may switch to one generic plan. Every call is one transaction.
CANDIDATES = [f"Synthetic record {n} describes a pump." for n in range(15)]

# The concatenation keeps this query from matching itself.
PLANS = """
    SELECT coalesce(sum(generic_plans), 0), coalesce(sum(custom_plans), 0),
        current_setting('plan_cache_mode'), current_setting('jit')
    FROM pg_prepared_statements WHERE statement LIKE '%%unn' || 'est%%'
"""


@pytest.fixture
async def vault(integration_container):
    c = integration_container
    async with c.database.engine.begin() as connection:
        await connection.execute(SEED)
        await connection.execute(text("ANALYZE assertions"))
    yield c
    async with c.database.engine.begin() as connection:
        await connection.execute(text("TRUNCATE assertions CASCADE"))


@contextmanager
def word_passes(container):
    """After each word pass: generic and custom plans so far, and the settings in force."""
    seen: list[tuple[int, int, str, str]] = []
    engine = container.database.engine.sync_engine

    def record(conn, cursor, statement, parameters, context, executemany) -> None:
        if "unnest" in statement:
            row = conn.exec_driver_sql(PLANS).one()
            seen.append((int(row[0]), int(row[1]), row[2], row[3]))

    event.listen(engine, "after_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "after_cursor_execute", record)


@pytest.mark.parametrize("embeddings_enabled", [False, True], ids=["embeddings-off", "rebuild"])
async def test_candidate_words_never_get_a_generic_plan(vault, embeddings_enabled) -> None:
    async with vault.database.engine.connect() as connection:
        search = SearchService(
            async_sessionmaker(connection, expire_on_commit=False),
            vault.settings.model_copy(update={"embeddings_enabled": embeddings_enabled}),
            DeterministicFakeProvider(dimensions=384) if embeddings_enabled else None,
        )
        with word_passes(vault) as seen:
            page = await search.check_candidates(CANDIDATES)
        left = await connection.exec_driver_sql(
            "SELECT current_setting('plan_cache_mode'), current_setting('jit')"
        )

        assert all(result.matches for result in page.results)
        assert len(seen) == len(CANDIDATES)
        generic, custom, _, _ = seen[-1]
        assert generic == 0
        assert custom > 5, "the statement was never prepared long enough to switch"
        assert {(mode, jit) for _, _, mode, jit in seen} == {("force_custom_plan", "off")}
        # The settings end with the transaction and do not follow the connection back to the pool.
        assert left.one() == ("auto", "on")
