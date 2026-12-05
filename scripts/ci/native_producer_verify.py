"""Verify a separately approved native producer bundle without granting release authority."""

import argparse
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from scripts.ci import release_trust as trust

WORKFLOW = ".github/workflows/native-authenticated-producer.yml"
MAX_SUBJECT = 40 * 1024**3


def file_digest(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            trust.require(
                stat.S_ISREG(before.st_mode) and before.st_size <= MAX_SUBJECT, "unsafe subject"
            )
            digest = hashlib.sha256()
            size = 0
            while chunk := os.read(fd, 1024 * 1024):
                size += len(chunk)
                trust.require(size <= before.st_size, "subject changed")
                digest.update(chunk)
            after = os.fstat(fd)
            fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_mode")
            trust.require(
                size == before.st_size
                and all(getattr(before, f) == getattr(after, f) for f in fields),
                "subject changed",
            )
            return "sha256:" + digest.hexdigest()
        finally:
            os.close(fd)
    except OSError as exc:
        raise trust.TrustError("subject unavailable") from exc


def verify(
    statement,
    bundle,
    root,
    subjects,
    source,
    run_id,
    attempt,
    kind,
    arch,
    root_digest,
    cosign_digest,
    verifier=None,
):
    trust.require(bool(trust.SHA.fullmatch(source)), "invalid source")
    trust.require(bool(re.fullmatch(r"[1-9][0-9]{0,19}", run_id)), "invalid run")
    trust.require(bool(re.fullmatch(r"[1-9][0-9]{0,9}", attempt)), "invalid attempt")
    trust.require(kind in {"app", "backup"} and arch in {"amd64", "arm64"}, "invalid matrix")
    trust.require(
        bool(trust.DIGEST.fullmatch(root_digest)) and bool(trust.DIGEST.fullmatch(cosign_digest)),
        "invalid trust digest",
    )
    raw, bundle_raw, root_raw = trust.read(statement), trust.read(bundle), trust.read(root)
    trust.require(trust.digest(root_raw) == root_digest, "trusted root differs")
    record = trust.document(raw)
    expected_names = {
        f"{kind}-{arch}.tar",
        "source-receipt.json",
        "native-layout.json",
        "job-outcomes.json",
        "advisories.json",
        "sbom.cdx.json",
    }
    if kind == "backup":
        expected_names.add("backup-import.json")
    expected = {
        "schema": "knowledge-vault-native-producer-v1",
        "repository": trust.REPOSITORY,
        "source": source,
        "ref": "refs/heads/main",
        "run_id": run_id,
        "run_attempt": attempt,
        "kind": kind,
        "arch": arch,
    }
    trust.require(
        set(record) == set(expected) | {"subjects"}
        and all(record[k] == v for k, v in expected.items()),
        "producer context differs",
    )
    inventory = record["subjects"]
    trust.require(
        isinstance(inventory, dict) and set(inventory) == expected_names,
        "producer subject inventory differs",
    )
    trust.require(trust.binary_digest(Path(trust.COSIGN)) == cosign_digest, "cosign differs")
    verifier = verifier or trust.OfflineVerifier()
    with tempfile.TemporaryDirectory(prefix="kv-native-producer-") as temp:
        home = Path(temp)
        for name, value in (("statement", raw), ("bundle", bundle_raw), ("root", root_raw)):
            (home / name).write_bytes(value)
        version = json.loads(verifier.run([trust.COSIGN, "version", "--json"], home))
        trust.require(version.get("gitVersion") == "v3.1.3", "cosign version differs")
        verifier.run(
            [
                trust.COSIGN,
                "verify-blob",
                "--bundle",
                str(home / "bundle"),
                "--trusted-root",
                str(home / "root"),
                "--certificate-identity",
                f"https://github.com/{trust.REPOSITORY}/{WORKFLOW}@refs/heads/main",
                "--certificate-oidc-issuer",
                trust.ISSUER,
                "--certificate-github-workflow-repository",
                trust.REPOSITORY,
                "--certificate-github-workflow-ref",
                "refs/heads/main",
                "--certificate-github-workflow-sha",
                source,
                "--certificate-github-workflow-trigger",
                "workflow_dispatch",
                str(home / "statement"),
            ],
            home,
        )
    for name in sorted(expected_names):
        trust.require(
            isinstance(inventory[name], str)
            and bool(trust.DIGEST.fullmatch(inventory[name]))
            and file_digest(subjects / name) == inventory[name],
            "producer subject differs",
        )

    # Validate semantic claims against the authenticated bytes, not an editable sidecar.
    # Read each small JSON document again and bind that exact snapshot to the signed digest.
    def authenticated_json(name):
        value = trust.read(subjects / name)
        trust.require(trust.digest(value) == inventory[name], "producer document changed")
        try:
            parsed = trust.oci_index._parse_json(value)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise trust.TrustError("invalid producer document") from exc
        trust.require(isinstance(parsed, dict), "invalid producer document")
        return parsed

    receipt = authenticated_json("source-receipt.json")
    trust.require(
        receipt.get("source") == source
        and receipt.get("kind") == kind
        and receipt.get("arch") == arch
        and isinstance(receipt.get("tree"), str)
        and bool(trust.SHA.fullmatch(receipt["tree"]))
        and isinstance(receipt.get("inputs"), dict)
        and isinstance(receipt["inputs"].get(WORKFLOW), str)
        and bool(trust.DIGEST.fullmatch(receipt["inputs"][WORKFLOW])),
        "producer source receipt differs",
    )
    outcome = authenticated_json("job-outcomes.json")
    trust.require(
        outcome.get("source_commit") == source
        and outcome.get("image_kind") == kind
        and outcome.get("target_arch") == arch
        and outcome.get("published") is False
        and all(
            outcome.get(key) == "success"
            for key in ("export_outcome", "layout_outcome", "scan_outcome", "critical_outcome")
        )
        and outcome.get("recovery_outcome") == ("success" if kind == "backup" else "skipped"),
        "producer job outcome differs",
    )
    return {
        "producer_signature_verified": True,
        "release_authorized": False,
        "independent_build_review": False,
        "physical_acceptance": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("statement", "bundle", "root", "subjects"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("source", "run-id", "attempt", "kind", "arch", "root-digest", "cosign-digest"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    try:
        result = verify(
            args.statement,
            args.bundle,
            args.root,
            args.subjects,
            args.source,
            args.run_id,
            args.attempt,
            args.kind,
            args.arch,
            args.root_digest,
            args.cosign_digest,
        )
        print(json.dumps(result, sort_keys=True))
    except (trust.TrustError, ValueError, OSError):
        parser.exit(1, "native producer verification refused\n")


if __name__ == "__main__":
    main()
