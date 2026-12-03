"""Physical runner safety contracts; no synthetic result claims Mac execution."""

import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def physical():
    spec = importlib.util.spec_from_file_location(
        "apple_physical", ROOT / "deploy/standalone/apple-physical.py"
    )
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class Response(io.BytesIO):
    status = 200

    def __init__(self, value, content_type="application/json", status=200):
        super().__init__(value)
        self.status = status
        self.headers = {"Content-Type": content_type, "Mcp-Session-Id": "fixture-session"}


def client(physical, value, **options):
    result = physical.Client.__new__(physical.Client)
    result.url, result.token, result.sequence, result.session = (
        "https://localhost:8443",
        "fixture",
        0,
        None,
    )
    result.opener = SimpleNamespace(open=lambda *_a, **_k: Response(value, **options))
    return result


def test_mcp_client_reads_sse_and_binds_session(physical):
    transport = client(
        physical,
        b'data: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n\n',
        content_type="text/event-stream",
    )
    assert transport.rpc("tools/list", {}) == {"tools": []}
    assert transport.session == "fixture-session"


@pytest.mark.parametrize("value", [b"data: {}\ndata: {}\n", b"event: ping\n"])
def test_mcp_client_refuses_ambiguous_stream_response(physical, value):
    transport = client(physical, value, content_type="text/event-stream")
    with pytest.raises(physical.ORCH["Refused"]):
        transport.request("/mcp", {})


def test_mcp_client_preserves_plain_text_denial_status(physical):
    transport = client(physical, b"Denied private request", content_type="text/plain", status=401)
    assert transport.request("/api/v1/statistics") == (401, None)


def test_mcp_client_refuses_wrong_rpc_response_identity(physical):
    transport = client(physical, b'{"id":99,"result":{}}')
    with pytest.raises(physical.ORCH["Refused"]):
        transport.rpc("tools/list", {})


def test_tool_scope_negative_requires_actual_error(physical):
    transport = client(physical, b"{}")
    transport.rpc = lambda *_: {"isError": False, "structuredContent": {"unexpected": True}}
    with pytest.raises(physical.ORCH["Refused"]):
        transport.tool("forget_knowledge", {}, denied=True)


def test_failed_step_retains_sanitized_failure_and_not_exception_text(physical, tmp_path):
    evidence = physical.Evidence(tmp_path / "packet")

    def failed():
        raise RuntimeError("synthetic-private-exception-payload")

    with pytest.raises(RuntimeError):
        evidence.step("fixture-failure", failed)
    raw = (evidence.path / "execution.json").read_text()
    assert "synthetic-private-exception-payload" not in raw
    assert json.loads(raw)["runtime_acceptance"] == "NOT ACCEPTED"
    assert json.loads(raw)["steps"][0]["status"] == "FAILED"


def test_external_peer_requires_reachable_same_mac_positive_control(physical, monkeypatch):
    calls = []

    def execute(argv, **kwargs):
        calls.append((argv, kwargs))
        return (
            b'{"control_peer":["192.0.2.10",22],"control_local":["192.0.2.20",45000],'
            b'"refused_targets":["192.0.2.10"]}'
        )

    monkeypatch.setattr(physical, "run", execute)
    monkeypatch.setitem(
        physical.ORCH["BOUNDARY"], "call", lambda _: b"inet 192.0.2.10 netmask 255.255.255.0\n"
    )
    with pytest.raises(physical.ORCH["Refused"]):
        physical.lan_denial("peer", ["192.0.2.10"], 8443, {"host": "192.0.2.20", "port": 22})
    assert not calls
    receipt = physical.lan_denial("peer", ["192.0.2.10"], 8443, {"host": "192.0.2.10", "port": 22})
    assert receipt["control_peer"] == ["192.0.2.10", 22]
    script = calls[-1][0][-1]
    assert script.index("as control:") < script.index("for target")
    assert "192.0.2.10 22 8443 192.0.2.10" in script


@pytest.mark.parametrize("peer", ["-oProxyCommand=unsafe", "peer;bad", "peer\ninvalid"])
def test_peer_alias_cannot_inject_ssh_options_or_shell(physical, peer):
    with pytest.raises(physical.ORCH["Refused"]):
        physical.lan_denial(peer, ["192.0.2.10"], 8443, {"host": "192.0.2.10", "port": 22})


def test_token_negative_checks_expected_status(physical, monkeypatch):
    monkeypatch.setattr(
        physical, "Client", lambda *_: SimpleNamespace(request=lambda *_a, **_k: (200, {}))
    )
    with pytest.raises(physical.ORCH["Refused"]):
        physical.token_status(Path("unused"), 8443, "fixture-retired", 401)


def test_owned_state_prepare_cannot_adopt_existing_state(physical, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(physical, "run", lambda *a, **_: calls.append(a))
    with pytest.raises(physical.ORCH["Refused"]):
        physical.prepare({"state": str(tmp_path)}, "docker-desktop", "a" * 40)
    assert not calls
