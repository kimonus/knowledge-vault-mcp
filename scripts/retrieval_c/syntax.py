"""Conservative dependency-free grammar for experimental retrieval arms."""

import re

ID = re.compile(
    r"(?<![\w./-])(?=[A-Za-z0-9._/-]*[A-Za-z])(?=[A-Za-z0-9._/-]*\d)[A-Za-z0-9]+(?:[./_-][A-Za-z0-9]+)*(?![\w/-])"
)


def identifiers(text: str) -> list[str]:
    return list(dict.fromkeys(ID.findall(text)))


# Uppercase AND is the explicit request for conjunction. Natural lowercase/mixed
# "and" alone has no unambiguous Boolean marker. OR/NOT retain case-insensitive
# routing; inside strict syntax, all three operators are normalized.
EXPLICIT_OPERATOR = re.compile(r"\b(?:AND|(?i:OR|NOT))\b")
TOKEN = re.compile(r'"[^"\n]+"|[^\s"]+')
ATOM = re.compile(r"-?[^\W_]+(?:[._/-][^\W_]+)*\Z")


def query_identifiers(query: str) -> list[str]:
    """Recognize protected IDs after a unary exclusion marker."""
    return identifiers(re.sub(r"(?<!\S)-(?=\w)", "", query))


def explicit_query(query: str) -> str | None:
    """Normalize a small lexical grammar or reject unsupported explicit syntax."""
    if (
        '"' not in query
        and not EXPLICIT_OPERATOR.search(query)
        and not re.search(r"(?<!\S)-", query)
    ):
        # Parentheses alone may be natural punctuation in the frozen PL questions.
        if any(c in query for c in "|&!"):
            raise ValueError("unsupported experimental Boolean expression")
        return None
    if query_identifiers(query):
        raise ValueError("unsupported experimental mixed identifier expression")
    if query.count('"') % 2 or any(c in query for c in "()|&!"):
        raise ValueError("unsupported experimental Boolean expression")
    matches = list(TOKEN.finditer(query))
    cursor = 0
    for i, match in enumerate(matches):
        gap = query[cursor : match.start()]
        if (gap and not gap.isspace()) or (i and not gap):
            raise ValueError("unsupported experimental Boolean expression")
        cursor = match.end()
    if not matches or query[cursor:].strip():
        raise ValueError("unsupported experimental Boolean expression")
    result = []
    expect_operand = True
    negate = False
    for match in matches:
        token = match.group()
        operator = token.upper()
        if operator in {"AND", "OR"}:
            if expect_operand or negate:
                raise ValueError("missing Boolean operand")
            if operator == "OR":
                result.append("OR")
            expect_operand = True
        elif operator == "NOT":
            if negate:
                raise ValueError("unsupported repeated negation")
            negate = True
            expect_operand = True
        else:
            quoted = token.startswith('"') and token.endswith('"')
            phrase_words = token[1:-1].split() if quoted else []
            if quoted:
                if not phrase_words or not all(
                    ATOM.fullmatch(t) and not t.startswith("-") for t in phrase_words
                ):
                    raise ValueError("unsupported quoted phrase")
            elif not ATOM.fullmatch(token):
                raise ValueError("unsupported experimental Boolean token")
            if negate and token.startswith("-"):
                raise ValueError("unsupported repeated negation")
            result.append(("-" if negate else "") + token)
            negate = False
            expect_operand = False
    if expect_operand or negate:
        raise ValueError("missing Boolean operand")
    return " ".join(result)
