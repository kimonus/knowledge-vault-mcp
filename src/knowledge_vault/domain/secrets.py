import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SecretPattern:
    label: str
    expression: re.Pattern[str]


_VALUE_CHARS = r"[A-Za-z0-9._~+/=-]"
# Like \b, but "_" does not continue the word, so DB_PASSWORD and MY_API_KEY count.
_NAME_START = r"(?<![^\W_])"
_NAMES = r"(?:password|passwd|pwd|pgpassword|hasło|haslo|пароль)"
# A value that only names where the real one comes from, or a setting's on/off word.
_PLACEHOLDER = (
    r"(?:\$\{[A-Za-z_][A-Za-z0-9_]*\}|(?-i:\$[A-Z_][A-Z0-9_]*)|<[^<>\r\n]{1,60}>|"
    r"(?i:disabled|enabled|required|optional))"
)
# Refuses to start a value that is nothing but a placeholder.
_NOT_PLACEHOLDER = rf"(?![\"'`]?{_PLACEHOLDER}[\"'`]?(?:[\s,;)\]}}]|\.(?:\s|$)|$))"
# Pagination cursors are named like credentials but are not.
_NOT_CURSOR = r"(?<!page[_-])(?<!continuation[_-])"
# "пароль от базы: ..." and the like: the noun, a preposition and a short object before the value.
_PREPOSITIONS = r"(?:от|для|к|на|в|do|dla|od|na|w|for|to|of)"
_PHRASE_NOUNS = r"(?:password|hasło|haslo|пароль)"

_PATTERNS = (
    SecretPattern(
        "private key",
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"),
    ),
    SecretPattern("OpenAI API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    SecretPattern("Stripe API key", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    SecretPattern("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    SecretPattern("GitHub token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    SecretPattern("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    SecretPattern("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    SecretPattern("Slack token", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}\b")),
    SecretPattern("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    SecretPattern("Knowledge Vault device token", re.compile(r"\bkv_[A-Za-z0-9_-]{32,}\b")),
    SecretPattern(
        "bearer token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b", re.IGNORECASE)
    ),
    SecretPattern(
        "password assignment",
        re.compile(
            rf"{_NAME_START}{_NAMES}\s*[:=]\s*{_NOT_PLACEHOLDER}[^\s,;]{{8,}}", re.IGNORECASE
        ),
    ),
    SecretPattern(
        "password phrase",
        # Prose follows a colon too, so the value must carry a digit or an unusual symbol.
        re.compile(
            rf"\b{_PHRASE_NOUNS}\s+{_PREPOSITIONS}\s+(?:[^\s:=,;.!?]+\s+){{0,2}}"
            r"[^\s:=,;.!?]+\s*[:=]\s*"
            + _NOT_PLACEHOLDER
            + r"(?=[^\s,;]*[0-9!@#$%^&*+=~|])[^\s,;]{8,}",
            re.IGNORECASE,
        ),
    ),
    SecretPattern(
        "credential assignment",
        re.compile(
            rf"{_NAME_START}(?:api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
            r"client[_-]?secret|secret[_-]?(?:access[_-]?)?key|aws_secret_access_key|"
            rf"private[_-]?key|{_NOT_CURSOR}token|secret|passphrase)\s*[:=]\s*[\"']?"
            rf"(?={_VALUE_CHARS}*\d){_VALUE_CHARS}{{16,}}",
            re.IGNORECASE,
        ),
    ),
    SecretPattern(
        "JWT",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    # Base64 of a JSON object beginning {"a":" — the shape of a Cloudflare tunnel token.
    SecretPattern("tunnel token", re.compile(r"\beyJhIjoi[A-Za-z0-9+/_-]{40,}")),
    SecretPattern(
        "connection string or URL credentials",
        re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s/:@]+:[^\s/@]+@", re.IGNORECASE),
    ),
    SecretPattern(
        "URL query credential",
        re.compile(
            r"[?&](?:access_token|id_token|refresh_token|token|api_?key|key|secret|"
            r"client_secret|signature|sig|password|passwd)=[^&\s#]{8,}",
            re.IGNORECASE,
        ),
    ),
    SecretPattern(
        "cookie", re.compile(r"\b(?:set-)?cookie\s*:\s*[^\s=;]+=[^\s;]{8,}", re.IGNORECASE)
    ),
)


def _prepare(value: str) -> str:
    """Fold compatibility forms and drop invisible format characters before matching."""
    folded = unicodedata.normalize("NFKC", value)
    return "".join(character for character in folded if unicodedata.category(character) != "Cf")


def detect_secret(value: str) -> str | None:
    prepared = _prepare(value)
    for pattern in _PATTERNS:
        if pattern.expression.search(prepared):
            return pattern.label
    return None
