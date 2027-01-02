"""Every database state the standalone guard, migration and `check` must judge (#241)."""

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg import Connection
from testcontainers.community.postgres import PostgresContainer

from conftest import POSTGRES_IMAGE
from knowledge_vault import migration, schema_command
from knowledge_vault.persistence.database import Database
from knowledge_vault.persistence.schema_guard import SchemaGuard

pytestmark = pytest.mark.integration

NEWER = "9999_newer"
HEAD = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()

AT_NEWER = ("UPDATE alembic_version SET version_num = %s", (NEWER,))


def record(floor: str) -> tuple[str, tuple]:
    return ("INSERT INTO schema_compatibility VALUES (%s, %s)", (NEWER, floor))


# Statements, with their parameters, that put a freshly migrated database into each state.
RUNNABLE = {
    "own head": [],
    "newer, floor is the head": [AT_NEWER, record(HEAD)],
    "newer, floor is an older shipped revision": [AT_NEWER, record("0009_schema_compatibility")],
}
REFUSED = {
    "unknown revision without a row": [AT_NEWER],
    "floor the image does not ship": [AT_NEWER, record(NEWER)],
    "unknown revision without the record table": [
        AT_NEWER,
        ("DROP TABLE schema_compatibility", ()),
    ],
    "several revision rows": [("INSERT INTO alembic_version VALUES (%s)", (NEWER,))],
}
UNVERSIONED = {
    "empty revision table": [("DELETE FROM alembic_version", ())],
    "no revision table": [("DROP TABLE alembic_version", ())],
}


@pytest.fixture(scope="module")
def server():
    with PostgresContainer(
        POSTGRES_IMAGE, username="u", password="synthetic-only", dbname="d", driver="psycopg"
    ) as postgres:
        yield postgres.get_connection_url(driver=None).replace("+psycopg", "")


@pytest.fixture
def database(server, monkeypatch):
    """A freshly migrated database; returns its URL and a connection to damage it with."""
    with Connection.connect(server, autocommit=True) as connection:
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")
        monkeypatch.setenv("KNOWLEDGE_VAULT_DATABASE_URL", server)
        monkeypatch.setenv("KNOWLEDGE_VAULT_ENVIRONMENT", "test")
        migration.migrate(server)
        yield server, connection


def _apply(connection, statements: list[tuple[str, tuple]]) -> list[tuple]:
    for statement, parameters in statements:
        connection.execute(statement, parameters or None)
    exists = connection.execute("SELECT to_regclass('alembic_version')").fetchone()[0]
    return connection.execute("SELECT * FROM alembic_version").fetchall() if exists else []


async def _ready(url: str, **options) -> bool:
    database = Database(url.replace("postgresql://", "postgresql+psycopg://", 1))
    try:
        return await SchemaGuard(database.sessions, **options).ready()
    finally:
        await database.close()


@pytest.mark.parametrize("state", RUNNABLE)
async def test_runnable_states(database, state) -> None:
    url, connection = database
    revisions = _apply(connection, RUNNABLE[state])

    assert await _ready(url)
    assert schema_command.inspect_database(url, Config("alembic.ini")) == 0
    migration.migrate(url)

    assert connection.execute("SELECT * FROM alembic_version").fetchall() == revisions


@pytest.mark.parametrize("state", REFUSED)
async def test_refused_states(database, state, capsys) -> None:
    url, connection = database
    revisions = _apply(connection, REFUSED[state])

    assert not await _ready(url)
    assert schema_command.inspect_database(url, Config("alembic.ini")) == 1
    capsys.readouterr()
    with pytest.raises(migration.SchemaRefused) as refused:
        migration.migrate(url)

    assert NEWER in str(refused.value)
    assert HEAD in str(refused.value)
    assert connection.execute("SELECT * FROM alembic_version").fetchall() == revisions


@pytest.mark.parametrize("state", UNVERSIONED)
async def test_unversioned_states_are_not_ready(database, state) -> None:
    url, connection = database
    _apply(connection, UNVERSIONED[state])

    assert not await _ready(url)
    assert schema_command.inspect_database(url, Config("alembic.ini")) == 3


def test_an_older_database_needs_an_upgrade_and_gets_it(database) -> None:
    url, connection = database
    from alembic import command

    command.downgrade(Config("alembic.ini"), "0009_schema_compatibility")

    assert schema_command.inspect_database(url, Config("alembic.ini")) == 3
    migration.migrate(url)

    assert connection.execute("SELECT * FROM alembic_version").fetchall() == [(HEAD,)]


async def test_a_blocked_query_is_not_ready(database) -> None:
    url, _ = database
    with Connection.connect(url) as holder:
        holder.execute("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE")

        assert not await _ready(url, timeout_seconds=0.5)


async def test_an_unreadable_record_is_not_ready(database, capsys) -> None:
    url, connection = database
    _apply(connection, RUNNABLE["newer, floor is the head"])
    connection.execute("DROP ROLE IF EXISTS reader")
    connection.execute("CREATE ROLE reader LOGIN PASSWORD 'synthetic-only'")
    connection.execute("GRANT USAGE ON SCHEMA public TO reader")
    connection.execute("GRANT SELECT ON alembic_version TO reader")
    limited = url.replace("u:synthetic-only@", "reader:synthetic-only@")

    try:
        assert not await _ready(limited)
        assert schema_command.inspect_database(limited, Config("alembic.ini")) == 1
        message = capsys.readouterr().err
        assert "InsufficientPrivilege" in message
        assert "synthetic-only" not in message
        with pytest.raises(Exception, match="permission denied"):
            migration.migrate(limited)
    finally:
        connection.execute("DROP OWNED BY reader")
        connection.execute("DROP ROLE reader")
