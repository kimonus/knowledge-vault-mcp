"""Exact-byte OCI Distribution transport. Digest publication only; never overwrite tags.

No CLI invokes this transport directly. The publisher must validate signed authorization,
candidate bytes, authenticated source/context, and residual decisions before constructing it.
Remote errors are sanitized so credentials and registry response bodies never reach logs.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import os
import re
import stat
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from scripts.ci import oci_index, release_manifest

REPOSITORY = re.compile(r"kimonus/knowledge-vault-mcp(?:-backup|-dashboard)?\Z")
HOST = "ghcr.io"
BLOCK = 1024 * 1024


class RegistryError(ValueError):
    """Registry transport, integrity, or immutable conflict failure."""


class Registry:
    """HTTPS-only fixed-host bearer transport; no redirects, shell, proxies, or token discovery."""

    def __init__(self, repository: str, bearer: str, *, _connection=None):
        if (
            not REPOSITORY.fullmatch(repository)
            or not bearer
            or any(ord(char) < 33 or ord(char) > 126 for char in bearer)
        ):
            raise RegistryError("unapproved registry repository or missing credential")
        self.repository = repository
        self.bearer = bearer
        self.connection = _connection or (lambda: http.client.HTTPSConnection(HOST, timeout=60))

    @classmethod
    def authenticated(cls, repository: str, username: str, token: str):
        if (
            not REPOSITORY.fullmatch(repository)
            or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", username)
            or not token
            or any(ord(char) < 33 or ord(char) > 126 for char in token)
        ):
            raise RegistryError("unapproved registry authentication inputs")
        connection = http.client.HTTPSConnection(HOST, timeout=30)
        try:
            credential = base64.b64encode((username + ":" + token).encode()).decode()
            query = urlencode({"service": HOST, "scope": "repository:" + repository + ":pull,push"})
            connection.request(
                "GET",
                "/token?" + query,
                headers={"Authorization": "Basic " + credential, "User-Agent": "kv-release-v1"},
            )
            response = connection.getresponse()
            raw = response.read(release_manifest.MAX_BYTES + 1)
            if response.status != 200 or len(raw) > release_manifest.MAX_BYTES:
                raise RegistryError("registry scoped authentication refused")
            document = oci_index._parse_json(raw)
            return cls(repository, document.get("token", ""))
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as exc:
            raise RegistryError("registry scoped authentication unavailable") from exc
        finally:
            connection.close()

    def request(self, method, path, *, body=None, headers=None, expected=(200,), size=None):
        if not path.startswith("/v2/" + self.repository + "/") or "#" in path:
            raise RegistryError("registry resource escaped destination repository")
        connection = self.connection()
        values = {"Authorization": "Bearer " + self.bearer, "User-Agent": "kv-release-v1"}
        values.update(headers or {})
        try:
            connection.request(method, path, body=body, headers=values)
            response = connection.getresponse()
            if response.status in {302, 307} and method == "GET" and size is not None:
                # GHCR blob downloads use signed CDN URLs. Never forward the registry bearer.
                location = response.getheader("Location", "")
                parsed = urlsplit(location)
                host = parsed.hostname or ""
                if (
                    parsed.scheme != "https"
                    or parsed.username
                    or parsed.password
                    or parsed.port not in {None, 443}
                    or parsed.fragment
                    or not (
                        host.endswith(".githubusercontent.com")
                        or host.endswith(".blob.core.windows.net")
                    )
                ):
                    raise RegistryError("registry readback redirect refused")
                connection.close()
                connection = http.client.HTTPSConnection(host, timeout=60)
                connection.request(
                    "GET",
                    parsed.path + ("?" + parsed.query if parsed.query else ""),
                    headers={"User-Agent": "kv-release-v1"},
                )
                response = connection.getresponse()
            if response.status not in expected:
                raise RegistryError("registry operation refused")
            if size is not None:
                digest, count = hashlib.sha256(), 0
                while chunk := response.read(BLOCK):
                    count += len(chunk)
                    if count > size:
                        raise RegistryError("registry object exceeds expected size")
                    digest.update(chunk)
                if count != size:
                    raise RegistryError("registry object size differs")
                data = "sha256:" + digest.hexdigest()
            else:
                data = response.read(release_manifest.MAX_BYTES + 1)
                if len(data) > release_manifest.MAX_BYTES:
                    raise RegistryError("registry response exceeds bound")
            return response.status, dict(response.getheaders()), data
        except (OSError, http.client.HTTPException) as exc:
            raise RegistryError("registry connection unavailable or interrupted") from exc
        finally:
            connection.close()

    def resource(self, kind, digest):
        return "/v2/" + self.repository + "/" + kind + "/" + oci_index._digest(digest)

    def verify(self, kind: str, digest: str, size: int) -> bool:
        if kind not in {"blobs", "manifests"} or type(size) is not int or size < 0:
            raise RegistryError("invalid registry object")
        path = self.resource(kind, digest)
        accept = {"Accept": oci_index.INDEX + ", " + oci_index.MANIFEST}
        status, _, _ = self.request("HEAD", path, headers=accept, expected=(200, 404))
        if status == 404:
            return False
        _, _, actual = self.request(
            "GET", path, headers={"Accept": oci_index.INDEX + ", " + oci_index.MANIFEST}, size=size
        )
        if actual != digest:
            raise RegistryError("immutable registry object readback differs")
        return True

    def put(self, kind: str, digest: str, size: int, path: Path, media_type: str) -> None:
        if self.verify(kind, digest, size):
            return
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_size != size
                or size > release_manifest.MAX_BLOB_BYTES
            ):
                raise RegistryError("unsafe candidate object")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                if "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise RegistryError("candidate object changed before upload")
                stream.seek(0)
                target = self.resource(kind, digest)
                expected = (201,)
                if kind == "blobs":
                    _, headers, _ = self.request(
                        "POST",
                        "/v2/" + self.repository + "/blobs/uploads/",
                        headers={"Content-Length": "0"},
                        expected=(202,),
                    )
                    location = next((v for k, v in headers.items() if k.lower() == "location"), "")
                    parsed = urlsplit(location)
                    prefixes = (
                        "/v2/" + self.repository + "/blobs/uploads/",
                        "/v2/" + self.repository + "/blobs/upload/",
                    )
                    prefix = next(
                        (value for value in prefixes if parsed.path.startswith(value)), ""
                    )
                    if (
                        parsed.scheme not in {"", "https"}
                        or parsed.netloc not in {"", HOST}
                        or parsed.fragment
                        or not prefix
                        or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", parsed.path[len(prefix) :])
                    ):
                        raise RegistryError("registry upload redirect refused")
                    query = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=16)
                    if any(key == "digest" for key, _ in query):
                        raise RegistryError("registry upload digest injection refused")
                    target = parsed.path + "?" + urlencode([*query, ("digest", digest)])
                elif media_type not in {oci_index.INDEX, oci_index.MANIFEST}:
                    raise RegistryError("unapproved manifest media type")
                self.request(
                    "PUT",
                    target,
                    body=stream,
                    headers={"Content-Type": media_type, "Content-Length": str(size)},
                    expected=expected,
                )
            after = os.fstat(descriptor)
            if any(
                getattr(before, field) != getattr(after, field)
                for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            ):
                raise RegistryError("candidate object changed during upload")
        finally:
            os.close(descriptor)
        if not self.verify(kind, digest, size):
            raise RegistryError("registry did not retain uploaded exact bytes")


def copy(layout: Path, image: dict, registry: Registry, intent) -> None:
    """Publish reachable original blobs, child manifests and final index in dependency order.

    Durable intent is required before each operation. Repeating verifies remote bytes and
    reuses identical effects. No mutable tag race exists: all writes address content digests.
    """
    blobs = layout / "blobs/sha256"
    root = image["index"]
    index = oci_index._parse_json(
        oci_index._read_regular(str(blobs / root["digest"][7:]), release_manifest.MAX_BYTES)
    )
    for descriptor in index["manifests"]:
        child = oci_index._parse_json(
            oci_index._read_regular(
                str(blobs / descriptor["digest"][7:]), oci_index.MAX_MANIFEST_BYTES
            )
        )
        for item in [child["config"], *child["layers"]]:
            intent("blob", registry.repository, item["digest"])
            registry.put(
                "blobs",
                item["digest"],
                item["size"],
                blobs / item["digest"][7:],
                "application/octet-stream",
            )
        intent("manifest", registry.repository, descriptor["digest"])
        registry.put(
            "manifests",
            descriptor["digest"],
            descriptor["size"],
            blobs / descriptor["digest"][7:],
            oci_index.MANIFEST,
        )
    intent("index", registry.repository, root["digest"])
    registry.put(
        "manifests", root["digest"], root["size"], blobs / root["digest"][7:], oci_index.INDEX
    )
