from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from knowledge_vault.domain.models import AssertionInput
from knowledge_vault.domain.normalization import content_hash, normalize_content, normalize_topic
from knowledge_vault.domain.secrets import detect_secret


def assertion(**overrides: object) -> AssertionInput:
    data: dict[str, object] = {
        "content": "The user prefers dark mode.",
        "kind": "preference",
        "origin": "user",
        "topics": [" UI ", "ui", "Personalization"],
    }
    data.update(overrides)
    return AssertionInput.model_validate(data)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Café\u00a0NOIR  ", "café noir"),
        ("Zażółć   GĘŚLĄ", "zażółć gęślą"),
        ("ПРИВЕТ\nмир", "привет мир"),
        ("ＡＢＣ", "abc"),
    ],
)
def test_normalize_content_multilingual(raw: str, expected: str) -> None:
    assert normalize_content(raw) == expected
    assert len(content_hash(expected)) == 64


@pytest.mark.parametrize(
    ("raw", "normalized", "digest"),
    [
        ("\u1e96", "h\u0331", "dfb14f4b37f4b5b677523ff90f819c14ccbe8bffd7744781d5175af3b70d152f"),
        ("\u01f0", "j\u030c", "3651063ff416cf3bab997a840eabbb626ca7ed54de39dd3f7cd5bacdf74ad52c"),
        (
            "\u0390",
            "\u03b9\u0308\u0301",
            "0c31b0883f24b968306078773f91961415bb7636a9e7f8c14e186397449c523c",
        ),
    ],
)
def test_casefold_decomposition_preserves_persisted_hash(raw, normalized, digest):
    assert normalize_content(raw) == normalized
    assert normalize_content(normalized) == normalized
    assert content_hash(normalize_content(raw)) == digest


def test_topics_are_normalized_and_deduplicated() -> None:
    item = assertion()
    assert item.topics == ["ui", "personalization"]
    assert normalize_topic("  Project / Alpha ") == "project-alpha"


def test_stable_hash_ignores_spacing_and_case() -> None:
    assert (
        assertion(content="HELLO   World").stable_hash
        == assertion(content="hello world").stable_hash
    )


def test_invalid_time_range_is_rejected() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValidationError, match="valid_to"):
        assertion(valid_from=now, valid_to=now - timedelta(seconds=1))


@pytest.mark.parametrize(
    ("value", "label"),
    [
        ("-----BEGIN PRIVATE KEY-----", "private key"),
        ("sk-abcdefghijklmnopqrstuvwxyz123456", "OpenAI API key"),
        ("password=correct-horse-battery-staple", "password assignment"),
        ("Bearer abcdefghijklmnopqrstuvwxyz1234", "bearer token"),
    ],
)
def test_secret_detection_and_rejection(value: str, label: str) -> None:
    assert detect_secret(value) == label
    with pytest.raises(ValidationError, match="suspected"):
        assertion(content=value)


def test_secret_reference_is_allowed() -> None:
    assert assertion(content="The credential is stored in Kubernetes Secret vault-auth").content


def test_confidence_and_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        assertion(confidence=1.01)
    with pytest.raises(ValidationError):
        assertion(unexpected="value")


F = "FAKE"


@pytest.mark.parametrize(
    "value",
    [
        f"DB is postgresql://app:{F}Passw0rd9x@db.internal:5432/app",
        f"mongodb+srv://svc:{F}hunter2hunter2@cluster0.example.net/db",
        f"clone https://deploy:{F}tok3nvalue99@git.example.org/repo.git",
        f"api_key={F}0123456789abcdef0123456789abcdef",
        f"token: {F}0123456789abcdef0123456789abcdef",
        f"client_secret={F}0123456789abcdef0123456789abcdef",
        f"aws_secret_access_key = {F}0123456789abcdefghijklmnopqrstuvwxyz",
        f"hasło: {F}-Correct-Horse-9",
        f"пароль: {F}-Correct-Horse-9",
        "xox" + "b-1234567890-1234567890123-" + F + "abcdefghijklmnopqrst",
        "AIza" + F + "0123456789abcdefghijklmnopqrstu",
        "sk_live_" + F + "0123456789abcdefghijklmn",
        "github_pat_" + F + "0123456789abcdefghijklmnopqrstuvwxyz0123456789",
        "glpat-" + F + "0123456789abcdefghij",
        "Cookie: session=" + F + "0123456789abcdef0123456789abcdef; Path=/",
        "tunnel eyJhIjoi" + F + "MTIzNDU2Nzg5MGFiY2RlZiIsInQiOiJhYmNkZWYiLCJzIjoiYWJjZGVmIn0=",
        "-----BEGIN PGP PRIVATE KEY BLOCK-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "kv_" + F + "0123456789abcdefghijklmnopqrstuvwxyzABCDE",
        "see https://example.org/doc?access_token=" + F + "0123456789abcdef",
        # Compatibility and invisible characters must not hide an otherwise detected value.
        "ｐａｓｓｗｏｒｄ＝" + F + "CorrectHorse9",
        "pass​word=" + F + "CorrectHorse9",
        "sk-​" + F + "abcdefghijklmnopqrstuvwxyz123456",
    ],
)
def test_common_secret_shapes_are_rejected(value: str) -> None:
    assert detect_secret(value) is not None
    with pytest.raises(ValidationError, match="suspected"):
        assertion(content=value)


@pytest.mark.parametrize(
    "value",
    [
        "The credential is stored in Kubernetes Secret vault-auth",
        "The API token lives in the password manager entry named homelab",
        "Rotate the tunnel token every quarter",
        "Docs are at https://example.org:8443/guide?page=2",
        "The secret to good bread is time",
    ],
)
def test_references_to_secrets_are_not_secrets(value: str) -> None:
    assert detect_secret(value) is None
    assert assertion(content=value).content == value


@pytest.mark.parametrize(
    "overrides",
    [
        {"sources": [{"url": f"https://user:{F}Passw0rd9x@example.org/doc"}]},
        {"sources": [{"url": f"https://example.org/doc?access_token={F}0123456789abcdef"}]},
        {
            "sources": [
                {"url": "https://example.org/", "title": "sk-" + F + "abcdefghijklmnopqrstuvwxyz1"}
            ]
        },
        {"sources": [{"url": "https://example.org/", "publisher": f"password={F}CorrectHorse9"}]},
        {"topics": ["sk-" + F + "abcdefghijklmnopqrstuvwxyz123456"]},
        {"sources": [{"url": "file:///etc/passwd"}]},
        {"sources": [{"url": "https://example.org/", "title": "nul\x00byte"}]},
        {"content": "nul\x00byte"},
    ],
)
def test_secret_shapes_and_nul_are_rejected_in_every_text_field(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        assertion(**overrides)


def test_timestamps_without_an_offset_are_treated_as_utc() -> None:
    parsed = assertion(valid_from="2026-01-01T00:00:00", valid_to="2026-06-01T00:00:00+02:00")
    assert parsed.valid_from == datetime(2026, 1, 1, tzinfo=UTC)
    assert parsed.valid_to is not None and parsed.valid_to.utcoffset() == timedelta(hours=2)
    with pytest.raises(ValidationError, match="valid_to"):
        assertion(valid_from="2026-06-01T00:00:00Z", valid_to="2026-01-01T00:00:00")


def test_repeated_source_urls_merge_compatible_metadata() -> None:
    parsed = assertion(
        sources=[
            {"url": "https://example.org/a", "title": "first"},
            {"url": "https://example.org/b"},
            {"url": "https://example.org/a", "publisher": "fixture publisher"},
        ]
    )
    assert [(str(source.url), source.title) for source in parsed.sources] == [
        ("https://example.org/a", "first"),
        ("https://example.org/b", None),
    ]

    assert parsed.sources[0].publisher == "fixture publisher"


def test_repeated_source_urls_reject_conflicting_metadata() -> None:
    with pytest.raises(ValidationError, match="conflicting metadata for the same source URL"):
        assertion(
            sources=[
                {"url": "https://example.org/a", "title": "first"},
                {"url": "https://example.org/a", "title": "second"},
            ]
        )


@pytest.mark.parametrize(
    ("value", "label"),
    [
        ("DB_PASSWORD=" + F + "synthetic-value-1", "password assignment"),
        ("POSTGRES_PASSWORD: " + F + "synthetic-value-1", "password assignment"),
        ("export PGPASSWORD=" + F + "synthetic-value-1", "password assignment"),
        ("app-password=" + F + "synthetic-value-1", "password assignment"),
        ("APP_TOKEN=" + F + "synthetic0000000000value", "credential assignment"),
        ("MY_API_KEY=" + F + "synthetic0000000000value", "credential assignment"),
        ("SERVICE_CLIENT_SECRET: " + F + "synthetic0000000000value", "credential assignment"),
        ("пароль от базы: " + F + "synthetic-value-1", "password phrase"),
        ("Пароль для входа в панель: " + F + "Synthetic!value", "password phrase"),
        ("hasło do bazy: " + F + "synthetic-value-1", "password phrase"),
        ("haslo do bazy danych = " + F + "synthetic-value-1", "password phrase"),
        ("the password for the database: " + F + "synthetic-value-1", "password phrase"),
    ],
)
def test_prefixed_names_and_password_phrases_are_rejected(value: str, label: str) -> None:
    assert detect_secret(value) == label


@pytest.mark.parametrize(
    "value",
    [
        "Set DB_PASSWORD in the Kubernetes Secret before upgrading",
        "DB_PASSWORD is read from the file named by DB_PASSWORD_FILE",
        "APP_TOKEN: stored in the password manager",
        "MAX_TOKEN=4096",
        "The POSTGRES_PASSWORD variable must be rotated every quarter",
        "Пароль от базы: хранится в менеджере паролей",
        "Пароль для входа: не менее двенадцати символов.",
        "hasło do bazy: przechowywane w menedżerze.",
        "The password for the database: rotated quarterly.",
        "Password policy for administrators: minimum twelve characters",
        "Токен от бота лежит в менеджере паролей",
    ],
)
def test_ordinary_text_about_credentials_is_allowed(value: str) -> None:
    assert detect_secret(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}",
        'DB_PASSWORD="${DB_PASSWORD}"',
        "DB_PASSWORD=$DB_PASSWORD",
        "password: <your-password>",
        "password: <your password here>",
        "password for the database: ${DB_PASSWORD_1}",
        "require_password: disabled",
        "require_password: Enabled.",
        "next_page_token=" + F + "abc123def456ghi789jkl",
        "continuation-token: " + F + "abc123def456ghi789jkl",
    ],
)
def test_references_placeholders_and_cursors_are_allowed(value: str) -> None:
    assert detect_secret(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "DB_PASSWORD=${DB_PASSWORD}synthetic-value-1",
        "DB_PASSWORD=${DB_PASSWORD:-synthetic-value-1}",
        "DB_PASSWORD=$ynthetic-value-1",
        "DB_PASSWORD=<synthetic>-value-1",
        "require_password: disabled-synthetic-1",
        "page_password=" + F + "synthetic-value-1",
        "csrf_token: " + F + "0123456789abcdef0123",
        "page_access_token=" + F + "abc123def456ghi789jkl",
    ],
)
def test_values_that_only_resemble_a_placeholder_are_rejected(value: str) -> None:
    assert detect_secret(value) is not None


@pytest.mark.parametrize(
    ("value", "label"),
    [
        ("password=$uper" + F + "Synthetic9", "password assignment"),
        ("DB_PASSWORD: $ynthetic" + F + "9value", "password assignment"),
        ("password for the database: $uper" + F + "Synthetic9", "password phrase"),
        ("пароль от базы: $ynthetic" + F + "9value", "password phrase"),
    ],
)
def test_a_value_starting_with_a_dollar_sign_is_not_a_variable_unless_uppercase(
    value: str, label: str
) -> None:
    assert detect_secret(value) == label
