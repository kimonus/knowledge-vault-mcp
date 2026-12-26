import asyncio
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

from knowledge_vault.api.middleware import (
    ObservabilityMiddleware,
    OriginValidationMiddleware,
    RequestSizeLimitMiddleware,
    StandaloneHostMiddleware,
    _safe_route,
)
from knowledge_vault.embeddings.base import EmbeddingsUnavailableError
from knowledge_vault.embeddings.providers import (
    DeterministicFakeProvider,
    SentenceTransformerProvider,
)


@pytest.fixture(autouse=True)
def _stand_in_models_have_no_tokenizer(monkeypatch: pytest.MonkeyPatch) -> None:
    # The tokenizer contract has its own tests with real snapshots.
    monkeypatch.setattr(
        "knowledge_vault.embeddings.providers.apply_tokenizer_contract", lambda *_: None
    )


async def test_fake_provider_is_normalized_and_deterministic() -> None:
    provider = DeterministicFakeProvider(dimensions=8, model_id="fake-test")
    assert provider.model_id == "fake-test"
    assert provider.dimensions == 8
    first = await provider.embed(["zażółć", "zażółć"])
    assert first[0] == first[1]
    assert len(first[0]) == 8
    assert sum(value * value for value in first[0]) == pytest.approx(1.0)


async def test_sentence_transformer_provider_lazy_success_and_dimension_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, bool]] = []

    class Model:
        def __init__(self, model_id: str, *, local_files_only: bool) -> None:
            calls.append((model_id, local_files_only))

        def encode(self, texts: list[str], *, normalize_embeddings: bool) -> list[list[float]]:
            assert normalize_embeddings
            return [[float(index), 1.0] for index, _ in enumerate(texts)]

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=Model)
    )
    provider = SentenceTransformerProvider("not-a-local-path", dimensions=2)
    assert provider.model_id == "not-a-local-path"
    assert provider.dimensions == 2
    assert await provider.embed(["one", "two"]) == [[0.0, 1.0], [1.0, 1.0]]
    # Weights are loaded from local files only unless a developer opts in to downloading.
    assert calls == [("not-a-local-path", True)]
    downloading = SentenceTransformerProvider("not-a-local-path", dimensions=2, allow_download=True)
    await downloading.embed(["one"])
    assert calls[-1] == ("not-a-local-path", False)

    assert provider.degraded is False
    mismatched = SentenceTransformerProvider("not-a-local-path", dimensions=3)
    with pytest.raises(EmbeddingsUnavailableError, match="unexpected dimensions"):
        await mismatched.embed(["one"])
    # The model loaded, but a call that cannot succeed is still reported as degraded.
    assert mismatched.degraded is True


async def test_sentence_transformer_provider_wraps_load_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenModel:
        def __init__(self, model_id: str, *, local_files_only: bool) -> None:
            del model_id, local_files_only
            raise RuntimeError("model detail that must not escape")

    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=BrokenModel),
    )
    provider = SentenceTransformerProvider("broken", dimensions=2)
    with pytest.raises(EmbeddingsUnavailableError, match="could not be loaded"):
        await provider.embed(["private text"])


async def test_sentence_transformer_provider_recovers_after_failed_first_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    class FlakyModel:
        def __init__(self, _model_id: str, *, local_files_only: bool) -> None:
            nonlocal attempts
            assert local_files_only
            attempts += 1
            if attempts == 1:
                raise OSError("interrupted initialization")

        def encode(self, texts: list[str], *, normalize_embeddings: bool) -> list[list[float]]:
            assert normalize_embeddings
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=FlakyModel)
    )
    provider = SentenceTransformerProvider("independent-model", dimensions=2, retry_after_seconds=0)
    with pytest.raises(EmbeddingsUnavailableError):
        await provider.embed(["probe"])
    assert await provider.embed(["probe"]) == [[1.0, 0.0]]
    assert attempts == 2


async def test_sentence_transformer_provider_loads_once_under_concurrent_first_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three searches at once each loaded a copy of the model and the API ran out of memory."""
    loads: list[str] = []
    active = 0
    most_active = 0

    class SlowModel:
        def __init__(self, model_id: str, *, local_files_only: bool) -> None:
            del local_files_only
            time.sleep(0.05)
            loads.append(model_id)

        def encode(self, texts: list[str], *, normalize_embeddings: bool) -> list[list[float]]:
            nonlocal active, most_active
            del normalize_embeddings
            active += 1
            most_active = max(most_active, active)
            time.sleep(0.01)
            active -= 1
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=SlowModel)
    )
    provider = SentenceTransformerProvider("model", dimensions=2)
    results = await asyncio.gather(*(provider.embed([f"query {n}"]) for n in range(5)))
    assert results == [[[1.0, 0.0]]] * 5
    assert loads == ["model"]
    assert most_active == 1


async def test_sentence_transformer_provider_backs_off_once_for_concurrent_failed_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[str] = []

    class BrokenModel:
        def __init__(self, model_id: str, *, local_files_only: bool) -> None:
            del local_files_only
            time.sleep(0.02)
            attempts.append(model_id)
            raise RuntimeError("missing weights")

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=BrokenModel)
    )
    provider = SentenceTransformerProvider("model", dimensions=2)
    outcomes = await asyncio.gather(
        *(provider.embed(["query"]) for _ in range(4)), return_exceptions=True
    )
    assert all(isinstance(outcome, EmbeddingsUnavailableError) for outcome in outcomes)
    assert attempts == ["model"]
    assert provider.degraded is True


async def test_size_limit_handles_non_http_declared_and_streamed_bodies() -> None:
    sent: list[dict[str, Any]] = []
    delegated: list[str] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        delegated.append(scope["type"])
        if scope["type"] == "http":
            await receive()
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def empty_receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    middleware = RequestSizeLimitMiddleware(app, max_bytes=4)
    await middleware({"type": "lifespan"}, empty_receive, send)  # type: ignore[arg-type]
    assert delegated == ["lifespan"]

    sent.clear()
    await middleware(
        {"type": "http", "headers": [(b"content-length", b"5")]},  # type: ignore[arg-type]
        empty_receive,
        send,
    )
    assert sent[0]["status"] == 413

    sent.clear()

    async def large_receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"12345", "more_body": False}

    await middleware({"type": "http", "headers": []}, large_receive, send)  # type: ignore[arg-type]
    assert sent[0]["status"] == 413


async def test_observability_delegates_non_http_and_route_is_bounded() -> None:
    delegated: list[str] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del receive, send
        delegated.append(scope["type"])

    async def receive() -> dict[str, Any]:
        return {"type": "lifespan.startup"}

    async def send(message: dict[str, Any]) -> None:
        del message

    await ObservabilityMiddleware(app)({"type": "lifespan"}, receive, send)  # type: ignore[arg-type]
    assert delegated == ["lifespan"]
    assert (
        _safe_route("/api/v1/assertions/00000000-0000-0000-0000-000000000001")
        == "/api/v1/assertions/{id}"
    )
    assert _safe_route("/api/v1/flushes/abc/parts/7") == "/api/v1/flushes/{id}/parts/{n}"
    assert _safe_route("/mcp/") == "/mcp"
    assert _safe_route("/.well-known/oauth-protected-resource/mcp") == "/.well-known/{document}"
    # Arbitrary caller-chosen paths collapse into one label and cannot mint metric series.
    assert _safe_route("/" + ("x" * 41)) == "{unmatched}"
    assert _safe_route("/probe-1/2") == _safe_route("/probe-3/4") == "{unmatched}"


async def test_provider_backs_off_after_a_failed_load(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    class BrokenModel:
        def __init__(self, model_id: str, *, local_files_only: bool) -> None:
            nonlocal attempts
            del model_id, local_files_only
            attempts += 1
            raise OSError("weights are not available locally")

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=BrokenModel)
    )
    provider = SentenceTransformerProvider("missing", dimensions=2, retry_after_seconds=60)
    assert provider.degraded is False
    for _ in range(5):
        with pytest.raises(EmbeddingsUnavailableError):
            await provider.embed(["query"])
    # Only the first call paid for a load attempt; the rest failed fast.
    assert attempts == 1
    assert provider.degraded is True

    eager = SentenceTransformerProvider("missing", dimensions=2, retry_after_seconds=0)
    for _ in range(2):
        with pytest.raises(EmbeddingsUnavailableError):
            await eager.embed(["query"])
    assert attempts == 3


async def _run(app: Any, scope: dict[str, Any], body: bytes = b"") -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    return sent


async def test_size_limit_overrides_an_application_error_for_the_aborted_read() -> None:
    async def framework_like_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope
        try:
            await receive()
        except Exception:
            await send({"type": "http.response.start", "status": 400, "headers": []})
            await send({"type": "http.response.body", "body": b"could not parse"})

    middleware = RequestSizeLimitMiddleware(framework_like_app, max_bytes=4)
    sent = await _run(middleware, {"type": "http", "headers": []}, b"12345")
    assert [message["status"] for message in sent if "status" in message] == [413]
    # A non-numeric Content-Length is left to the server and application, not a crash here.
    assert (
        await _run(
            middleware, {"type": "http", "headers": [(b"content-length", b"not-a-number")]}, b"1"
        )
        == []
    )


async def test_origin_validation_allows_native_clients_and_configured_origins() -> None:
    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope, receive
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = OriginValidationMiddleware(
        app, allowed_origins=frozenset({"https://Tools.Example.com/"})
    )

    async def status(path: str, *origins: bytes) -> int:
        headers = [(b"origin", origin) for origin in origins]
        return (await _run(middleware, {"type": "http", "path": path, "headers": headers}))[0][
            "status"
        ]

    assert await status("/mcp") == 204
    assert await status("/mcp", b"https://tools.example.com") == 204
    assert await status("/mcp", b"https://evil.example") == 403
    assert await status("/mcp/", b"null") == 403
    assert await status("/mcp", b"https://tools.example.com", b"https://evil.example") == 403
    assert await status("/api/v1/search", b"https://evil.example") == 204
    assert await _run(middleware, {"type": "lifespan"}) == [
        {"type": "http.response.start", "status": 204, "headers": []},
        {"type": "http.response.body", "body": b""},
    ]


async def test_observability_turns_unhandled_errors_into_content_free_responses() -> None:
    async def failing(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope, receive, send
        raise RuntimeError("private assertion text in an exception message")

    sent = await _run(
        ObservabilityMiddleware(failing),
        {"type": "http", "method": "POST", "path": "/api/v1/search", "headers": []},
    )
    assert sent[0]["status"] == 500
    assert any(name == b"x-request-id" for name, _ in sent[0]["headers"])
    assert b"private assertion text" not in sent[1]["body"]

    async def fails_after_start(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope, receive
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("stream broke")

    sent = await _run(
        ObservabilityMiddleware(fails_after_start),
        {"type": "http", "method": "GET", "path": "/mcp", "headers": []},
    )
    assert [message["type"] for message in sent] == ["http.response.start"]


async def test_observability_bounds_method_and_measures_consumed_bytes() -> None:
    from knowledge_vault.observability.metrics import HTTP_BODY_BYTES, HTTP_REQUESTS

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"abc", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        del message

    labels = {"method": "OTHER", "route": "{unmatched}", "status": "200"}
    before = HTTP_REQUESTS.labels(**labels)._value.get()
    request_sum = HTTP_BODY_BYTES.labels(direction="request")._sum.get()
    response_sum = HTTP_BODY_BYTES.labels(direction="response")._sum.get()
    await ObservabilityMiddleware(app)(  # type: ignore[arg-type]
        {"type": "http", "method": "CANARY_PRIVATE_METHOD", "path": "/private", "headers": []},
        receive,
        send,
    )
    assert HTTP_REQUESTS.labels(**labels)._value.get() == before + 1
    assert HTTP_BODY_BYTES.labels(direction="request")._sum.get() == request_sum + 3
    assert HTTP_BODY_BYTES.labels(direction="response")._sum.get() == response_sum + 2
    assert "CANARY_PRIVATE_METHOD" not in str(list(HTTP_REQUESTS.collect()))


async def test_observability_does_not_echo_arbitrary_request_id() -> None:
    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope, receive
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    result = await _run(
        ObservabilityMiddleware(app),
        {
            "type": "http",
            "method": "GET",
            "path": "/mcp",
            "headers": [(b"x-request-id", b"synthetic-private-canary")],
        },
    )
    assert b"synthetic-private-canary" not in repr(result).encode()


async def test_observability_classifies_denials_without_request_content() -> None:
    categories: list[str] = []

    class Recorder:
        async def record_security(self, category: str) -> None:
            categories.append(category)

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope, receive
        await send({"type": "http.response.start", "status": 403, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    await _run(
        ObservabilityMiddleware(app, analytics=Recorder()),
        {"type": "http", "method": "POST", "path": "/canary-secret", "headers": []},
    )
    assert categories == ["forbidden"]


async def test_invalid_host_and_origin_record_fixed_categories() -> None:
    categories: list[str] = []

    class Recorder:
        async def record_security(self, category: str) -> None:
            categories.append(category)

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        raise AssertionError("invalid request must not reach application")

    host = StandaloneHostMiddleware(app, frozenset({"localhost"}), analytics=Recorder())
    origin = OriginValidationMiddleware(app, frozenset(), analytics=Recorder())
    assert (await _run(host, {"type": "http", "path": "/mcp", "headers": []}))[0]["status"] == 400
    assert (
        await _run(
            origin,
            {"type": "http", "path": "/mcp", "headers": [(b"origin", b"https://evil.invalid")]},
        )
    )[0]["status"] == 403
    assert categories == ["invalid_host", "invalid_origin"]


class _RecordingSpan:
    def __init__(self, name: str, attributes: dict[str, Any]) -> None:
        self.name = name
        self.attributes = dict(attributes)
        self.status: Any = None

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def set_status(self, status: Any) -> None:
        self.status = status

    def __enter__(self) -> "_RecordingSpan":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


class _RecordingTracer:
    def __init__(self) -> None:
        self.spans: list[_RecordingSpan] = []

    def start_as_current_span(self, name: str, **options: Any) -> _RecordingSpan:
        span = _RecordingSpan(name, options["attributes"])
        self.spans.append(span)
        return span


async def test_request_spans_are_content_free_and_optional() -> None:
    async def failing(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope, receive, send
        raise RuntimeError("private assertion text in an exception message")

    async def healthy(scope: dict[str, Any], receive: Any, send: Any) -> None:
        del scope, receive
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    tracer = _RecordingTracer()
    path = "/api/v1/assertions/00000000-0000-0000-0000-000000000001"
    await _run(
        ObservabilityMiddleware(healthy, tracer=tracer),
        {"type": "http", "method": "GET", "path": path, "headers": []},
    )
    await _run(
        ObservabilityMiddleware(failing, tracer=tracer),
        {"type": "http", "method": "POST", "path": "/secret-looking-path", "headers": []},
    )
    ok, failed = tracer.spans
    assert ok.name == "GET /api/v1/assertions/{id}"
    assert ok.attributes == {
        "http.request.method": "GET",
        "http.route": "/api/v1/assertions/{id}",
        "http.response.status_code": 200,
    }
    assert failed.name == "POST {unmatched}"
    assert failed.attributes["error.type"] == "RuntimeError"
    assert failed.attributes["http.response.status_code"] == 500
    assert failed.status is not None
    assert "private" not in str(failed.attributes) and "secret-looking" not in failed.name


def test_tracing_is_off_by_default_and_fails_closed_without_the_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from knowledge_vault.observability.tracing import configure_tracing

    assert configure_tracing(enabled=False, service="s", version="v") is None
    monkeypatch.setitem(sys.modules, "opentelemetry.sdk.trace", None)
    with pytest.raises(RuntimeError, match="requires opentelemetry-sdk"):
        configure_tracing(enabled=True, service="s", version="v")


def test_tracing_configures_an_exporting_provider_when_the_sdk_is_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry import trace

    from knowledge_vault.observability import tracing

    created: dict[str, Any] = {}

    class Provider:
        def __init__(self, resource: Any) -> None:
            created["resource"] = resource
            self.processors: list[Any] = []

        def add_span_processor(self, processor: Any) -> None:
            self.processors.append(processor)

    modules = {
        "opentelemetry.exporter.otlp.proto.http.trace_exporter": SimpleNamespace(
            OTLPSpanExporter=lambda: "exporter"
        ),
        "opentelemetry.sdk.resources": SimpleNamespace(
            Resource=SimpleNamespace(create=lambda attributes: attributes)
        ),
        "opentelemetry.sdk.trace": SimpleNamespace(TracerProvider=Provider),
        "opentelemetry.sdk.trace.export": SimpleNamespace(
            BatchSpanProcessor=lambda exporter: ("batch", exporter)
        ),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    installed: list[Any] = []
    monkeypatch.setattr(trace, "set_tracer_provider", installed.append)

    tracer = tracing.configure_tracing(enabled=True, service="vault", version="1.2.3")
    assert tracer is not None
    assert created["resource"] == {"service.name": "vault", "service.version": "1.2.3"}
    assert installed[0].processors == [("batch", "exporter")]
