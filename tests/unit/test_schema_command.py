"""Start/migrate decisions and the rules every revision's compatibility floor follows (#234)."""

import json
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from knowledge_vault.schema_command import SchemaState, classify

# The revision before the first one that had to declare a floor.
FIRST_FLOOR = "0008_ingestion_identity"
IMAGES = json.loads(Path("tests/fixtures/schema_images.json").read_text())
SHIPPED = {"0001", "0002", "0003"}


@pytest.mark.parametrize(
    ("revisions", "floor", "state"),
    [
        ([], None, SchemaState.BEHIND),
        (["0003"], None, SchemaState.CURRENT),
        (["0002"], None, SchemaState.BEHIND),
        (["0004"], "0003", SchemaState.AHEAD_COMPATIBLE),
        (["0004"], "0002", SchemaState.AHEAD_COMPATIBLE),
        (["0004"], "0004", SchemaState.INCOMPATIBLE),
        (["0004"], None, SchemaState.INCOMPATIBLE),
        (["0002", "0003"], "0003", SchemaState.INCOMPATIBLE),
    ],
)
def test_classification(revisions, floor, state) -> None:
    assert classify(revisions, floor, "0003", SHIPPED) is state


def floor_problems(chain: list[str], floors: dict[str, str | None], images: set[str]) -> list[str]:
    """Return why the declared floors of the revisions after FIRST_FLOOR are unacceptable."""
    problems: list[str] = []
    previous = 0
    for index in range(chain.index(FIRST_FLOOR) + 1, len(chain)):
        revision, floor = chain[index], floors.get(chain[index])
        if floor is None:
            problems.append(f"{revision}: declares no floor")
        elif floor not in chain[: index + 1]:
            problems.append(f"{revision}: floor is not itself or an ancestor")
        else:
            position = chain.index(floor)
            if position < previous:
                problems.append(f"{revision}: floor is older than the previous one")
            previous = max(previous, position)
            # Every head from the floor up to this revision claims to run on it.
            missing = [name for name in chain[position:index] if name not in images]
            problems.extend(f"{revision}: no tested image for {name}" for name in missing)
    return problems


def test_declared_floors_of_the_shipped_revisions() -> None:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revisions = list(script.walk_revisions())[::-1]
    floors = {
        item.revision: getattr(item.module, "OLDEST_COMPATIBLE_REVISION", None)
        for item in revisions
    }
    assert floor_problems([item.revision for item in revisions], floors, set(IMAGES)) == []
    assert all(re.fullmatch(r"[a-f0-9]{40}", commit) for commit in IMAGES.values())


@pytest.mark.parametrize(
    ("floors", "problem"),
    [
        ({"0009": FIRST_FLOOR}, "0010: declares no floor"),
        ({"0009": FIRST_FLOOR, "0010": "0011"}, "0010: floor is not itself or an ancestor"),
        ({"0009": "0009", "0010": FIRST_FLOOR}, "0010: floor is older than the previous one"),
        ({"0009": FIRST_FLOOR, "0010": FIRST_FLOOR}, "0010: no tested image for 0009"),
    ],
)
def test_unacceptable_floors_are_reported(floors, problem) -> None:
    assert problem in floor_problems([FIRST_FLOOR, "0009", "0010"], floors, {FIRST_FLOOR})
