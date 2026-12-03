"""Fail-closed native candidate publisher, authorized only by a signed operator grant.

Preparation is local/read-only. Publication is an explicit separate command used only
by the tag workflow, after exact-source API checks and offline consumer trust verification.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

from scripts.ci import (
    oci_index,
    release_assessment,
    release_context,
    release_evidence,
    release_inputs,
    release_manifest,
    release_promotion,
    release_registry,
    release_trust,
)

DESTINATIONS = ["ghcr.io/kimonus/knowledge-vault-mcp", "ghcr.io/kimonus/knowledge-vault-mcp-backup"]
AUTHORIZED_DESTINATIONS = [*DESTINATIONS, "ghcr.io/kimonus/knowledge-vault-mcp-dashboard"]
RELEASE_SCOPE = "approved-native-candidate-and-exact-source-chart-and-critical-free-dashboard"
NAMESPACE = "knowledge-vault-release-authorization-v1"


def authorize(args, policy: dict, *, today=None) -> dict:
    """Authenticate each exact risk disposition and destination with one short-lived grant."""
    today = today or dt.datetime.now(dt.UTC).date()
    raw = release_trust.read(args.authorization)
    grant = release_trust.document(raw)
    key = release_trust.read(args.allowed_signers, 65536)
    if release_trust.digest(key) != args.allowed_signers_digest:
        raise ValueError("separately configured authorizer key digest differs")
    parts = key.decode("ascii").strip().split()
    if (
        len(parts) != 3
        or parts[1] != "ssh-ed25519"
        or not parts[0]
        or any(char in parts[0] for char in "*?!,\n\r")
    ):
        raise ValueError("one exact authorizer Ed25519 identity required")
    required = {
        "schema_version": 1,
        "source": policy["source"],
        "tag": policy["tag"],
        "policy_digest": release_trust.digest(release_trust.read(args.policy)),
        "candidate_manifest": policy["candidate_manifest"],
        "destinations": AUTHORIZED_DESTINATIONS,
        "release_scope": RELEASE_SCOPE,
        "assessment_digest": release_trust.digest(release_trust.read(args.assessment)),
        "publication": "explicitly-authorized",
    }
    if set(grant) != set(required) | {"reviewed_on", "expires_on"}:
        raise ValueError("exact release authorization fields required")
    if any(grant.get(key) != value for key, value in required.items()):
        raise ValueError("release authorization differs from candidate or risk dispositions")
    reviewed = release_assessment.day(grant["reviewed_on"])
    expires = release_assessment.day(grant["expires_on"])
    if not reviewed <= today < expires <= reviewed + dt.timedelta(days=7):
        raise ValueError("release authorization expired, future or overlong")
    # Snapshot all bytes and use a fixed local verifier and namespace. SSH signature
    # verification cannot fetch keys or invoke SSH/configured credential commands.
    signature = release_trust.read(args.authorization_signature, 65536)
    with tempfile.TemporaryDirectory(prefix="kv-release-grant-") as temporary:
        root = Path(temporary)
        (root / "allowed").write_bytes(key)
        (root / "signature").write_bytes(signature)
        result = subprocess.run(  # noqa: S603 - fixed executable, no shell or network operation
            [
                "/usr/bin/ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(root / "allowed"),
                "-I",
                parts[0],
                "-n",
                NAMESPACE,
                "-s",
                str(root / "signature"),
            ],
            input=raw,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
            env={"PATH": "/usr/bin:/bin", "HOME": temporary, "LC_ALL": "C"},
        )
        if result.returncode:
            raise ValueError("operator publication authorization signature refused")
    return grant


def candidate(args):
    policy = release_trust.policy_document(release_trust.read(args.policy))
    release_inputs.verify_receipts(policy, args.manifest.parent / "native", args.repository)
    manifest = release_manifest.verify(
        args.manifest,
        policy["candidate_manifest"],
        policy["source"],
        args.app,
        args.backup,
        args.assets,
    )
    subjects = {
        "app_index": manifest["images"]["app"]["index"]["digest"],
        "backup_index": manifest["images"]["backup"]["index"]["digest"],
        "assets": {name: item["digest"] for name, item in manifest["artifacts"].items()},
    }
    if subjects != policy["subjects"]:
        raise ValueError("authorized subjects differ from actual candidate")
    expected = release_assessment.template(
        args.manifest, policy["candidate_manifest"], policy["source"], args.assets
    )
    release_assessment.validate(
        release_trust.document(release_trust.read(args.assessment)),
        expected,
        dt.datetime.now(dt.UTC).date(),
    )
    authorize(args, policy)
    # Refresh the advisory database before publication without silently transferring an
    # approval to a different finding. The signed assessment stays bound to its original
    # full report; an identical per-child identity set is necessary for continued applicability.
    for kind in ("app", "backup"):
        for arch in ("amd64", "arm64"):
            child = manifest["images"][kind]["platforms"]["linux/" + arch]
            fresh_path = args.fresh_scans / f"{kind}-{arch}.json"
            _, fresh = release_evidence._read(fresh_path)
            _, original = release_evidence._read(args.assets / f"{kind}-{arch}.advisories.json")
            current = release_evidence._scan(fresh, child["config"], arch)
            previous = release_evidence._scan(original, child["config"], arch)
            if sorted(map(release_manifest.canonical, current)) != sorted(
                map(release_manifest.canonical, previous)
            ):
                raise ValueError(
                    "fresh Critical findings differ from individually signed assessments"
                )
    # Native local-context exports do not contain a Git material. Their exact source
    # association comes from the authenticated workflow/artifact API and signed policy.
    # If a Git material is present, reject any contradictory repository revision.
    for kind, layout in (("app", args.app), ("backup", args.backup)):
        for child in manifest["images"][kind]["platforms"].values():
            provenance = oci_index._parse_json(
                oci_index._read_regular(
                    str(layout / "blobs/sha256" / child["provenance"]["digest"][7:]),
                    oci_index.MAX_MANIFEST_BYTES,
                )
            )
            materials = provenance.get("predicate", {}).get("materials", [])
            expected_uri = "https://github.com/" + release_trust.REPOSITORY
            matches = [
                item
                for item in materials
                if isinstance(item, dict)
                and item.get("uri", "").split("#", 1)[0].removeprefix("git+").removesuffix(".git")
                == expected_uri
            ]
            if len(matches) > 1 or any(
                item.get("digest", {}).get("sha1") != policy["source"] for item in matches
            ):
                raise ValueError("native provenance contradicts exact Git source")
    return policy, manifest


def prepare(args, *, _candidate=None) -> dict:
    policy, _ = candidate(args) if _candidate is None else _candidate
    api = release_context.GitHub(
        os.environ.get("RELEASE_CONTEXT_TOKEN") or os.environ.get("GH_TOKEN", "")
    )
    release_inputs.verify_producer(
        policy, api, args.manifest.parent / "native", args.app, args.backup, args.assets
    )
    release, context = release_context.produce(
        policy,
        api,
        dict(os.environ),
    )
    args.statements.mkdir(mode=0o700, exist_ok=True)
    for name, value in (("release", release), ("context", context)):
        path = args.statements / (name + ".json")
        raw = release_manifest.canonical(value)
        if path.exists():
            if release_trust.read(path) != raw:
                raise ValueError("existing statement conflicts with exact authorized candidate")
        else:
            with path.open("xb") as stream:
                stream.write(raw)
    return {"prepared": True, "source": policy["source"], "publication_authorized": False}


def verify_authority(args):
    """Verify all gates, returning authenticated candidate inputs without performing effects."""
    policy, manifest = candidate(args)
    prepare(args, _candidate=(policy, manifest))
    trust = release_trust.verify(
        args.policy,
        args.manifest,
        args.statements / "release.json",
        args.statements / "release.sigstore.json",
        args.statements / "context.json",
        args.statements / "context.sigstore.json",
        args.trusted_root,
        args.public_keyring,
        args.repository,
    )
    if trust["trust_contract"] != "EXTERNAL_VERIFIERS_ACCEPTED":
        raise ValueError("production requires actual consumer cryptographic verification")
    return policy, manifest


def publish(args) -> dict:
    # Revalidate local bytes and live exact-main context immediately before effects.
    policy, manifest = verify_authority(args)
    store = release_promotion.LocalStore(args.journal)
    plan = {
        "source": policy["source"],
        "candidate_manifest": policy["candidate_manifest"],
        "authorization": release_trust.digest(release_trust.read(args.authorization)),
        "destinations": DESTINATIONS,
        "store_identity": store.identity,
    }
    identifier = release_trust.digest(release_manifest.canonical(plan))[7:]
    path = store.root / "journals" / (identifier + ".json")
    with store.locked():
        if path.exists() and release_promotion.read_json(path).get("plan") != plan:
            raise ValueError("publication recovery journal identity differs")

        def intent(operation, repository, digest):
            store.fence()
            release_promotion.atomic_json(
                path,
                {
                    "plan": plan,
                    "state": "in-progress",
                    "operation": {"kind": operation, "repository": repository, "digest": digest},
                },
                replace=True,
            )

        for kind, layout, destination in zip(
            ("app", "backup"), (args.app, args.backup), DESTINATIONS, strict=True
        ):
            registry = release_registry.Registry.authenticated(
                destination.removeprefix("ghcr.io/"),
                os.environ.get("GITHUB_ACTOR", ""),
                os.environ.get("GH_TOKEN", ""),
            )
            release_registry.copy(layout, manifest["images"][kind], registry, intent)
        release_promotion.atomic_json(
            path, {"plan": plan, "state": "complete", "operation": None}, replace=True
        )
    result = {
        "app_digest": policy["subjects"]["app_index"],
        "backup_digest": policy["subjects"]["backup_index"],
        "exact_remote_bytes_verified": True,
    }
    if os.environ.get("GITHUB_OUTPUT"):
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            output.write("".join(f"{key}={value}\n" for key, value in result.items()))
    return result


def configured(directory: Path, allowed_signers_digest: str):
    mapping = {
        "policy": "policy.json",
        "manifest": "release-candidate.manifest.json",
        "app": "app-layout",
        "backup": "backup-layout",
        "assets": "release-assets",
        "assessment": "assessment.json",
        "authorization": "authorization.json",
        "authorization_signature": "authorization.sig",
        "allowed_signers": "allowed-signers",
        "statements": "statements",
        "trusted_root": "trusted-root.json",
        "public_keyring": "pubring.gpg",
        "journal": "journal",
        "fresh_scans": "fresh-scans",
    }
    return SimpleNamespace(
        **{key: directory / value for key, value in mapping.items()},
        repository=Path.cwd(),
        allowed_signers_digest=allowed_signers_digest,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "publish"))
    parser.add_argument("--directory", type=Path)
    for name in (
        "policy",
        "manifest",
        "app",
        "backup",
        "assets",
        "assessment",
        "authorization",
        "authorization-signature",
        "allowed-signers",
        "statements",
        "trusted-root",
        "public-keyring",
        "repository",
        "journal",
        "fresh-scans",
    ):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--allowed-signers-digest", required=True)
    args = parser.parse_args()
    if args.directory:
        mapping = {
            "policy": "policy.json",
            "manifest": "release-candidate.manifest.json",
            "app": "app-layout",
            "backup": "backup-layout",
            "assets": "release-assets",
            "assessment": "assessment.json",
            "authorization": "authorization.json",
            "authorization_signature": "authorization.sig",
            "allowed_signers": "allowed-signers",
            "statements": "statements",
            "trusted_root": "trusted-root.json",
            "public_keyring": "pubring.gpg",
            "journal": "journal",
            "fresh_scans": "fresh-scans",
        }
        for field, name in mapping.items():
            if getattr(args, field) is None:
                setattr(args, field, args.directory / name)
        if args.repository is None:
            args.repository = Path.cwd()
    if any(
        getattr(args, field) is None
        for field in (
            "policy",
            "manifest",
            "app",
            "backup",
            "assets",
            "assessment",
            "authorization",
            "authorization_signature",
            "allowed_signers",
            "statements",
            "trusted_root",
            "public_keyring",
            "repository",
            "journal",
            "fresh_scans",
        )
    ):
        parser.error("explicit evidence paths or --directory are required")
    try:
        print(
            json.dumps(
                prepare(args) if args.command == "prepare" else publish(args), sort_keys=True
            )
        )
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        parser.exit(1, "native release publisher refused; preserve private journal and inputs\n")


if __name__ == "__main__":
    main()
