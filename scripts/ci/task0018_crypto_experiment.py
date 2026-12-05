"""Synthetic experiment only; no project candidate, signing key, or trust anchor."""
import base64
import hashlib
import json
import os
import pathlib
import subprocess
import tempfile
from scripts.ci.release_trust import OfflineVerifier, TrustError
from scripts.ci import native_producer_verify as producer, release_manifest, release_trust


def command(*args, expected=0):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if (result.returncode == 0) != (expected == 0):
        raise RuntimeError(f"unexpected status for {args[1]}: {result.stderr.decode()[-1500:]}")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


with tempfile.TemporaryDirectory() as directory:
    os.chdir(directory)
    os.environ["COSIGN_PASSWORD"] = "synthetic-only"
    cosign = "/usr/local/bin/cosign"
    command(cosign, "generate-key-pair", "--output-key-prefix", "producer")
    command(cosign, "generate-key-pair", "--output-key-prefix", "wrong")
    command(cosign, "signing-config", "create", "--out", "offline.json")
    pathlib.Path("artifact").write_bytes(b"synthetic artifact")
    payload = {"repository": "synthetic/repo", "source": "a" * 40, "workflow": "synthetic.yml",
               "run": 42, "attempt": 1, "artifact": digest(pathlib.Path("artifact")),
               "receipt_source": "a" * 40}
    statement = pathlib.Path("statement.json")

    def write():
        statement.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))

    def sign():
        command(cosign, "sign-blob", "--yes", "--key", "producer.key", "--bundle", "bundle.json",
                "--signing-config", "offline.json", str(statement))

    def verify(key="producer.pub", expected=0):
        args = [cosign, "verify-blob", "--key", str(pathlib.Path(key).resolve()), "--bundle",
                str(pathlib.Path("bundle.json").resolve()), "--insecure-ignore-tlog",
                str(statement.resolve())]
        try:
            OfflineVerifier().run(args, pathlib.Path(directory))
        except TrustError:
            if expected == 0:
                raise
        else:
            if expected != 0:
                raise RuntimeError("invalid signature unexpectedly verified")

    write()
    sign()
    verify()
    print("PASS: signature positive", flush=True)
    verify("wrong.pub", expected=1)
    print("PASS: wrong signer rejected", flush=True)
    bundle_path = pathlib.Path("bundle.json")
    original_bundle = bundle_path.read_bytes()
    bundle = json.loads(original_bundle)
    signature = bytearray(base64.b64decode(bundle["messageSignature"]["signature"]))
    signature[-1] ^= 1
    bundle["messageSignature"]["signature"] = base64.b64encode(signature).decode()
    bundle_path.write_text(json.dumps(bundle))
    verify(expected=1)
    print("PASS: signature tampering rejected", flush=True)
    bundle_path.write_bytes(original_bundle)
    write()
    verify()
    payload["source"] = "b" * 40
    write()
    verify(expected=1)
    print("PASS: source substitution rejected", flush=True)
    payload["source"] = "a" * 40
    pathlib.Path("artifact").write_bytes(b"substitution")
    if payload["artifact"] == digest(pathlib.Path("artifact")):
        raise RuntimeError("artifact substitution accepted")
    print("PASS: artifact substitution rejected", flush=True)
    payload["receipt_source"] = "b" * 40
    write()
    sign()
    verify()
    if payload["source"] == payload["receipt_source"]:
        raise RuntimeError("contradictory receipt accepted")
    print("PASS: signed contradictory synthetic receipt rejected", flush=True)

    subjects = pathlib.Path("subjects")
    subjects.mkdir()
    source = "a" * 40
    names = ["app-amd64.tar", "source-receipt.json", "native-layout.json", "job-outcomes.json",
             "advisories.json", "sbom.cdx.json"]
    for name in names:
        (subjects / name).write_bytes(name.encode())
    receipt = {"source": source, "tree": "b" * 40, "kind": "app", "arch": "amd64",
               "inputs": {producer.WORKFLOW: "sha256:" + "c" * 64}}
    (subjects / "source-receipt.json").write_text(json.dumps(receipt))
    outcome = {"source_commit": source, "image_kind": "app", "target_arch": "amd64",
               "published": False, "export_outcome": "success", "layout_outcome": "success",
               "scan_outcome": "success", "critical_outcome": "success", "recovery_outcome": "skipped"}
    (subjects / "job-outcomes.json").write_text(json.dumps(outcome))
    record = {"schema": "knowledge-vault-native-producer-v1", "repository": release_trust.REPOSITORY,
              "workflow": producer.WORKFLOW, "source": source, "ref": "refs/heads/main", "run_id": "42",
              "run_attempt": "1", "kind": "app", "arch": "amd64"}

    def seal_record():
        record["subjects"] = {name: producer.file_digest(subjects / name) for name in names}
        statement.write_bytes(release_manifest.canonical(record))
        sign()

    def actual_verify(key="producer.pub", expected=0, expected_source=source):
        key_path = pathlib.Path(key).resolve()
        try:
            result = producer.verify(statement.resolve(), pathlib.Path("bundle.json").resolve(), key_path,
                subjects.resolve(), expected_source, "42", "1", "app", "amd64",
                release_trust.digest(key_path.read_bytes()), release_trust.binary_digest(pathlib.Path(cosign)))
        except TrustError:
            if expected == 0:
                raise
        else:
            if expected or not result["producer_signature_verified"]:
                raise RuntimeError("unexpected producer verifier acceptance")

    seal_record()
    actual_verify()
    actual_verify("wrong.pub", expected=1)
    actual_verify(expected=1, expected_source="d" * 40)
    print("PASS: real producer verifier positive, wrong signer, and source substitution", flush=True)
    original_bundle = bundle_path.read_bytes()
    bundle = json.loads(original_bundle)
    signature = bytearray(base64.b64decode(bundle["messageSignature"]["signature"]))
    signature[-1] ^= 1
    bundle["messageSignature"]["signature"] = base64.b64encode(signature).decode()
    bundle_path.write_text(json.dumps(bundle))
    actual_verify(expected=1)
    bundle_path.write_bytes(original_bundle)
    print("PASS: real producer verifier rejected signature tampering", flush=True)
    (subjects / "app-amd64.tar").write_bytes(b"substitute")
    actual_verify(expected=1)
    print("PASS: real producer verifier rejected artifact substitution", flush=True)
    (subjects / "app-amd64.tar").write_bytes(b"app-amd64.tar")
    receipt["source"] = "d" * 40
    (subjects / "source-receipt.json").write_text(json.dumps(receipt))
    seal_record()
    actual_verify(expected=1)
    print("PASS: real producer verifier rejected signed contradictory receipt", flush=True)
