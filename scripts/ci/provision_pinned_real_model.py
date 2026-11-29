"""One authorized CI provisioning step; inference never performs model downloads."""

import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

from knowledge_vault.embeddings.manifest import verify_model_manifest

MODEL_ID = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
MANIFEST_SHA256 = "fdfb71fba7bd2875811574e86e5a1ae0797db55816dbca1f6a9a8f6f3ce9c9cd"
MAX_FILE_BYTES = 512 * 1024 * 1024


def provision(root: Path, trusted_manifest: Path, *, open_url=urlopen) -> dict:
    # The repository copy has a transport newline; the original exact manifest
    # bytes, independently checked before authorization, have no trailing newline.
    raw = trusted_manifest.read_bytes().removesuffix(b"\n")
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise RuntimeError("Trusted manifest identity changed")
    document = json.loads(raw)
    if document["model_id"] != MODEL_ID or document["revision"] != REVISION:
        raise RuntimeError("Pinned model identity changed")
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    model = root / "model"
    model.mkdir(mode=0o755)
    manifest = root / "model.json"
    manifest.write_bytes(raw)
    for name, checksum in document["files"].items():
        target = model / name
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        url = f"https://huggingface.co/{MODEL_ID}/resolve/{REVISION}/{quote(name, safe='/')}"
        hashed = hashlib.sha256()
        count = 0
        with open_url(url, timeout=90) as response, target.open("xb") as output:
            while chunk := response.read(1024 * 1024):
                count += len(chunk)
                if count > MAX_FILE_BYTES:
                    raise RuntimeError("Pinned model file exceeds provisioning bound")
                hashed.update(chunk)
                output.write(chunk)
        if hashed.hexdigest() != checksum:
            raise RuntimeError("Pinned model file checksum differs")
    return verify_model_manifest(model, manifest, expected_digest=MANIFEST_SHA256)


if __name__ == "__main__":
    try:
        result = provision(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as exc:
        # Redirect URLs can contain signed provider parameters; never log errors.
        print(f"Pinned real model provisioning failed ({type(exc).__name__})")
        raise SystemExit(1) from None
    print("STANDALONE_REAL_MODEL_PROVISIONED " + json.dumps(result, sort_keys=True))
