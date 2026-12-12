"""Offline exact-subject release trust policy; never sign, publish, or authorize a release.

Policy files are separately trusted operator inputs, not candidate-supplied trust anchors.
The existing tag publisher must eventually supply two authenticated statements. Its context
producer is not implemented here; absent bundles or context are a refusal, never a waiver.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from scripts.ci import oci_index, release_manifest, release_package

REPOSITORY = "kimonus/knowledge-vault-mcp"
WORKFLOW = ".github/workflows/release.yml"
REHEARSAL = ".github/workflows/release-rehearsal.yml"
ISSUER = "https://token.actions.githubusercontent.com"
MAIN = "refs/heads/main"
CHECKS = ["inspector", "kubernetes", "quality", "supply-chain"]
COSIGN = "/usr/local/bin/cosign"
MAX_BYTES = 1024 * 1024
MAX_VERIFIER_BYTES = 256 * MAX_BYTES
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


class TrustError(ValueError):
    """Sanitized refusal without including untrusted verifier output or material."""


def read(path: Path, limit: int = MAX_BYTES) -> bytes:
    try:
        return oci_index._read_regular(str(path), limit)
    except (OSError, ValueError) as exc:
        raise TrustError("required bounded local evidence unavailable") from exc


def document(raw: bytes) -> dict:
    try:
        value = oci_index._parse_json(raw)
        if not isinstance(value, dict) or release_manifest.canonical(value) != raw:
            raise TrustError("canonical JSON object required")
        return value
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise TrustError("invalid bounded canonical evidence") from exc


def digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def binary_digest(path: Path) -> str:
    """Stream a bounded regular verifier without following a final symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            require(
                stat.S_ISREG(before.st_mode) and 0 < before.st_size <= MAX_VERIFIER_BYTES,
                "unsafe or oversized verifier binary",
            )
            value = hashlib.sha256()
            size = 0
            while chunk := os.read(fd, MAX_BYTES):
                size += len(chunk)
                require(
                    size <= before.st_size and size <= MAX_VERIFIER_BYTES,
                    "verifier binary changed during read",
                )
                value.update(chunk)
            after = os.fstat(fd)
            fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_mode")
            require(
                size == before.st_size
                and all(getattr(before, field) == getattr(after, field) for field in fields),
                "verifier binary changed during read",
            )
            return "sha256:" + value.hexdigest()
        finally:
            os.close(fd)
    except OSError as exc:
        raise TrustError("required bounded verifier binary unavailable") from exc


def require(condition: bool, message: str) -> None:
    if not condition:
        raise TrustError(message)


def policy_document(raw: bytes) -> dict:
    policy = document(raw)
    require(
        set(policy)
        == {
            "schema_version",
            "repository",
            "workflow",
            "issuer",
            "tag",
            "source",
            "tag_object",
            "tag_primary_fingerprint",
            "cosign_digest",
            "trusted_root_digest",
            "public_keyring_digest",
            "candidate_manifest",
            "subjects",
            "rehearsal",
        },
        "unexpected or missing trust policy fields",
    )
    require(
        type(policy["schema_version"]) is int and policy["schema_version"] == 1,
        "unsupported policy schema",
    )
    require(
        (policy["repository"], policy["workflow"], policy["issuer"])
        == (REPOSITORY, WORKFLOW, ISSUER),
        "unapproved repository, workflow or issuer",
    )
    require(
        isinstance(policy["tag"], str)
        and re.fullmatch(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", policy["tag"])
        is not None,
        "exact semantic release tag required",
    )
    for field in ("source", "tag_object"):
        require(
            isinstance(policy[field], str) and SHA.fullmatch(policy[field]) is not None,
            "exact source and annotated tag object required",
        )
    for field in (
        "cosign_digest",
        "trusted_root_digest",
        "public_keyring_digest",
        "candidate_manifest",
    ):
        require(
            isinstance(policy[field], str) and DIGEST.fullmatch(policy[field]) is not None,
            "exact separately approved trust-material digest required",
        )
    require(
        isinstance(policy["tag_primary_fingerprint"], str)
        and re.fullmatch(r"(?:[A-F0-9]{40}|[A-F0-9]{64})", policy["tag_primary_fingerprint"])
        is not None,
        "full trusted OpenPGP primary fingerprint required",
    )
    subjects = policy["subjects"]
    require(
        isinstance(subjects, dict) and set(subjects) == {"app_index", "backup_index", "assets"},
        "exact image and asset subjects required",
    )
    for kind in ("app_index", "backup_index"):
        require(
            isinstance(subjects[kind], str) and DIGEST.fullmatch(subjects[kind]) is not None,
            "exact immutable index subject required",
        )
    assets = subjects["assets"]
    require(isinstance(assets, dict) and 1 <= len(assets) <= 64, "bounded asset subjects required")
    for name, value in assets.items():
        require(
            release_package.ASSET.fullmatch(name) is not None
            and isinstance(value, str)
            and DIGEST.fullmatch(value) is not None,
            "invalid immutable asset subject",
        )
    rehearsal = policy["rehearsal"]
    require(
        isinstance(rehearsal, dict) and set(rehearsal) == {"run_id", "attempt", "event"},
        "exact rehearsal identity required",
    )
    require(
        isinstance(rehearsal["run_id"], str)
        and re.fullmatch(r"[1-9][0-9]{0,19}", rehearsal["run_id"]) is not None
        and type(rehearsal["attempt"]) is int
        and 1 <= rehearsal["attempt"] <= 1000
        and isinstance(rehearsal["event"], str)
        and rehearsal["event"] in {"push", "workflow_dispatch"},
        "invalid rehearsal identity",
    )
    return policy


def statements(policy: dict, policy_digest: str) -> tuple[dict, dict]:
    """Expected signed bytes; these declarations alone never establish authenticity."""
    common = {
        "schema_version": 1,
        "repository": REPOSITORY,
        "workflow": WORKFLOW,
        "issuer": ISSUER,
        "ref": "refs/tags/" + policy["tag"],
        "source": policy["source"],
        "policy_digest": policy_digest,
        "candidate_manifest": policy["candidate_manifest"],
        "subjects": policy["subjects"],
    }
    release = {**common, "role": "knowledge-vault-release-subjects-v1"}
    context = {
        **common,
        "role": "knowledge-vault-release-context-v1",
        "protected_main": {
            "ref": MAIN,
            "head": policy["source"],
            "protection": "enforced",
            "required_checks": {name: "success" for name in CHECKS},
        },
        "rehearsal": {
            **policy["rehearsal"],
            "workflow": REHEARSAL,
            "ref": MAIN,
            "source": policy["source"],
            "conclusion": "success",
            "candidate_manifest": policy["candidate_manifest"],
        },
        "context_origin": "tag-publisher-github-api-validation-v1",
    }
    return release, context


class OfflineVerifier:
    """Fixed local verifier executables; network isolation is mandatory, never optional."""

    def __init__(self, *, _runner=None):
        self.runner = subprocess.run if _runner is None else _runner
        self.mocked = _runner is not None

    def run(self, command: list[str], home: Path, *, repository: Path | None = None):
        # A local bundle/root should suffice without TUF refresh. A new network namespace also
        # prevents fallback downloads or ambient Git/GPG auto-discovery. Unsupported hosts refuse.
        clean_env = {
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "HOME": str(home),
            "GNUPGHOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1",
        }
        isolation = ["/usr/bin/unshare", "--user", "--map-root-user", "--net", "--"]
        if os.environ.get("KNOWLEDGE_VAULT_RELEASE_RUNNER_NETNS") == "1":
            # Standard GitHub runners disallow unprivileged user namespaces. Create only
            # a network namespace with sudo, then irrevocably drop root before verification.
            require(os.getuid() != 0 and os.getgid() != 0, "runner must be non-root")
            isolation = [
                "/usr/bin/sudo",
                "-n",
                "/usr/bin/unshare",
                "--net",
                "--",
                "/usr/bin/setpriv",
                f"--reuid={os.getuid()}",
                f"--regid={os.getgid()}",
                "--clear-groups",
                "--no-new-privs",
                "--",
                "/usr/bin/env",
                "-i",
                *[f"{key}={value}" for key, value in clean_env.items()],
            ]
        with tempfile.TemporaryFile() as output:
            try:
                result = self.runner(
                    [
                        "/usr/bin/timeout",
                        "--signal=KILL",
                        "25s",
                        *isolation,
                        "/usr/bin/prlimit",
                        "--fsize=1048576:1048576",
                        "--",
                        *command,
                    ],
                    cwd=repository,
                    stdout=output,
                    stderr=output,
                    timeout=30,
                    check=False,
                    env=clean_env,
                )
                require(output.tell() <= MAX_BYTES, "verifier output exceeds bound")
                output.seek(0)
                raw = output.read(MAX_BYTES + 1)
            except (OSError, subprocess.SubprocessError) as exc:
                raise TrustError("offline verifier unavailable or interrupted") from exc
        require(result.returncode == 0, "offline cryptographic or Git verification refused")
        return raw

    def cosign(self, policy: dict, blob: Path, bundle: Path, root: Path, home: Path) -> None:
        # Digest pins the separately installed verifier; it cannot choose an executable path.
        require(
            binary_digest(Path(COSIGN)) == policy["cosign_digest"],
            "installed Cosign differs from approved binary",
        )
        version = self.run([COSIGN, "version", "--json"], home)
        try:
            require(json.loads(version).get("gitVersion") == "v3.1.3", "Cosign version differs")
        except (ValueError, AttributeError, RecursionError) as exc:
            raise TrustError("Cosign version evidence refused") from exc
        self.run(
            [
                COSIGN,
                "verify-blob",
                "--bundle",
                str(bundle),
                "--trusted-root",
                str(root),
                "--certificate-identity",
                f"https://github.com/{REPOSITORY}/{WORKFLOW}@refs/tags/" + policy["tag"],
                "--certificate-oidc-issuer",
                ISSUER,
                "--certificate-github-workflow-repository",
                REPOSITORY,
                "--certificate-github-workflow-ref",
                "refs/tags/" + policy["tag"],
                "--certificate-github-workflow-sha",
                policy["source"],
                "--certificate-github-workflow-trigger",
                "push",
                str(blob),
            ],
            home,
        )

    def tag(self, policy: dict, repository: Path, home: Path) -> None:
        prefix = [
            "/usr/bin/git",
            "-c",
            "gpg.format=openpgp",
            "-c",
            "gpg.program=/usr/bin/gpg",
            "-c",
            "gpg.openpgp.program=/usr/bin/gpg",
        ]
        tag_ref = "refs/tags/" + policy["tag"] + "^{tag}"
        resolved = self.run(
            [*prefix, "rev-parse", "--verify", tag_ref], home, repository=repository
        )
        require(resolved.strip() == policy["tag_object"].encode(), "tag object differs")
        raw = self.run(
            [*prefix, "cat-file", "tag", policy["tag_object"]], home, repository=repository
        )
        headers = raw.split(b"\n\n", 1)[0].splitlines()
        require(
            headers[:3]
            == [
                b"object " + policy["source"].encode(),
                b"type commit",
                b"tag " + policy["tag"].encode(),
            ],
            "tag source or type differs",
        )
        status = self.run(
            [*prefix, "verify-tag", "--raw", policy["tag_object"]], home, repository=repository
        )
        valid = [
            line.split()
            for line in status.decode("ascii", errors="replace").splitlines()
            if line.startswith("[GNUPG:] VALIDSIG ")
        ]
        invalid = {
            "BADSIG",
            "ERRSIG",
            "REVKEYSIG",
            "EXPKEYSIG",
            "EXPSIG",
            "KEYREVOKED",
            "KEYEXPIRED",
            "SIGEXPIRED",
            "INV_SGNR",
        }
        codes = [
            line.split()[1]
            for line in status.decode("ascii", errors="replace").splitlines()
            if line.startswith("[GNUPG:] ") and len(line.split()) >= 2
        ]
        require(
            len(valid) == 1
            and len(valid[0]) == 12
            and valid[0][-1] == policy["tag_primary_fingerprint"],
            "tag signer differs",
        )
        require(
            codes.count("GOODSIG") == 1 and not invalid.intersection(codes),
            "tag signature is absent, expired, revoked or invalid",
        )
        main = self.run(
            [*prefix, "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"],
            home,
            repository=repository,
        )
        require(main.strip() == policy["source"].encode(), "local main snapshot differs")
        self.run(
            [*prefix, "merge-base", "--is-ancestor", policy["source"], main.decode().strip()],
            home,
            repository=repository,
        )


def verify(
    policy: Path,
    candidate: Path,
    release_statement: Path,
    release_bundle: Path,
    context_statement: Path,
    context_bundle: Path,
    trusted_root: Path,
    public_keyring: Path,
    repository: Path,
    *,
    _verifier: OfflineVerifier | None = None,
) -> dict:
    raw_policy = read(policy)
    policy = policy_document(raw_policy)
    expected_release, expected_context = statements(policy, digest(raw_policy))
    # Snapshot all required evidence before any verifier is invoked. Missing material refuses.
    materials = {
        "candidate": read(candidate),
        "release": read(release_statement),
        "release.bundle": read(release_bundle, 4 * MAX_BYTES),
        "context": read(context_statement),
        "context.bundle": read(context_bundle, 4 * MAX_BYTES),
        "trusted-root.json": read(trusted_root),
        "pubring.gpg": read(public_keyring, 65536),
    }
    for name, expected in (
        ("candidate", "candidate_manifest"),
        ("trusted-root.json", "trusted_root_digest"),
        ("pubring.gpg", "public_keyring_digest"),
    ):
        require(digest(materials[name]) == policy[expected], "trusted evidence digest differs")
    manifest = document(materials["candidate"])
    try:
        actual_subjects = {
            "app_index": manifest["images"]["app"]["index"]["digest"],
            "backup_index": manifest["images"]["backup"]["index"]["digest"],
            "assets": {name: value["digest"] for name, value in manifest["artifacts"].items()},
        }
        require(
            manifest["declared_source"] == policy["source"]
            and actual_subjects == policy["subjects"],
            "candidate source or subjects differ",
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise TrustError("candidate subjects unavailable") from exc
    document(materials["release"])
    document(materials["context"])
    require(
        materials["release"] == release_manifest.canonical(expected_release),
        "release statement differs",
    )
    require(
        materials["context"] == release_manifest.canonical(expected_context),
        "authenticated context differs",
    )
    verifier = OfflineVerifier() if _verifier is None else _verifier
    with tempfile.TemporaryDirectory(prefix="kv-release-trust-") as temporary:
        home = Path(temporary)
        for name, data in materials.items():
            (home / name).write_bytes(data)
        (home / "gpg.conf").write_text("no-auto-key-retrieve\nauto-key-locate clear\n")
        verifier.cosign(
            policy, home / "release", home / "release.bundle", home / "trusted-root.json", home
        )
        verifier.cosign(
            policy, home / "context", home / "context.bundle", home / "trusted-root.json", home
        )
        verifier.tag(policy, repository, home)
    return {
        "schema_version": 1,
        "policy_digest": digest(raw_policy),
        "source": policy["source"],
        "candidate_manifest": policy["candidate_manifest"],
        "subjects": policy["subjects"],
        "trust_contract": "MOCKED_ONLY" if verifier.mocked else "EXTERNAL_VERIFIERS_ACCEPTED",
        "cryptographic_execution_proven": not verifier.mocked,
        "candidate_bytes_verified": False,
        "builder_authenticated": False,
        "context_claims_independently_reviewed": False,
        "publication_authorized": False,
        "release_ready": False,
        "remaining_gates": [
            "candidate_inventory_and_asset_byte_verification",
            "native_builder_provenance_and_execution_review",
            "independent_producer_and_context_review",
            "release_security_review",
            "promotion_rehearsal",
            "operator_publication_authorization",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "policy",
        "candidate",
        "release-statement",
        "release-bundle",
        "context-statement",
        "context-bundle",
        "trusted-root",
        "public-keyring",
        "repository",
    ):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    try:
        result = verify(**vars(args))
    except (TrustError, OSError):
        print(
            json.dumps(
                {
                    "trust_contract": "REFUSED",
                    "cryptographic_execution_proven": False,
                    "release_ready": False,
                    "publication_authorized": False,
                }
            )
        )
        raise SystemExit(1) from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
