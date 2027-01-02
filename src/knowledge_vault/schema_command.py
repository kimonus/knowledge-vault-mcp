"""Start or migrate a deployment according to the database schema (ADR 0016).

`wait` runs in init containers, `migrate` in the migration Job, and `check` answers the standalone
controller without changing anything. All accept a database that is ahead of this image only when
the newer migration recorded that this image's head may run on it. The standalone schema guard and
migration command apply the same rule.
"""

import argparse
import sys
import time
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from enum import StrEnum

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.pool import NullPool

from knowledge_vault.config import Settings

WAIT_SECONDS = 2.0
# Exit status of `check` when the image would have to upgrade the database first. 2 is what
# argparse exits with, so the controller reads it as "this build has no `check`".
NEEDS_UPGRADE = 3


class SchemaState(StrEnum):
    CURRENT = "current"
    BEHIND = "behind"
    AHEAD_COMPATIBLE = "ahead_compatible"
    INCOMPATIBLE = "incompatible"


FLOOR_QUERY = (
    "SELECT oldest_compatible_revision FROM schema_compatibility WHERE revision = :revision"
)
# The application may run on the database as it is.
RUNNABLE_STATES = frozenset({SchemaState.CURRENT, SchemaState.AHEAD_COMPATIBLE})


@dataclass(frozen=True, slots=True)
class SchemaCheck:
    state: SchemaState
    database: str
    head: str

    def describe(self) -> str:
        return f"database revision {self.database}, image head {self.head}: {self.state}"


def classify(
    revisions: list[str], floor: str | None, head: str, shipped: AbstractSet[str]
) -> SchemaState:
    """Judge the database's revision rows; `floor` is what the database records for them."""
    if not revisions:
        return SchemaState.BEHIND
    if revisions == [head]:
        return SchemaState.CURRENT
    if len(revisions) != 1:
        return SchemaState.INCOMPATIBLE
    if revisions[0] in shipped:
        return SchemaState.BEHIND
    # An unknown revision is newer or foreign. Without a recorded floor it is incompatible.
    return SchemaState.AHEAD_COMPATIBLE if floor in shipped else SchemaState.INCOMPATIBLE


def check(engine: Engine, config: Config) -> SchemaCheck:
    with engine.connect() as connection:
        return check_connection(connection, config)


def check_connection(connection: Connection, config: Config) -> SchemaCheck:
    script = ScriptDirectory.from_config(config)
    head = script.get_current_head()
    if head is None:
        raise RuntimeError("the image ships no migration head")
    shipped = {item.revision for item in script.walk_revisions()}
    revisions: list[str] = []
    floor = None
    if connection.scalar(text("SELECT to_regclass('alembic_version')")) is not None:
        revisions = list(
            connection.scalars(text("SELECT version_num FROM alembic_version LIMIT 2"))
        )
    if (
        len(revisions) == 1
        and revisions[0] not in shipped
        and connection.scalar(text("SELECT to_regclass('schema_compatibility')")) is not None
    ):
        floor = connection.scalar(
            text(FLOOR_QUERY),
            {"revision": revisions[0]},
        )
    return SchemaCheck(
        classify(revisions, floor, head, shipped), ",".join(revisions) or "none", head
    )


def _engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    return create_engine(
        url, poolclass=NullPool, hide_parameters=True, connect_args={"connect_timeout": 10}
    )


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _describe_failure(error: Exception) -> str:
    """Name a failure without its message, which can quote SQL, values or credentials."""
    original = getattr(error, "orig", None)
    # P0001 is a RAISE written in one of our migrations, telling the operator what to do.
    if getattr(original, "sqlstate", None) == "P0001":
        return str(getattr(getattr(original, "diag", None), "message_primary", "P0001"))
    described = [type(error).__name__]
    if original is not None:
        sqlstate = getattr(original, "sqlstate", None)
        if sqlstate:
            described.append(f"SQLSTATE {sqlstate}")
        described.append(type(original).__name__)
    return ", ".join(described)


def refusal(result: SchemaCheck) -> str:
    return f"{result.describe()}. This image cannot run on this database."


def wait(database_url: str, config: Config) -> int:
    """Block until the application may start; fail at once when it never can."""
    try:
        engine = _engine(database_url)
    except Exception as exc:
        # A URL that cannot be parsed never will be, and its error message quotes it.
        _say(f"the database URL is unusable: {_describe_failure(exc)}")
        return 1
    reported = ""
    while True:
        try:
            result = check(engine, config)
        except Exception as exc:
            message = f"waiting for the database: {_describe_failure(exc)}"
        else:
            if result.state in RUNNABLE_STATES:
                _say(result.describe())
                return 0
            if result.state is SchemaState.INCOMPATIBLE:
                _say(refusal(result))
                return 1
            message = f"waiting for the migration: {result.describe()}"
        if message != reported:
            _say(message)
            reported = message
        time.sleep(WAIT_SECONDS)


def migrate(database_url: str, config: Config) -> int:
    """Upgrade an older database; leave a compatible newer one as it is."""
    try:
        result = check(_engine(database_url), config)
        _say(refusal(result) if result.state is SchemaState.INCOMPATIBLE else result.describe())
        if result.state is SchemaState.BEHIND:
            command.upgrade(config, "head")
    except Exception as exc:
        _say(f"migration failed: {_describe_failure(exc)}")
        return 1
    return 1 if result.state is SchemaState.INCOMPATIBLE else 0


def inspect_database(database_url: str, config: Config) -> int:
    """Say whether this image runs on the database, without waiting or changing anything."""
    try:
        result = check(_engine(database_url), config)
    except Exception as exc:
        _say(f"cannot read the database: {_describe_failure(exc)}")
        return 1
    if result.state is SchemaState.INCOMPATIBLE:
        _say(refusal(result))
        return 1
    _say(result.describe())
    return 0 if result.state in RUNNABLE_STATES else NEEDS_UPGRADE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="knowledge-vault-schema", description=__doc__)
    actions = {"wait": wait, "migrate": migrate, "check": inspect_database}
    parser.add_argument("action", choices=tuple(actions))
    run = actions[parser.parse_args(argv).action]
    return run(Settings().database_url, Config("alembic.ini"))


def run_schema_command() -> None:
    raise SystemExit(main())
