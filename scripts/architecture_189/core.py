"""Scope, exact-code projection, perturbations, and ranking for the offline lab."""

import random
import re
from collections import defaultdict
from dataclasses import dataclass, replace

SEED = 189
PRIOR = 0.05
DEPTH = 50
ARMS = ("A", "B", "C", "H")
COMPOUND = re.compile(r"[^\W_]+(?:[./_-][^\W_]+)*")
ALPHANUMERIC = re.compile(r"(?=.*[A-Za-z])(?=.*[0-9])[A-Za-z0-9]+(?:[./_-][A-Za-z0-9]+)*")

Pair = tuple[int, int]
Group = tuple[int, ...]


@dataclass(frozen=True)
class Row:
    id: str
    text: str
    kind: str = "user_fact"
    status: str = "current"
    sensitivity: str = "normal"


def visible(rows: list[Row]) -> list[Row]:
    eligible = [row for row in rows if row.status == "current" and row.sensitivity == "normal"]
    if len({row.id for row in eligible}) != len(eligible):
        raise ValueError("duplicate visible row ID")
    return sorted(eligible, key=lambda row: row.id)


def identifiers(text: str) -> set[str]:
    return {token for token in COMPOUND.findall(text) if ALPHANUMERIC.fullmatch(token) is not None}


def exact_pairs(rows: list[Row]) -> tuple[list[Pair], dict[str, int]]:
    occurrences: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(rows):
        for token in identifiers(row.text):
            occurrences[token].append(index)
    candidates = {tuple(members) for members in occurrences.values() if len(members) == 2}
    collisions = {
        index for members in occurrences.values() if len(members) > 2 for index in members
    }
    degree: dict[int, int] = defaultdict(int)
    for left, right in candidates:
        degree[left] += 1
        degree[right] += 1
    pairs = sorted(
        (left, right)
        for left, right in candidates
        if degree[left] == degree[right] == 1 and not ({left, right} & collisions)
    )
    return pairs, {
        "identifiers_seen": len(occurrences),
        "identifiers_with_three_or_more_rows": sum(len(ids) > 2 for ids in occurrences.values()),
        "rows_with_multiple_candidate_partners": sum(count > 1 for count in degree.values()),
        "distinct_candidate_pairs": len(candidates),
        "exact_pairs": len(pairs),
    }


def shuffled_pairs(pairs: list[Pair]) -> list[Pair]:
    """Keep the original degree and pair count, with no surviving original pair."""
    if len(pairs) < 2:
        raise ValueError("at least two pairs are needed for a changed-partner placebo")
    right_order = list(range(len(pairs)))
    random.Random(SEED).shuffle(right_order)  # noqa: S311 - reproducible synthetic control
    shifted = right_order[1:] + right_order[:1]
    return sorted(
        tuple(sorted((pairs[i][0], pairs[j][1]))) for i, j in zip(right_order, shifted, strict=True)
    )


def competitor_pairs(size: int, pairs: list[Pair]) -> list[Pair]:
    """Keep real pairs and give every possible remaining visible row one placebo partner."""
    paired = {index for pair in pairs for index in pair}
    candidates = [i for i in range(size) if i not in paired]
    random.Random(SEED).shuffle(candidates)  # noqa: S311 - reproducible synthetic control
    added = [tuple(sorted(pair)) for pair in zip(candidates[::2], candidates[1::2], strict=False)]
    return sorted(pairs + added)


def without_kind(rows: list[Row]) -> list[Row]:
    return [replace(row, kind="") for row in rows]


def corrupt_kind(rows: list[Row]) -> tuple[list[Row], dict[str, int]]:
    decisions = [i for i, row in enumerate(rows) if row.kind == "decision"]
    others = [i for i, row in enumerate(rows) if row.kind != "decision"]
    randomizer = random.Random(SEED)  # noqa: S311 - reproducible synthetic control
    hidden = set(randomizer.sample(decisions, (35 * len(decisions) + 50) // 100))
    wrong = set(randomizer.sample(others, (15 * len(others) + 50) // 100))
    kinds = {index: "" for index in hidden} | dict.fromkeys(wrong, "decision")
    return [replace(row, kind=kinds.get(i, row.kind)) for i, row in enumerate(rows)], {
        "decisions_hidden": len(hidden),
        "nondecisions_mislabeled_as_decision": len(wrong),
    }


def groups(size: int, pairs: list[Pair]) -> list[Group]:
    used = {index for pair in pairs for index in pair}
    if len(used) != 2 * len(pairs) or any(not 0 <= i < size for i in used):
        raise ValueError("pairs must be disjoint, distinct, visible row indices")
    return [*pairs, *((i,) for i in range(size) if i not in used)]


def shared_max(scores: list[float], pairs: list[Pair]) -> list[float]:
    scores = scores.copy()
    for left, right in pairs:
        scores[left] = scores[right] = max(scores[left], scores[right])
    return scores


def shared_centroid(scores: list[float], layout: list[Group], size: int) -> list[float]:
    row_scores = [0.0] * size
    for group, score in zip(layout, scores, strict=True):
        for index in group:
            row_scores[index] = score
    return row_scores


def rank(
    rows: list[Row], scores: list[float], *, use_prior: bool, depth: int = DEPTH
) -> tuple[list[str], list[float], bool]:
    adjusted = [
        score + (PRIOR if use_prior and row.kind == "decision" else 0.0)
        for row, score in zip(rows, scores, strict=True)
    ]
    order = sorted(range(len(rows)), key=lambda index: (-adjusted[index], rows[index].id))
    boundary_tie = 0 < depth < len(order) and adjusted[order[depth - 1]] == adjusted[order[depth]]
    pool = order[:depth]
    return [rows[i].id for i in pool], [adjusted[i] for i in pool], boundary_tie
