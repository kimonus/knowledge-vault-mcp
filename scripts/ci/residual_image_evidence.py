"""Read retained OCI layers without extraction; report narrow residual package evidence.

This is static byte evidence, not proof of exploitability or runtime unreachability.
Run only against an already fully verified, locally retained native OCI layout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path

INTEREST = re.compile(
    r"(?:sqlite|minizip|pyminizip|libxml2|libpq|(?:^|/)pg_dump$|(?:^|/)psql$|var/lib/dpkg/status$)"
)
TOKENS = (
    b"zipOpenNewFileInZip4_64",
    b"xmlParseInternalSubset",
    b"xmlParseMemory",
    b"xmlReadMemory",
    b"sqlite3_prepare",
    b"libxml2.so",
    b"libsqlite3.so",
)


def inspect(layout: Path, child: str) -> dict:
    def blob(digest: str) -> Path:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("invalid digest")
        return layout / "blobs" / "sha256" / digest[7:]

    manifest_raw = blob(child).read_bytes()
    if "sha256:" + hashlib.sha256(manifest_raw).hexdigest() != child:
        raise ValueError("child digest differs")
    manifest = json.loads(manifest_raw)
    files = {}
    for descriptor in manifest["layers"]:
        additions = {}
        with tarfile.open(blob(descriptor["digest"]), mode="r|*") as archive:
            for entry in archive:
                path = entry.name.removeprefix("./").lstrip("/")
                parent, _, name = path.rpartition("/")
                if name.startswith(".wh."):
                    removed = (parent + "/" if parent else "") + name[4:]
                    for existing in list(files):
                        if (
                            existing == removed
                            or existing.startswith(removed + "/")
                            or (
                                name == ".wh..wh..opq"
                                and (not parent or existing.startswith(parent + "/"))
                            )
                        ):
                            del files[existing]
                    continue
                if not INTEREST.search(path):
                    continue
                if not entry.isfile():
                    additions[path] = {
                        "kind": "link" if entry.issym() or entry.islnk() else "other",
                        "target": entry.linkname,
                    }
                    continue
                if entry.size > 64 * 1024**2:
                    raise ValueError("selected evidence file too large")
                stream = archive.extractfile(entry)
                if stream is None:
                    raise ValueError("file stream missing")
                raw = stream.read()
                record = {
                    "kind": "file",
                    "size": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "layer": descriptor["digest"],
                    "byte_tokens": [token.decode() for token in TOKENS if token in raw],
                }
                if path == "var/lib/dpkg/status":
                    record["packages"] = [
                        paragraph
                        for paragraph in raw.decode().split("\n\n")
                        if re.search(
                            r"^Package: (?:libsqlite3-0|libxml2|zlib1g|libminizip.*)$",
                            paragraph,
                            re.M,
                        )
                    ]
                additions[path] = record
        files.update(additions)
    return {
        "child_digest": child,
        "config_digest": manifest["config"]["digest"],
        "static_only": True,
        "files": files,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout", type=Path)
    parser.add_argument("child")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(inspect(args.layout, args.child), stream, sort_keys=True, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
