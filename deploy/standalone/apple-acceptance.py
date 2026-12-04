#!/usr/bin/env python3
"""Create or verify an offline physical-Mac acceptance evidence packet.

This verifies receipt completeness and bytes, never the truth of observations. An
independent reviewer must assess the source, execution and physical environment.
It never starts an engine, downloads a model or accesses a Mac automatically.
"""

import argparse
import hashlib
import json
import re
import stat
from pathlib import Path

GATES = (
    "native-host-and-vm",
    "engine-binding-and-store",
    "private-transfer-and-uid-gid",
    "trusted-model-and-read-only-mounts",
    "guest-kernel-security",
    "guest-network-denial",
    "host-forwarding-and-interface-denial",
    "separate-lan-peer-denial",
    "authenticated-tls-mcp",
    "concurrent-first-use-and-search",
    "token-rotation-and-interruptions",
    "acknowledged-write-upgrade-and-rollback",
    "encrypted-backup-restore-and-retention",
    "vm-stop-start-reconnect",
    "interrupted-lifecycle-recovery",
    "owned-host-and-guest-cleanup",
)
ENVIRONMENT = (
    "macos_version",
    "hardware_model",
    "physical_personal_host",
    "native_process_arm64",
    "client_version",
    "server_version",
    "vm_provider",
    "translation_disabled",
    "vm_cpus",
    "vm_memory_bytes",
    "free_disk_bytes",
    "image_digests",
    "model_manifest_sha256",
    "compose_version",
    "host_uid",
    "host_gid",
    "guest_uid",
    "guest_gid",
)
SHA = re.compile(r"[0-9a-f]{40}")
HEX = re.compile(r"[0-9a-f]{64}")


def plan(source, engine, identity):
    if not SHA.fullmatch(source) or not HEX.fullmatch(identity):
        raise ValueError("pin exact source and preflight identity")
    if engine not in {"docker-desktop", "podman-machine"}:
        raise ValueError("unknown adapter")
    return {
        "schema_version": 1,
        "source_commit": source,
        "adapter": engine,
        "binding_sha256": identity,
        "environment": dict.fromkeys(ENVIRONMENT),
        "gates": {gate: {"status": "NOT RUN", "artifact": None, "sha256": None} for gate in GATES},
        "runtime_acceptance": "PENDING INDEPENDENT REVIEW",
    }


def verify(document, root):
    expected = plan(document["source_commit"], document["adapter"], document["binding_sha256"])
    if (
        set(document) != set(expected)
        or document["schema_version"] != 1
        or document["runtime_acceptance"] != "PENDING INDEPENDENT REVIEW"
    ):
        raise ValueError("unexpected acceptance record")
    environment = document["environment"]
    if set(environment) != set(ENVIRONMENT) or any(value is None for value in environment.values()):
        raise ValueError("incomplete physical environment")
    for key in ("physical_personal_host", "native_process_arm64", "translation_disabled"):
        if environment[key] is not True:
            raise ValueError("physical native personal Mac evidence required")
    for key in ("vm_cpus", "vm_memory_bytes", "free_disk_bytes", "host_uid", "guest_uid"):
        if type(environment[key]) is not int or environment[key] <= 0:
            raise ValueError("positive numeric environment measurements required")
    for key in ("host_gid", "guest_gid"):
        if type(environment[key]) is not int or environment[key] < 0:
            raise ValueError("numeric group identity required")
    if (
        not isinstance(environment["image_digests"], dict)
        or set(environment["image_digests"]) != {"app", "backup", "database", "gateway"}
        or not all(
            isinstance(value, str) and re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", value)
            for value in environment["image_digests"].values()
        )
    ):
        raise ValueError("pin every exact image digest")
    if not HEX.fullmatch(environment["model_manifest_sha256"]):
        raise ValueError("trusted model digest required")
    if set(document["gates"]) != set(GATES):
        raise ValueError("missing or unknown gate")
    for receipt in document["gates"].values():
        if (
            set(receipt) != {"status", "artifact", "sha256"}
            or receipt["status"] != "PASSED"
            or not isinstance(receipt["artifact"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", receipt["artifact"])
            or not isinstance(receipt["sha256"], str)
            or not HEX.fullmatch(receipt["sha256"])
        ):
            raise ValueError("missing, skipped or failed gate")
        path = root / receipt["artifact"]
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
            raise ValueError("receipt must be a bounded regular file")
        if hashlib.sha256(path.read_bytes()).hexdigest() != receipt["sha256"]:
            raise ValueError("receipt checksum mismatch")
    return {
        "integrity": "VERIFIED",
        "gate_count": len(GATES),
        "runtime_acceptance": "PENDING INDEPENDENT REVIEW",
        "observations_authenticated": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("plan")
    create.add_argument("source")
    create.add_argument("engine", choices=["docker-desktop", "podman-machine"])
    create.add_argument("identity")
    check = commands.add_parser("verify")
    check.add_argument("packet", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "plan":
            result = plan(args.source, args.engine, args.identity)
        else:
            if args.packet.is_symlink() or args.packet.stat().st_size > 131072:
                raise ValueError("invalid packet")
            result = verify(json.loads(args.packet.read_bytes()), args.packet.parent)
        print(json.dumps(result, indent=2, sort_keys=True))
    except Exception as exc:
        parser.exit(1, f"Apple acceptance packet refused ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
