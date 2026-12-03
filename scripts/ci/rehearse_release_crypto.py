"""Exercise actual pinned Cosign cryptography offline using a public test identity.

This never authenticates a Knowledge Vault release. The fixture identity and custom
trust root are deliberately unrelated to the production release trust policy.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "tests/fixtures/release-crypto"
IDENTITY = (
    "https://github.com/sigstore-conformance/extremely-dangerous-public-oidc-beacon/"
    ".github/workflows/extremely-dangerous-oidc-beacon.yml@refs/heads/main"
)
ISSUER = "https://token.actions.githubusercontent.com"


def rehearse(binary: Path, binary_digest: str, image: str, *, run=subprocess.run) -> dict:
    if (
        not re.fullmatch(r"[0-9a-f]{64}", binary_digest)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
        or binary.is_symlink()
        or not binary.is_file()
    ):
        raise ValueError("pin exact verifier bytes and existing sandbox image")
    with binary.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != binary_digest:
            raise ValueError("verifier differs from expected digest")
    with tempfile.TemporaryDirectory(prefix="kv-offline-crypto-") as temporary:
        root = Path(temporary)
        # These fixtures are public certificates/signatures and synthetic text, never keys.
        root.chmod(0o755)
        for name in ("artifact", "bundle.sigstore.json", "trusted_root.json"):
            (root / name).write_bytes((FIXTURES / name).read_bytes())
        (root / "modified").write_bytes((root / "artifact").read_bytes() + b"modified\n")
        document = json.loads((root / "bundle.sigstore.json").read_bytes())
        signature = bytearray(base64.b64decode(document["dsseEnvelope"]["signatures"][0]["sig"]))
        signature[-1] ^= 1
        document["dsseEnvelope"]["signatures"][0]["sig"] = base64.b64encode(signature).decode()
        (root / "modified-bundle.json").write_text(json.dumps(document))
        document["dsseEnvelope"]["signatures"] = []
        (root / "unsigned.json").write_text(json.dumps(document))
        trust = json.loads((root / "trusted_root.json").read_bytes())
        trust["certificateAuthorities"] = []
        (root / "wrong-root.json").write_text(json.dumps(trust))

        prefix = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=64",
            "--memory=256m",
            "--user=10001:10001",
            "--env=HOME=/tmp",
            "--mount",
            f"type=bind,src={binary.resolve()},dst=/cosign,readonly",
            "--mount",
            f"type=bind,src={root},dst=/fixture,readonly",
            "--entrypoint=/cosign",
            image,
        ]
        version = run([*prefix, "version", "--json"], capture_output=True, timeout=30, check=True)
        if json.loads(version.stdout).get("gitVersion") != "v3.1.3":
            raise ValueError("Cosign v3.1.3 is required")
        cases = {
            "valid_attestation": {},
            "modified_artifact": {"blob": "modified"},
            "modified_signature": {"bundle": "modified-bundle.json"},
            "unsigned": {"bundle": "unsigned.json"},
            "wrong_identity": {"identity": "https://example.invalid/wrong"},
            "wrong_issuer": {"issuer": "https://example.invalid/issuer"},
            "wrong_trust_root": {"trust": "wrong-root.json"},
            "production_identity_refused": {
                "identity": "https://github.com/kimonus/knowledge-vault-mcp/"
                ".github/workflows/release.yml@refs/tags/v0.0.0"
            },
        }
        receipts = {}
        for name, options in cases.items():
            result = run(
                [
                    *prefix,
                    "verify-blob-attestation",
                    "--bundle",
                    "/fixture/" + options.get("bundle", "bundle.sigstore.json"),
                    "--trusted-root",
                    "/fixture/" + options.get("trust", "trusted_root.json"),
                    "--certificate-identity",
                    options.get("identity", IDENTITY),
                    "--certificate-oidc-issuer",
                    options.get("issuer", ISSUER),
                    "--type=slsaprovenance1",
                    "/fixture/" + options.get("blob", "artifact"),
                ],
                capture_output=True,
                timeout=40,
                check=False,
            )
            expected_success = name == "valid_attestation"
            if (result.returncode == 0) != expected_success:
                raise ValueError("cryptographic control failed: " + name)
            receipts[name] = {"expected_success": expected_success, "exit_code": result.returncode}
        return {
            "status": "VERIFIED",
            "network": "none",
            "non_root": True,
            "cosign_sha256": binary_digest,
            "sandbox_image": image,
            "fixture_hashes": {
                name: hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest()
                for name in ("artifact", "bundle.sigstore.json", "trusted_root.json")
            },
            "controls": receipts,
            "production_identity_authenticated": False,
            "production_gate_cleared": False,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cosign", type=Path, required=True)
    parser.add_argument("--cosign-sha256", required=True)
    parser.add_argument("--sandbox-image", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(rehearse(args.cosign, args.cosign_sha256, args.sandbox_image), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"offline crypto rehearsal refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
