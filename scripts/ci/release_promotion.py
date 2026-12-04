"""Rehearse exact-byte promotion into a private local content-addressed store.

There is deliberately no registry/network backend or production mode. Rehearsal verifies the
candidate's bytes; it does not authenticate a builder, source, tag, workflow or risk decision.
Caller-owned input/store ancestors must be trusted and inputs must remain quiescent.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path

from scripts.ci import oci_index, release_manifest

VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\Z")
KINDS = ("app", "backup", "assets")


def private_directory(path: Path) -> Path:
    path = path.absolute()
    info = path.lstat()
    if (
        path.resolve() != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("store directory must be private, owned and link-free")
    return path


def private_file(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or info.st_nlink != 1
    ):
        raise ValueError("store file must be private, owned and unlinked")


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_json(path: Path, document: dict, *, replace: bool = False) -> None:
    if path.exists() or path.is_symlink():
        private_file(path)
        if not replace:
            raise FileExistsError("immutable store record already exists")
    raw = release_manifest.canonical(document)
    descriptor, temporary = tempfile.mkstemp(prefix=".incoming-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # A store-wide lock excludes cooperating writers. The private store is operator trusted.
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path: Path) -> dict:
    private_file(path)
    value = oci_index._parse_json(oci_index._read_regular(str(path), release_manifest.MAX_BYTES))
    if not isinstance(value, dict):
        raise ValueError("invalid store record")
    return value


class LocalStore:
    """Only a local rehearsal store, never a transport to a registry or shared deployment."""

    mode = "local-rehearsal"

    @classmethod
    def create(cls, path: Path) -> LocalStore:
        path = path.absolute()
        if path.parent.resolve() != path.parent:
            raise ValueError("local store parent must be link-free")
        path.mkdir(mode=0o700)
        for name in ("blobs", "references", "journals"):
            (path / name).mkdir(mode=0o700)
        atomic_json(path / "store.json", {"schema_version": 1, "allocation": uuid.uuid4().hex})
        sync_directory(path)
        sync_directory(path.parent)
        return cls(path)

    def __init__(self, path: Path):
        self.root = private_directory(path)
        self.identity = self._identity()

    def _identity(self) -> str:
        root = private_directory(self.root)
        for name in ("blobs", "references", "journals"):
            private_directory(root / name)
        marker = read_json(root / "store.json")
        if (
            set(marker) != {"schema_version", "allocation"}
            or type(marker["schema_version"]) is not int
            or marker["schema_version"] != 1
            or not isinstance(marker["allocation"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", marker["allocation"])
        ):
            raise ValueError("invalid local store allocation")
        info = root.stat()
        return hashlib.sha256(
            release_manifest.canonical(
                {
                    "allocation": marker["allocation"],
                    "device": info.st_dev,
                    "inode": info.st_ino,
                    "owner": info.st_uid,
                    "path": str(root),
                }
            )
        ).hexdigest()

    def fence(self) -> None:
        if self._identity() != self.identity:
            raise ValueError("local promotion store identity changed")

    @contextlib.contextmanager
    def locked(self):
        self.fence()
        path = self.root / "promotion.lock"
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            private_file(path)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("another local promotion holds the store lock") from None
            self.fence()
            yield
        finally:
            os.close(descriptor)

    def has_blob(self, digest: str, size: int) -> bool:
        self.fence()
        if type(size) is not int or not 0 <= size <= release_manifest.MAX_BLOB_BYTES:
            raise ValueError("invalid local object size")
        path = self.root / "blobs" / oci_index._digest(digest)[7:]
        if not path.exists() and not path.is_symlink():
            return False
        private_file(path)
        actual = release_manifest.Inventory().record(path)
        if actual != {"digest": digest, "size": size}:
            raise ValueError("existing local object conflicts with its digest")
        return True

    def put_blob(self, digest: str, size: int, source: Path) -> None:
        if self.has_blob(digest, size):
            return
        descriptor, temporary = tempfile.mkstemp(prefix=".incoming-", dir=self.root / "blobs")
        try:
            with os.fdopen(descriptor, "wb") as output:
                input_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(input_fd, "rb") as incoming:
                    self._copy(incoming, output, digest, size)
                output.flush()
                os.fsync(output.fileno())
            self.fence()
            destination = self.root / "blobs" / digest[7:]
            if self.has_blob(digest, size):
                return
            os.replace(temporary, destination)
            sync_directory(destination.parent)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    @staticmethod
    def _copy(incoming, output, digest, size):
        info = os.fstat(incoming.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            raise ValueError("source object size or type differs")
        hashed, copied = hashlib.sha256(), 0
        while chunk := incoming.read(1024 * 1024):
            copied += len(chunk)
            if copied > size:
                raise ValueError("source object exceeds its declared size")
            hashed.update(chunk)
            output.write(chunk)
        if copied != size or "sha256:" + hashed.hexdigest() != digest:
            raise ValueError("source object changed during promotion")

    def reference(self, kind: str, version: str) -> str | None:
        self.fence()
        if kind not in KINDS or not VERSION.fullmatch(version):
            raise ValueError("invalid local reference")
        path = self.root / "references" / f"{kind}-{version}.json"
        if not path.exists() and not path.is_symlink():
            return None
        record = read_json(path)
        if set(record) != {"digest"}:
            raise ValueError("invalid local immutable reference")
        return oci_index._digest(record["digest"])

    def bind(self, kind: str, version: str, digest: str) -> None:
        digest = oci_index._digest(digest)
        current = self.reference(kind, version)
        if current == digest:
            return
        if current is not None:
            raise ValueError("different immutable version already exists")
        atomic_json(self.root / "references" / f"{kind}-{version}.json", {"digest": digest})


def inventory(manifest: dict, path: Path, app: Path, backup: Path, assets: Path) -> dict:
    """Reachable OCI objects and inventoried assets only; no extra layout objects are copied."""
    objects = {}

    def add(digest: str, size: int, source: Path) -> None:
        digest = oci_index._digest(digest)
        if type(size) is not int or not 0 <= size <= release_manifest.MAX_BLOB_BYTES:
            raise ValueError("invalid local object size")
        if digest in objects and objects[digest]["size"] != size:
            raise ValueError("inconsistent object size")
        objects[digest] = {"size": size, "source": source}
        if len(objects) > 2 * release_manifest.oci_archive.MAX_MEMBERS:
            raise ValueError("too many promotion objects")

    for kind, layout in (("app", app), ("backup", backup)):
        index = manifest["images"][kind]["index"]
        blobs = layout / "blobs/sha256"
        add(index["digest"], index["size"], blobs / index["digest"][7:])
        raw = oci_index._read_regular(str(blobs / index["digest"][7:]), release_manifest.MAX_BYTES)
        if len(raw) != index["size"] or oci_index._sha256(raw) != index["digest"]:
            raise ValueError("candidate index changed during inventory")
        data = oci_index._parse_json(raw)
        for descriptor in data["manifests"]:
            source = blobs / descriptor["digest"][7:]
            add(descriptor["digest"], descriptor["size"], source)
            raw = oci_index._read_regular(str(source), oci_index.MAX_MANIFEST_BYTES)
            if len(raw) != descriptor["size"] or oci_index._sha256(raw) != descriptor["digest"]:
                raise ValueError("child manifest changed during inventory")
            child = oci_index._parse_json(raw)
            for blob in [child["config"], *child["layers"]]:
                add(blob["digest"], blob["size"], blobs / blob["digest"][7:])
    for name, descriptor in manifest["artifacts"].items():
        add(descriptor["digest"], descriptor["size"], assets / name)
    raw = oci_index._read_regular(str(path), release_manifest.MAX_BYTES)
    if raw != release_manifest.canonical(manifest):
        raise ValueError("candidate manifest changed during inventory")
    add(oci_index._sha256(raw), len(raw), path)
    if sum(value["size"] for value in objects.values()) > release_manifest.MAX_TOTAL_BYTES:
        raise ValueError("promotion total byte limit exceeded")
    return objects


def rehearse(
    source: str,
    app: Path,
    backup: Path,
    assets: Path,
    manifest_path: Path,
    expected_digest: str,
    version: str,
    store: LocalStore,
) -> dict:
    if store.mode != "local-rehearsal":
        raise ValueError("production transports require unimplemented authenticated release gates")
    if not VERSION.fullmatch(version):
        raise ValueError("an exact numeric version is required")
    manifest = release_manifest.verify(manifest_path, expected_digest, source, app, backup, assets)
    objects = inventory(manifest, manifest_path, app, backup, assets)
    references = {kind: manifest["images"][kind]["index"]["digest"] for kind in ("app", "backup")}
    references["assets"] = oci_index._digest(expected_digest)
    plan = {
        "source": source,
        "manifest_digest": expected_digest,
        "version": version,
        "store_identity": store.identity,
        "references": references,
    }
    identifier = hashlib.sha256(release_manifest.canonical(plan)).hexdigest()
    result = {
        "status": "complete",
        "mode": "local-rehearsal",
        "plan": plan,
        "object_count": len(objects),
        "source_authenticated": False,
        "production_authorized": False,
        "registry_contacted": False,
    }
    with store.locked():
        # Check every destination before copying anything. Never overwrite an immutable version.
        for kind, digest in references.items():
            current = store.reference(kind, version)
            if current is not None and current != digest:
                raise ValueError("different immutable version already exists")
        missing = {
            digest: item
            for digest, item in objects.items()
            if not store.has_blob(digest, item["size"])
        }
        if (
            shutil.disk_usage(store.root).free
            < sum(item["size"] for item in missing.values()) + 16 * 1024**2
        ):
            raise ValueError("insufficient private local-store capacity")
        journal_path = store.root / "journals" / (identifier + ".json")
        record = {"schema_version": 1, "plan": plan, "state": "prepared", "operation": None}
        if journal_path.exists() or journal_path.is_symlink():
            previous = read_json(journal_path)
            if (
                set(previous) != set(record)
                or type(previous["schema_version"]) is not int
                or previous["schema_version"] != 1
                or previous["plan"] != plan
                or previous["state"]
                not in {"prepared", "copying", "binding", "interrupted", "complete"}
            ):
                raise ValueError("journal identity or state differs")
            if (
                previous["state"] == "complete"
                and not missing
                and all(store.reference(k, version) == d for k, d in references.items())
            ):
                return result

        def save(state, operation):
            store.fence()
            record.update(state=state, operation=operation)
            atomic_json(journal_path, record, replace=True)

        save("prepared", None)
        try:
            for digest, item in sorted(missing.items()):
                save("copying", {"digest": digest, "size": item["size"]})
                store.put_blob(digest, item["size"], item["source"])
                if not store.has_blob(digest, item["size"]):
                    raise ValueError("copied object missing during readback")
            # The assets reference is the final completion link, after both image references.
            for kind in KINDS:
                save("binding", {"kind": kind, "version": version, "digest": references[kind]})
                store.bind(kind, version, references[kind])
                if store.reference(kind, version) != references[kind]:
                    raise ValueError("immutable reference readback differs")
            save("complete", None)
        except Exception:
            save("interrupted", record["operation"])
            raise
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-store")
    create.add_argument("store", type=Path)
    run = commands.add_parser("rehearse")
    run.add_argument("source")
    for name in ("app", "backup", "assets", "manifest", "store"):
        run.add_argument(name, type=Path)
    run.add_argument("--expected-digest", required=True)
    run.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        if args.command == "create-store":
            LocalStore.create(args.store)
            return
        print(
            json.dumps(
                rehearse(
                    args.source,
                    args.app,
                    args.backup,
                    args.assets,
                    args.manifest,
                    args.expected_digest,
                    args.version,
                    LocalStore(args.store),
                ),
                sort_keys=True,
            )
        )
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        parser.exit(1, f"local promotion rehearsal refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
