"""Case-sensitive technical identifiers in a search query.

Full-text search folds case and embeddings do not reliably separate `Valve-X3` from `valve-x3`.
A query token is protected when the caller put it in backticks, or when it has the shape of an
identifier: a letter first and then a digit or an underscore somewhere. Ordinary words are not.
"""

import re

# Bounds the work one query can ask for.
MAX_IDENTIFIERS = 5
# Words joined by the separators identifiers use; a trailing full stop or colon is punctuation.
_TOKEN = re.compile(r"\w+(?:(?:[-./]|::?)\w+)*")
_BACKTICKED = re.compile(r"`([^`\s]+)`")


def _shaped(token: str) -> bool:
    return token[0].isalpha() or token[0] == "_"


def protected_identifiers(query: str) -> list[str]:
    """The exact spellings the query asks about, in order of appearance."""
    explicit = [
        found
        for quoted in _BACKTICKED.findall(query)
        if len(found := quoted.strip(".,;:!?\"'").removesuffix("()")) >= 2
        and re.search(r"\w", found)
    ]
    implicit = [
        token
        for token in _TOKEN.findall(_BACKTICKED.sub(" ", query))
        if len(token) >= 2 and _shaped(token) and any(c.isdigit() or c == "_" for c in token)
    ]
    return list(dict.fromkeys([*explicit, *implicit]))[:MAX_IDENTIFIERS]


def whole_token_pattern(identifier: str) -> str:
    """A regular expression for the identifier alone, valid in Python and in PostgreSQL.

    `valve-x3` is not found inside `valve-x30`, `myvalve-x3`, `valve-x3-old` or `pre.valve-x3`.
    """
    return rf"(?<!\w)(?<!\w[-./:]){re.escape(identifier)}(?!\w)(?![-./:]\w)"


def exact_case_tier(content: str, identifiers: list[str]) -> tuple[int, int]:
    """How well a record's spelling matches: (tier, exact identifiers found).

    Tier 0 has none of the spellings asked for. Otherwise a record that also carries a
    differently-cased variant (tier 1) ranks after one that does not (tier 2): it may be the
    relationship between the two, but it is not unambiguous evidence about one.
    """
    exact = 0
    other_case = False
    for identifier in identifiers:
        pattern = whole_token_pattern(identifier)
        exact += re.search(pattern, content) is not None
        other_case = other_case or any(
            found not in identifiers for found in re.findall(pattern, content, re.IGNORECASE)
        )
    if not exact:
        return 0, 0
    return (1 if other_case else 2), exact


def only_other_case(content: str, identifiers: list[str]) -> bool:
    """The record names a requested identifier only in a different case."""
    return exact_case_tier(content, identifiers)[1] == 0 and any(
        re.search(whole_token_pattern(identifier), content, re.IGNORECASE)
        for identifier in identifiers
    )
