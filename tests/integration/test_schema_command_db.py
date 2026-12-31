"""knowledge-vault-schema against a real database that is behind, current or ahead (#234)."""

import threading

import psycopg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from testcontainers.community.postgres import PostgresContainer

from conftest import POSTGRES_IMAGE
from knowledge_vault import schema_command

pytestmark = pytest.mark.integration


@pytest.fixture
def database(monkeypatch):
    with PostgresContainer(
        POSTGRES_IMAGE, username="u", password="synthetic-only", dbname="d", driver="psycopg"
    ) as postgres:
        url = postgres.get_connection_url(driver=None)
        monkeypatch.setenv("KNOWLEDGE_VAULT_DATABASE_URL", url)
        monkeypatch.setenv("KNOWLEDGE_VAULT_ENVIRONMENT", "test")
        monkeypatch.setattr(schema_command, "WAIT_SECONDS", 0.05)
        with psycopg.connect(url.replace("+psycopg", ""), autocommit=True) as connection:
            yield url, connection


def _newer(connection, floor: str | None) -> None:
    connection.execute("UPDATE alembic_version SET version_num = '9999_newer'")
    if floor is not None:
        connection.execute("INSERT INTO schema_compatibility VALUES ('9999_newer', %s)", (floor,))


def test_migrate_upgrades_and_records_the_declared_floors(database, capsys) -> None:
    url, connection = database
    config = Config("alembic.ini")
    assert schema_command.migrate(url, config) == 0
    assert schema_command.wait(url, config) == 0
    script = ScriptDirectory.from_config(config)
    declared = {
        item.revision: item.module.OLDEST_COMPATIBLE_REVISION
        for item in script.walk_revisions()
        if hasattr(item.module, "OLDEST_COMPATIBLE_REVISION")
    }
    assert dict(connection.execute("SELECT * FROM schema_compatibility").fetchall()) == declared


def test_wait_continues_until_the_migration_has_run(database) -> None:
    url, _ = database
    results: list[int] = []
    waiting = threading.Thread(
        target=lambda: results.append(schema_command.wait(url, Config("alembic.ini"))), daemon=True
    )
    waiting.start()
    waiting.join(0.5)
    assert waiting.is_alive()
    assert schema_command.migrate(url, Config("alembic.ini")) == 0
    waiting.join(30)
    assert results == [0]


def test_compatible_newer_schema_is_accepted_and_left_alone(database, capsys) -> None:
    url, connection = database
    config = Config("alembic.ini")
    assert schema_command.migrate(url, config) == 0
    head = ScriptDirectory.from_config(config).get_current_head()
    _newer(connection, head)

    assert schema_command.wait(url, config) == 0
    assert schema_command.migrate(url, config) == 0

    assert connection.execute("SELECT version_num FROM alembic_version").fetchall() == [
        ("9999_newer",)
    ]


@pytest.mark.parametrize("floor", [None, "9999_newer"])
def test_incompatible_newer_schema_fails_at_once(database, capsys, floor) -> None:
    url, connection = database
    config = Config("alembic.ini")
    assert schema_command.migrate(url, config) == 0
    _newer(connection, floor)
    capsys.readouterr()

    for run in (schema_command.wait, schema_command.migrate):
        assert run(url, config) == 1
        message = capsys.readouterr().err
        assert "database revision 9999_newer" in message
        assert "This image cannot run on this database." in message


def test_migration_guard_message_is_shown_without_sql(database, capsys) -> None:
    url, connection = database
    config = Config("alembic.ini")
    from alembic import command

    command.upgrade(config, "0007_usage_analytics")
    connection.execute(
        "INSERT INTO flush_batches (id, principal_id, idempotency_hash, state, declared_parts,"
        " declared_items, expires_at) VALUES (gen_random_uuid(), 'synthetic', repeat('a', 64),"
        " 'open', 1, 1, now() + interval '1 hour')"
    )
    connection.execute(
        "INSERT INTO flush_parts (id, batch_id, part_number, payload_hash, item_count,"
        " payload) SELECT gen_random_uuid(), id, 1, repeat('b', 64), 1, '[]' FROM flush_batches"
    )
    capsys.readouterr()

    assert schema_command.migrate(url, config) == 1

    message = capsys.readouterr().err
    assert "drain or abort open staged batches before upgrading" in message
    assert "DO $$" not in message
