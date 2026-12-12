"""Real loopback TLS protocol controls, with only synthetic in-memory registry data."""

import hashlib
import http.client
import http.server
import json
import runpy
import ssl
import subprocess
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest


@pytest.fixture(scope="module")
def release_registry_module():
    # The pytest console entrypoint does not add the checkout root to sys.path.
    # Keep repository-script imports scoped, as other contract probes do.
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
        from scripts.ci import release_registry

        yield release_registry


@pytest.fixture
def registry(tmp_path: Path, release_registry_module):
    certificate, key = tmp_path / "ca.pem", tmp_path / "key.pem"
    subprocess.run(  # noqa: S603 - fixed executable, synthetic test-only certificate paths
        [
            "/usr/bin/openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    objects, effects = {}, []
    state = {
        "fail_after_persist": False,
        "corrupt_readback": False,
        "escape_upload": False,
        "ghcr_upload": False,
    }
    prefix = "/v2/kimonus/knowledge-vault-mcp/"

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, status, data=b"", headers=None):
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_HEAD(self):
            assert self.headers["Authorization"] == "Bearer synthetic-only"
            assert "application/vnd.oci.image.index.v1+json" in self.headers["Accept"]
            assert "application/vnd.oci.image.manifest.v1+json" in self.headers["Accept"]
            self.respond(200 if self.path in objects else 404)

        def do_GET(self):
            assert self.headers["Authorization"] == "Bearer synthetic-only"
            raw = objects.get(self.path)
            if raw is None:
                self.respond(404)
            else:
                self.respond(200, (b"!" + raw[1:]) if state["corrupt_readback"] else raw)

        def do_POST(self):
            assert self.path == prefix + "blobs/uploads/"
            assert self.headers["Authorization"] == "Bearer synthetic-only"
            location = prefix + "blobs/uploads/synthetic-session"
            if state["ghcr_upload"]:
                location = prefix + "blobs/upload/synthetic-session"
            if state["escape_upload"]:
                location = "https://example.invalid/credential-target"
            self.respond(202, headers={"Location": location})

        def do_PUT(self):
            assert self.headers["Authorization"] == "Bearer synthetic-only"
            parsed = urlsplit(self.path)
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            target = parsed.path
            if target in {
                prefix + "blobs/uploads/synthetic-session",
                prefix + "blobs/upload/synthetic-session",
            }:
                assert parse_qs(parsed.query) == {"digest": [digest]}
                target = prefix + "blobs/" + digest
            else:
                assert target == prefix + "manifests/" + digest
            objects[target] = raw
            effects.append(target)
            if state["fail_after_persist"]:
                state["fail_after_persist"] = False
                self.respond(500)
            else:
                self.respond(201)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certificate, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    trusted = ssl.create_default_context(cafile=str(certificate))
    transport = release_registry_module.Registry(
        "kimonus/knowledge-vault-mcp",
        "synthetic-only",
        _connection=lambda: http.client.HTTPSConnection(
            "127.0.0.1", server.server_port, context=trusted, timeout=10
        ),
    )
    try:
        yield transport, objects, effects, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
        assert not thread.is_alive()


@pytest.mark.parametrize("kind", ["blobs", "manifests"])
def test_real_tls_exact_upload_readback_and_replay(registry, tmp_path: Path, kind):
    transport, objects, effects, _ = registry
    raw = b'{"schemaVersion":2,"synthetic":"exact original bytes"}\n'
    path = tmp_path / "object"
    path.write_bytes(raw)
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    media = "application/vnd.oci.image.manifest.v1+json"
    transport.put(kind, digest, len(raw), path, media)
    assert transport.verify(kind, digest, len(raw))
    assert list(objects.values()) == [raw]
    assert len(effects) == 1
    transport.put(kind, digest, len(raw), path, media)
    assert len(effects) == 1


def test_real_tls_interrupted_commit_retry_and_corrupt_readback(
    registry, tmp_path: Path, release_registry_module
):
    transport, _, effects, state = registry
    raw = b"synthetic committed bytes"
    path = tmp_path / "object"
    path.write_bytes(raw)
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    state["fail_after_persist"] = True
    with pytest.raises(release_registry_module.RegistryError, match="refused"):
        transport.put("blobs", digest, len(raw), path, "application/octet-stream")
    transport.put("blobs", digest, len(raw), path, "application/octet-stream")
    assert len(effects) == 1
    state["corrupt_readback"] = True
    with pytest.raises(release_registry_module.RegistryError, match="readback differs"):
        transport.verify("blobs", digest, len(raw))


def test_real_tls_ghcr_singular_upload_route(registry, tmp_path: Path):
    transport, objects, effects, state = registry
    state["ghcr_upload"] = True
    raw = b"synthetic GHCR upload"
    path = tmp_path / "blob"
    path.write_bytes(raw)
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    transport.put("blobs", digest, len(raw), path, "application/octet-stream")
    assert transport.verify("blobs", digest, len(raw))
    assert list(objects.values()) == [raw]
    assert len(effects) == 1


def test_real_tls_refuses_upload_credential_escape(
    registry, tmp_path: Path, release_registry_module
):
    transport, _, effects, state = registry
    path = tmp_path / "object"
    path.write_bytes(b"synthetic")
    digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    state["escape_upload"] = True
    with pytest.raises(release_registry_module.RegistryError, match="redirect refused"):
        transport.put("blobs", digest, path.stat().st_size, path, "application/octet-stream")
    assert not effects


def test_real_tls_refuses_untrusted_server_certificate(registry, release_registry_module):
    transport, _, effects, _ = registry
    target = transport.connection()
    untrusted = release_registry_module.Registry(
        transport.repository,
        "synthetic-only",
        _connection=lambda: http.client.HTTPSConnection(target.host, target.port, timeout=5),
    )
    with pytest.raises(release_registry_module.RegistryError, match="connection unavailable"):
        untrusted.verify("blobs", "sha256:" + "a" * 64, 1)
    assert not effects


def test_real_tls_promotes_complete_original_graph_and_replays(registry, tmp_path: Path):
    from scripts.ci import release_candidate, release_manifest, release_registry

    fixture = runpy.run_path(str(Path(__file__).parents[1] / "unit/test_release_candidate.py"))
    for architecture in ("amd64", "arm64"):
        fixture["native_export"](tmp_path / (architecture + ".tar"), architecture)
    layout = tmp_path / "layout"
    release_candidate.assemble(tmp_path / "amd64.tar", tmp_path / "arm64.tar", layout)
    image = release_manifest._image(layout, release_manifest.Inventory())
    transport, objects, effects, _ = registry
    intents = []
    release_registry.copy(layout, image, transport, lambda *event: intents.append(event))
    originals = {
        "sha256:" + path.name: path.read_bytes() for path in (layout / "blobs/sha256").iterdir()
    }
    # Assembly also retains the two original native entrypoint indexes. They are
    # historical inputs, not reachable from the new multi-platform root graph.
    expected = {}

    def reachable(digest):
        if digest in expected:
            return
        raw = originals[digest]
        expected[digest] = raw
        try:
            document = json.loads(raw)
        except ValueError:
            return
        if document.get("schemaVersion") == 2:
            for descriptor in document.get("manifests", []) + document.get("layers", []):
                reachable(descriptor["digest"])
            if "config" in document:
                reachable(document["config"]["digest"])

    reachable(image["index"]["digest"])
    assert {path.rsplit("/", 1)[1]: raw for path, raw in objects.items()} == expected
    assert effects[-1].endswith("/manifests/" + image["index"]["digest"])
    assert intents[-1] == ("index", transport.repository, image["index"]["digest"])
    writes = len(effects)
    release_registry.copy(layout, image, transport, lambda *event: intents.append(event))
    assert len(effects) == writes
