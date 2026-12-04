import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from scripts.ci.residual_image_evidence import inspect


@pytest.mark.parametrize("opaque_parent", ["lib/", ""])
def test_whiteout_and_opaque_directory_preserve_same_layer_additions(
    tmp_path: Path, opaque_parent: str
) -> None:
    blobs = tmp_path / "blobs" / "sha256"
    blobs.mkdir(parents=True)

    def blob(raw: bytes) -> str:
        digest = hashlib.sha256(raw).hexdigest()
        (blobs / digest).write_bytes(raw)
        return "sha256:" + digest

    layers = []
    for entries in (
        {"sqlite-old": b"old", "lib/sqlite-stale": b"stale"},
        {
            "lib/sqlite-new": b"fresh",
            ".wh.sqlite-old": b"",
            opaque_parent + ".wh..wh..opq": b"",
        },
    ):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w") as archive:
            for name, data in entries.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        layers.append({"digest": blob(output.getvalue())})
    child = blob(json.dumps({"layers": layers, "config": {"digest": "config"}}).encode())
    evidence = inspect(tmp_path, child)
    assert set(evidence["files"]) == {"lib/sqlite-new"}
    assert evidence["files"]["lib/sqlite-new"]["sha256"] == hashlib.sha256(b"fresh").hexdigest()
    (blobs / child[7:]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="child digest"):
        inspect(tmp_path, child)
