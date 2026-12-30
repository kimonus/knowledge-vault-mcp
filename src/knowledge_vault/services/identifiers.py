"""Case-sensitive technical identifiers in a search query.

Full-text search folds case and embeddings do not reliably separate `Valve-X3` from `valve-x3`.
The correction is deliberately narrow: a record that spells an identifier as asked must not rank
below a record that only conflicts with that spelling. Records that do not mention it at all keep
their places.

Supported syntax:

- In backticks: any text without white space, taken literally, at least two characters with a
  letter, digit or underscore among them.
- Without backticks: a compound identifier that starts with a letter or `_` and either contains
  `_`, or has a `-`, `.`, `/` or `:` joiner and a digit (`Valve-X3`, `MAX_RETRIES`, `node.v2`).
  Single words such as `A5`, `x86` or `sha256` need backticks.
"""

import re
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass

# Bounds the work one query can ask for.
MAX_IDENTIFIERS = 5
# Words joined by the separators identifiers use; a trailing full stop or colon is punctuation.
_TOKEN = re.compile(r"\w+(?:(?:[-./]|::?)\w+)*")
_BACKTICKED = re.compile(r"`([^`\s]+)`")


def _compound(token: str) -> bool:
    if len(token) < 2 or not (token[0].isalpha() or token[0] == "_"):
        return False
    return "_" in token or (any(c in "-./:" for c in token) and any(c.isdigit() for c in token))


def protected_identifiers(query: str) -> list[str]:
    """The exact spellings the query asks about, explicit ones first."""
    explicit = [
        quoted
        for quoted in _BACKTICKED.findall(query)
        if len(quoted) >= 2 and re.search(r"\w", quoted)
    ]
    implicit = [token for token in _TOKEN.findall(_BACKTICKED.sub(" ", query)) if _compound(token)]
    return list(dict.fromkeys([*explicit, *implicit]))[:MAX_IDENTIFIERS]


def distinctive_identifiers(query: str, identifiers: Sequence[str]) -> list[str]:
    """Those specific enough to select records by, when the query's other words match nothing.

    Ordinary words such as `UTF-8` or `COVID-19` have the shape of a compound identifier, so
    one counts only in backticks, with `_`, or with a part that mixes letters and digits
    (`Pump-B7`, `node.v2`).
    """
    quoted = set(_BACKTICKED.findall(query))
    return [
        identifier
        for identifier in identifiers
        if identifier in quoted
        or "_" in identifier
        or any(
            re.search(r"[^\W\d_]", part) and re.search(r"\d", part)
            for part in re.split(r"[-./:]+", identifier)
        )
    ]


def whole_token_pattern(identifier: str) -> str:
    """A regular expression for the identifier alone, valid in Python and in PostgreSQL.

    `valve-x3` is not found inside `valve-x30`, `myvalve-x3`, `valve-x3-old` or `pre.valve-x3`.
    """
    return rf"(?<!\w)(?<!\w[-./:]){re.escape(identifier)}(?!\w)(?![-./:]\w)"


@dataclass(frozen=True, slots=True)
class Spelling:
    """How one record spells the identifiers a query asked about."""

    exact: bool
    # Some occurrence is cased differently from every requested spelling.
    other_case: bool
    # A requested identifier appears, but only in another casing: not exact evidence for it.
    wrong_only: bool
    # The characters appear in some casing, possibly inside a longer token.
    mentioned: bool

    @property
    def level(self) -> int | None:
        """Precedence between records; None for a record that has nothing to do with it.

        2: only requested spellings. 1: a requested spelling beside another casing, which is
        relationship evidence at best. 0: the characters, but no requested spelling. How many
        identifiers a record has says nothing about case, so it is not part of the precedence.
        """
        if self.exact:
            return 1 if self.other_case else 2
        return 0 if self.mentioned else None


def spelling(content: str, identifiers: Sequence[str]) -> Spelling:
    exact = other_case = wrong_only = False
    folded = content.casefold()
    for identifier in identifiers:
        pattern = whole_token_pattern(identifier)
        found = re.search(pattern, content) is not None
        others = any(
            match not in identifiers for match in re.findall(pattern, content, re.IGNORECASE)
        )
        exact = exact or found
        other_case = other_case or others
        wrong_only = wrong_only or (others and not found)
    mentioned = any(identifier.casefold() in folded for identifier in identifiers)
    return Spelling(exact, other_case, wrong_only, mentioned)


def replace_with_exact[T: Hashable](
    ranked: Sequence[T], incoming: Sequence[T], spellings: Mapping[T, Spelling]
) -> tuple[list[T], list[T]]:
    """Give recovered exact records the places of the lowest-ranked weaker ones.

    `incoming` comes strongest precedence first. Each one takes the place of a retained record
    of strictly lower precedence, so a record with only the asked spelling can replace a mixed
    one, and a mixed one can never replace it. The number of records does not change.
    Returns the new ranking and the records that entered it.
    """

    def strength(item: T) -> int:
        level = spellings[item].level
        return -1 if level is None else level

    kept = list(ranked)
    added: list[T] = []
    for item in incoming:
        victim = next(
            (
                i
                for i in range(len(kept) - 1, -1, -1)
                if kept[i] not in added and strength(kept[i]) < strength(item)
            ),
            None,
        )
        if victim is None:
            continue
        del kept[victim]
        kept.append(item)
        added.append(item)
    return kept, added


def exact_before_conflicting[T: Hashable](
    ranked: Sequence[T], spellings: Mapping[T, Spelling]
) -> list[T]:
    """Lift each record just far enough that nothing of lower precedence is above it.

    Highest precedence first. Records without a level never move relative to one another, and
    nothing moves when the ranking already respects the spelling.
    """
    order = list(ranked)
    levels = {item: spellings[item].level for item in order}
    for level in (2, 1):
        anchor = next(
            (i for i, item in enumerate(order) if (v := levels[item]) is not None and v < level),
            None,
        )
        if anchor is None:
            continue
        rising = [item for item in order[anchor:] if levels[item] == level]
        order = [
            *order[:anchor],
            *rising,
            *(item for item in order[anchor:] if levels[item] != level),
        ]
    return order
