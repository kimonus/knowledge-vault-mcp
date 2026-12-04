"""Local-only promotion with real files and fault-backed transport boundaries."""

import json
from types import SimpleNamespace

import pytest
from scripts.ci import oci_index, release_manifest
from scripts.ci import release_promotion as promotion
from scripts.ci.release_candidate import assemble
from test_release_candidate import native_export

SOURCE = "a" * 40


def test_store_creation_syncs_root_before_parent(tmp_path, monkeypatch):
    calls = []
    original = promotion.sync_directory

    def sync(path):
        calls.append(path)
        original(path)

    monkeypatch.setattr(promotion, "sync_directory", sync)
    root = tmp_path / "store"
    promotion.LocalStore.create(root)
    assert calls[-2:] == [root, tmp_path]


@pytest.fixture
def candidate(tmp_path):
    for architecture in ("amd64", "arm64"):
        native_export(tmp_path / f"{architecture}.tar", architecture)
    layouts = []
    for kind in ("app", "backup"):
        layout = tmp_path / kind
        assemble(tmp_path / "amd64.tar", tmp_path / "arm64.tar", layout)
        layouts.append(layout)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "standalone.tar.gz").write_bytes(b"bounded synthetic package")
    (assets / "chart.tgz").write_bytes(b"bounded synthetic chart")
    document = release_manifest.build(SOURCE, *layouts, assets)
    path = tmp_path / "release-manifest.json"
    path.write_bytes(release_manifest.canonical(document))
    return SimpleNamespace(
        layouts=layouts,
        assets=assets,
        manifest=path,
        digest=oci_index._sha256(path.read_bytes()),
        document=document,
    )


class FaultStore(promotion.LocalStore):
    def __init__(self, path):
        super().__init__(path)
        self.fail = None
        self.copies, self.bindings = [], []

    def fault(self, point):
        if self.fail == point:
            self.fail = None
            raise TimeoutError("synthetic exception details must not enter journal")

    def put_blob(self, digest, size, source):
        self.copies.append(digest)
        self.fault("copy-before")
        super().put_blob(digest, size, source)
        self.fault("copy-after")

    def bind(self, kind, version, digest):
        self.bindings.append(kind)
        self.fault("bind-before")
        super().bind(kind, version, digest)
        self.fault("bind-after")


@pytest.fixture
def store(tmp_path):
    promotion.LocalStore.create(tmp_path / "store")
    return FaultStore(tmp_path / "store")


def run(candidate, store, **options):
    return promotion.rehearse(
        options.get("source", SOURCE),
        *candidate.layouts,
        candidate.assets,
        candidate.manifest,
        options.get("digest", candidate.digest),
        options.get("version", "1.2.3"),
        store,
    )


def journal(store):
    paths = list((store.root / "journals").iterdir())
    assert len(paths) == 1
    return json.loads(paths[0].read_bytes())


def test_absent_destination_copies_exact_reachable_objects_and_completion_last(candidate, store):
    result = run(candidate, store)
    expected = promotion.inventory(
        candidate.document, candidate.manifest, *candidate.layouts, candidate.assets
    )
    assert result["status"] == "complete" and result["object_count"] == len(expected)
    assert result["source_authenticated"] is result["production_authorized"] is False
    assert result["registry_contacted"] is False
    assert store.bindings == ["app", "backup", "assets"]
    for digest, item in expected.items():
        path = store.root / "blobs" / digest[7:]
        assert path.read_bytes() == item["source"].read_bytes()
        assert path.stat().st_mode & 0o777 == 0o600
    assert store.reference("app", "1.2.3") == candidate.document["images"]["app"]["index"]["digest"]
    assert (
        store.reference("backup", "1.2.3")
        == candidate.document["images"]["backup"]["index"]["digest"]
    )
    assert store.reference("assets", "1.2.3") == candidate.digest
    assert journal(store)["state"] == "complete"
    assert not list((store.root / "blobs").glob(".incoming-*"))


def test_complete_retry_is_identical_and_performs_no_writes(candidate, store):
    expected = run(candidate, store)
    files = {path: path.read_bytes() for path in store.root.rglob("*") if path.is_file()}
    store.copies.clear()
    store.bindings.clear()
    assert run(candidate, store) == expected
    assert not store.copies and not store.bindings
    assert all(path.read_bytes() == content for path, content in files.items())


@pytest.mark.parametrize("kind", ["app", "backup", "assets"])
def test_different_immutable_reference_refuses_before_copy(candidate, store, kind):
    store.bind(kind, "1.2.3", "sha256:" + "f" * 64)
    store.bindings.clear()
    with pytest.raises(ValueError, match="different immutable version"):
        run(candidate, store)
    assert not store.copies and not store.bindings
    assert not list((store.root / "blobs").iterdir())
    assert not list((store.root / "journals").iterdir())


@pytest.mark.parametrize("point", ["copy-before", "copy-after", "bind-before", "bind-after"])
def test_interruption_retains_intent_and_retry_resumes_only_identical_bytes(
    candidate, store, point
):
    store.fail = point
    with pytest.raises(TimeoutError):
        run(candidate, store)
    state = journal(store)
    assert state["state"] == "interrupted" and state["operation"] is not None
    assert "synthetic exception" not in json.dumps(state)
    prior = {path.name: path.read_bytes() for path in (store.root / "blobs").iterdir()}
    resumed = FaultStore(store.root)
    result = run(candidate, resumed)
    assert result["status"] == "complete" and journal(resumed)["state"] == "complete"
    assert not set(prior) & {digest[7:] for digest in resumed.copies}
    assert all((store.root / "blobs" / name).read_bytes() == data for name, data in prior.items())


def test_identical_existing_references_are_reused_without_replacement(candidate, store):
    for kind in ("app", "backup"):
        store.bind(kind, "1.2.3", candidate.document["images"][kind]["index"]["digest"])
    refs = {path: path.stat().st_ino for path in (store.root / "references").iterdir()}
    assert run(candidate, store)["status"] == "complete"
    assert all(path.stat().st_ino == inode for path, inode in refs.items())


def test_missing_destination_blob_is_restored_from_exact_source_without_rebinding(candidate, store):
    result = run(candidate, store)
    path = next((store.root / "blobs").iterdir())
    original = path.read_bytes()
    path.unlink()
    assert run(candidate, store) == result
    assert path.read_bytes() == original


def test_corrupt_existing_blob_is_never_overwritten(candidate, store):
    run(candidate, store)
    path = next((store.root / "blobs").iterdir())
    path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="conflicts"):
        run(candidate, store)
    assert path.read_bytes() == b"corrupt"


@pytest.mark.parametrize("case", ["source", "external_digest", "asset", "missing_blob", "trust"])
def test_bad_candidate_never_copies_or_binds(candidate, store, case):
    options = {}
    if case == "source":
        options["source"] = "b" * 40
    elif case == "external_digest":
        options["digest"] = "sha256:" + "f" * 64
    elif case == "asset":
        (candidate.assets / "chart.tgz").write_bytes(b"changed")
    elif case == "missing_blob":
        digest = candidate.document["images"]["app"]["platforms"]["linux/amd64"]["config"]
        (candidate.layouts[0] / "blobs/sha256" / digest[7:]).unlink()
    else:
        candidate.document["trust"]["builder_authenticated"] = True
        candidate.manifest.write_bytes(release_manifest.canonical(candidate.document))
        options["digest"] = oci_index._sha256(candidate.manifest.read_bytes())
    with pytest.raises((ValueError, OSError)):
        run(candidate, store, **options)
    assert not store.copies and not store.bindings
    assert not list((store.root / "journals").iterdir())


@pytest.mark.parametrize("case", ["store_identity", "journal", "private_root", "reference_link"])
def test_destination_or_journal_drift_refuses(candidate, store, case, tmp_path):
    store.fail = "copy-before"
    with pytest.raises(TimeoutError):
        run(candidate, store)
    if case == "store_identity":
        marker = store.root / "store.json"
        data = json.loads(marker.read_bytes())
        data["allocation"] = "a" * 32
        marker.write_text(json.dumps(data))
    elif case == "journal":
        path = next((store.root / "journals").iterdir())
        data = json.loads(path.read_bytes())
        data["plan"]["source"] = "b" * 40
        path.write_text(json.dumps(data))
    elif case == "private_root":
        store.root.chmod(0o755)
    else:
        (store.root / "references/app-1.2.3.json").symlink_to(tmp_path / "unrelated")
    with pytest.raises((ValueError, OSError)):
        run(candidate, store)


def test_registry_like_transport_and_insufficient_capacity_are_refused(
    candidate, store, monkeypatch
):
    store.mode = "registry"
    with pytest.raises(ValueError, match="production transports"):
        run(candidate, store)
    assert not store.copies
    store.mode = "local-rehearsal"
    monkeypatch.setattr(promotion.shutil, "disk_usage", lambda root: SimpleNamespace(free=0))
    with pytest.raises(ValueError, match="capacity"):
        run(candidate, store)
    assert not store.copies and not store.bindings


def test_concurrent_rehearsal_is_refused(candidate, store):
    with store.locked(), pytest.raises(ValueError, match="store lock"):
        run(candidate, FaultStore(store.root))
    assert not store.copies


def test_local_store_refuses_symlink_root_and_existing_path(tmp_path):
    root = tmp_path / "store"
    promotion.LocalStore.create(root)
    link = tmp_path / "linked"
    link.symlink_to(root)
    with pytest.raises(ValueError):
        promotion.LocalStore(link)
    with pytest.raises(FileExistsError):
        promotion.LocalStore.create(root)


@pytest.mark.parametrize("version", ["latest", "v1.2.3", "01.2.3", "../1.2.3", "1.2.3-rc1"])
def test_only_exact_candidate_version_names_are_accepted(candidate, store, version):
    with pytest.raises(ValueError):
        run(candidate, store, version=version)
    assert not store.copies
