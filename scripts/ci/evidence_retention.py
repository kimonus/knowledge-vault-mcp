"""Inventory retained local evidence without copying or changing the evidence.

An inventory establishes byte identity and accessibility, not a second disk backup or
publisher authenticity. Keep it in reviewed source control, outside the inventoried root.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
from pathlib import Path

MAX_FILES = 100_000
MAX_TOTAL_BYTES = 128 * 1024**3


def inventory(root: Path) -> dict:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("evidence root must be a real directory")
    files = {}
    total = 0
    for directory, directories, names in os.walk(root, followlinks=False):
        for name in sorted([*directories, *names]):
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("evidence must contain only regular files and directories")
            if len(files) >= MAX_FILES or total + info.st_size > MAX_TOTAL_BYTES:
                raise ValueError("evidence inventory bounds exceeded")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise ValueError("evidence file changed type")
                digest = hashlib.sha256()
                size = 0
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if total + size > MAX_TOTAL_BYTES:
                        raise ValueError("evidence inventory bounds exceeded")
                    digest.update(chunk)
                after = os.fstat(stream.fileno())
            if (
                before.st_ino != info.st_ino
                or before.st_dev != info.st_dev
                or size != before.st_size
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or path.lstat() != after
            ):
                raise ValueError("evidence changed during inventory")
            total += size
            files[path.relative_to(root).as_posix()] = {
                "sha256": digest.hexdigest(),
                "size": size,
            }
    if not files:
        raise ValueError("empty evidence inventory")
    return {"schema_version": 1, "files": files, "total_bytes": total}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("seal", "verify"))
    parser.add_argument("root", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        if args.manifest.resolve().is_relative_to(args.root.resolve()):
            raise ValueError("inventory must be outside evidence root")
        actual = inventory(args.root)
        if args.command == "seal":
            with args.manifest.open("x", encoding="utf-8") as output:
                json.dump(actual, output, sort_keys=True, indent=2)
                output.write("\n")
        elif actual != json.loads(args.manifest.read_text(encoding="utf-8")):
            raise ValueError("retained evidence differs from inventory")
        print(
            json.dumps(
                {
                    "status": "VERIFIED",
                    "files": len(actual["files"]),
                    "bytes": actual["total_bytes"],
                    "second_disk_backup": False,
                }
            )
        )
    except (OSError, ValueError) as exc:
        parser.exit(1, f"evidence retention refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
