"""Synthetic experiment only; no project candidate, signing key, or trust anchor."""
import hashlib
import json
import os
import pathlib
import subprocess
import tempfile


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
        command(cosign, "verify-blob", "--key", key, "--bundle", "bundle.json",
                "--insecure-ignore-tlog", str(statement), expected=expected)

    write()
    sign()
    verify()
    print("PASS: signature positive", flush=True)
    verify("wrong.pub", expected=1)
    print("PASS: wrong signer rejected", flush=True)
    statement.write_bytes(statement.read_bytes() + b" ")
    verify(expected=1)
    print("PASS: signature tampering rejected", flush=True)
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
