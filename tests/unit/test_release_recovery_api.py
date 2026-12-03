"""Authenticated recovery selection and transport boundaries, without publication."""

import copy
import hashlib
import io
import zipfile
from types import SimpleNamespace

import pytest
from scripts.ci import release_manifest, release_recovery


class API:
    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.run = {
            "id": 123,
            "head_sha": "a" * 40,
            "head_branch": "v0.0.0",
            "event": "push",
            "path": ".github/workflows/release.yml",
            "repository": {"full_name": "kimonus/knowledge-vault-mcp"},
            "run_attempt": 3,
        }
        self.requests = []

    def get(self, suffix):
        self.requests.append(suffix)
        assert suffix == "/actions/runs/123"
        return copy.deepcopy(self.run)

    def pages(self, suffix, field):
        self.requests.append((suffix, field))
        assert (suffix, field) == ("/actions/runs/123/artifacts", "artifacts")
        return copy.deepcopy(self.artifacts)


@pytest.fixture
def context(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    (tmp_path / "policy.json").write_bytes(
        release_manifest.canonical({"source": "a" * 40, "tag": "v0.0.0"})
    )
    (tmp_path / "authorization.json").write_bytes(
        release_manifest.canonical({"scope": "synthetic", "reviewed_on": "2026-12-03"})
    )
    environment = {
        "GITHUB_SHA": "a" * 40,
        "GITHUB_RUN_ID": "123",
        "GITHUB_REF": "refs/tags/v0.0.0",
        "GITHUB_RUN_ATTEMPT": "3",
        "GH_TOKEN": "synthetic-runtime-credential",
    }
    monkeypatch.setattr(release_recovery, "existing_release", lambda *_: None, raising=False)
    return tmp_path, environment, release_recovery.identity(tmp_path, environment)


def archive(root):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as destination:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                destination.write(path, str(path.relative_to(root)))
    return output.getvalue()


def sealed_zip(directory, identity):
    original = directory / "original"
    release_recovery.capture(original, identity, "sha256:" + "b" * 64)
    assets = directory / "assets"
    assets.mkdir(mode=0o700)
    (assets / "original.sigstore.json").write_bytes(b"original nondeterministic signature bytes")
    release_recovery.seal(original, identity, assets)
    return archive(original)


def artifact(kind, attempt, identifier, raw=b"synthetic metadata"):
    return {
        "id": identifier,
        "name": f"native-release-recovery-123-{attempt}-{kind}",
        "expired": False,
        "size_in_bytes": len(raw),
        "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "workflow_run": {"id": 123, "head_sha": "a" * 40},
    }


def test_expired_sealed_original_never_falls_back_to_older_dashboard(context, monkeypatch):
    directory, environment, _ = context
    expired = artifact("sealed", 2, 102) | {"expired": True}
    api = API([artifact("dashboard", 1, 101), expired])
    downloads = []
    monkeypatch.setattr(release_recovery.subprocess, "run", lambda *a, **_: downloads.append(a))
    with pytest.raises(ValueError):
        release_recovery.restore(directory, environment, api=api)
    assert not downloads


@pytest.mark.parametrize("dashboard_present", [False, True])
def test_missing_sealed_original_refuses_existing_partial_release(
    context, monkeypatch, dashboard_present
):
    directory, environment, _ = context
    api = API([artifact("dashboard", 2, 102)] if dashboard_present else [])
    monkeypatch.setattr(
        release_recovery,
        "existing_release",
        lambda *_: {
            "tag_name": "v0.0.0",
            "draft": True,
            "assets": [{"name": "already-uploaded.sigstore.json", "id": 99}],
        },
    )
    downloads = []
    monkeypatch.setattr(release_recovery.subprocess, "run", lambda *a, **_: downloads.append(a))
    with pytest.raises(ValueError):
        release_recovery.restore(directory, environment, api=api)
    assert not downloads


def test_available_sealed_original_preferred_over_newer_dashboard(context, monkeypatch):
    directory, environment, identity = context
    raw = sealed_zip(directory, identity)
    api = API([artifact("sealed", 1, 101, raw), artifact("dashboard", 2, 102)])
    downloads = []

    def download(argv, **kwargs):
        downloads.append(argv)
        assert argv[-1].endswith("/artifacts/101/zip")
        kwargs["stdout"].write(raw)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(release_recovery.subprocess, "run", download)
    restored = release_recovery.restore(directory, environment, api=api)
    assert restored["assets"] is not None
    assert len(downloads) == 1
    assert (directory / "recovery/sealed/release/original.sigstore.json").read_bytes() == (
        b"original nondeterministic signature bytes"
    )


@pytest.mark.parametrize(
    "changed",
    [
        {"head_sha": "f" * 40},
        {"event": "workflow_dispatch"},
        {"path": ".github/workflows/untrusted.yml"},
        {"repository": {"full_name": "other/repository"}},
    ],
)
def test_authenticated_workflow_identity_refused_before_download(context, monkeypatch, changed):
    directory, environment, _ = context
    api = API([artifact("sealed", 1, 101)])
    api.run.update(changed)
    downloads = []
    monkeypatch.setattr(release_recovery.subprocess, "run", lambda *a, **_: downloads.append(a))
    with pytest.raises(ValueError, match="workflow"):
        release_recovery.restore(directory, environment, api=api)
    assert not downloads
    assert api.requests == ["/actions/runs/123"]


def test_download_cli_uses_same_credential_and_fixed_github_host(context, monkeypatch):
    directory, environment, identity = context
    raw = sealed_zip(directory, identity)
    api = API([artifact("sealed", 2, 102, raw)])
    monkeypatch.setenv("GH_HOST", "untrusted.example")
    monkeypatch.setenv("GH_TOKEN", "different-ambient-fixture")
    observed = []

    def download(_argv, **kwargs):
        observed.append(kwargs["env"])
        kwargs["stdout"].write(raw)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(release_recovery.subprocess, "run", download)
    release_recovery.restore(directory, environment, api=api)
    assert observed[0]["GH_HOST"] == "github.com"
    assert observed[0]["GH_TOKEN"] == environment["GH_TOKEN"]
    assert observed[0]["GH_PROMPT_DISABLED"] == "1"
    assert observed[0]["PATH"] == "/usr/bin:/bin"


def test_dashboard_only_marker_without_original_graph_is_refused(context, monkeypatch):
    directory, environment, identity = context
    original = directory / "original"
    release_recovery.capture(original, identity, "sha256:" + "b" * 64)
    raw = archive(original)
    api = API([artifact("dashboard", 2, 102, raw)])

    def download(_argv, **kwargs):
        kwargs["stdout"].write(raw)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(release_recovery.subprocess, "run", download)
    with pytest.raises((ValueError, OSError)):
        release_recovery.restore(directory, environment, api=api)


def test_dashboard_only_recovery_preserves_original_prepublication_graph(context, monkeypatch):
    directory, environment, identity = context
    original = directory / "original"
    graph = directory / "dashboard.oci.tar"
    graph.write_bytes(b"synthetic original nondeterministic Dashboard OCI graph")
    release_recovery.capture(original, identity, "sha256:" + "b" * 64, graph)
    raw = archive(original)
    api = API([artifact("dashboard", 2, 102, raw)])

    def download(_argv, **kwargs):
        kwargs["stdout"].write(raw)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(release_recovery.subprocess, "run", download)
    restored = release_recovery.restore(directory, environment, api=api)
    assert restored["assets"] is None
    assert (directory / "recovery/dashboard.oci.tar").read_bytes() == (
        b"synthetic original nondeterministic Dashboard OCI graph"
    )


def test_sealed_recovery_does_not_duplicate_dashboard_layers(context, monkeypatch):
    directory, environment, identity = context
    original = directory / "original"
    graph = directory / "dashboard.oci.tar"
    graph.write_bytes(b"synthetic original Dashboard layer bytes")
    release_recovery.capture(original, identity, "sha256:" + "b" * 64, graph)
    assets = directory / "assets"
    assets.mkdir(mode=0o700)
    (assets / "release.sigstore.json").write_bytes(b"original release signature")
    release_recovery.seal(original, identity, assets)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as destination:
        for path in sorted(original.rglob("*")):
            if path.is_file() and path.name != "dashboard.oci.tar":
                destination.write(path, str(path.relative_to(original)))
    raw = output.getvalue()
    api = API([artifact("sealed", 2, 102, raw)])

    def download(_argv, **kwargs):
        kwargs["stdout"].write(raw)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(release_recovery.subprocess, "run", download)
    restored = release_recovery.restore(directory, environment, api=api)
    assert restored["assets"] is not None
    assert not (directory / "recovery/dashboard.oci.tar").exists()
