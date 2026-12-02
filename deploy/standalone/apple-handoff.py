"""Non-root, bounded stdin credential handoff for a fresh fixture-owned volume.

Image directories are assigned their numeric owner at build time. Runtime never chowns,
changes host permissions, opens a network connection or prints transferred contents.
"""

import hashlib
import json
import os
import platform
import re
import stat
import sys
from pathlib import Path

FILES = {
    10001: {"database-url", "token-pepper", "bootstrap-tokens"},
    999: {"postgres-password"},
    101: {"tls-cert.pem", "tls-key.pem"},
}
LIMIT = 1024 * 1024


def kernel_security(status):
    """Require actual Linux kernel restrictions before consuming secret input."""
    values = {}
    for line in status.splitlines():
        key, separator, value = line.partition(":")
        if separator and key in {"Seccomp", "NoNewPrivs", "CapEff"}:
            if key in values:
                raise ValueError("ambiguous helper kernel security")
            values[key] = value.strip()
    if (
        values.get("Seccomp") != "2"
        or values.get("NoNewPrivs") != "1"
        or not re.fullmatch(r"0+", values.get("CapEff", ""))
    ):
        raise ValueError("helper kernel restrictions were not established")


def handoff(root, request, identity):
    if identity not in FILES or os.getuid() != identity or os.getgid() != identity:
        raise ValueError("unexpected numeric handoff identity")
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != identity
        or info.st_gid != identity
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("handoff directory does not have its pre-owned private identity")
    if (
        set(request) != {"allocation", "files"}
        or not re.fullmatch(r"[0-9a-f]{32}", request["allocation"])
        or set(request["files"]) != FILES[identity]
        or any(not isinstance(value, str) for value in request["files"].values())
    ):
        raise ValueError("unexpected handoff payload")
    digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    if len(json.dumps(request).encode()) > LIMIT:
        raise ValueError("handoff exceeds limit")
    marker = root / ".kv-allocation.json"
    expected = {"allocation": request["allocation"], "uid": identity, "payload_sha256": digest}
    if list(root.iterdir()):
        # Replay reads and verifies the entire completed generation; no overwrite or repair.
        metadata = marker.lstat()
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != identity
            or metadata.st_gid != identity
            or metadata.st_nlink != 1
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or json.loads(marker.read_bytes()) != expected
        ):
            raise ValueError("handoff volume is populated or incomplete")
        if {path.name for path in root.iterdir()} != FILES[identity] | {marker.name}:
            raise ValueError("unexpected handoff files")
        for name, value in request["files"].items():
            path = root / name
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != identity
                or info.st_gid != identity
                or stat.S_IMODE(info.st_mode) != 0o600
                or path.read_bytes() != value.encode()
            ):
                raise ValueError("handoff file changed")
    else:
        for name, value in request["files"].items():
            with (root / name).open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(value.encode())
                output.flush()
                os.fsync(output.fileno())
        with marker.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(json.dumps(expected, sort_keys=True).encode())
            output.flush()
            os.fsync(output.fileno())
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return {
        "allocation": expected["allocation"],
        "uid": identity,
        "files": len(FILES[identity]),
        "private": True,
    }


def main():
    try:
        if platform.system() != "Linux" or not os.statvfs("/").f_flag & os.ST_RDONLY:
            raise ValueError("read-only Linux helper root filesystem required")
        kernel_security(Path("/proc/self/status").read_text())
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("handoff exceeds limit")
        identity = os.getuid()
        result = handoff(Path(f"/handoff/{identity}"), json.loads(raw), identity)
        print(json.dumps(result, sort_keys=True))
    except Exception:
        print("Private handoff refused", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
