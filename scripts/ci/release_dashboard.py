"""Scan an exact dashboard OCI export before digest-only, explicitly authorized publication.

Preserves original BuildKit SBOM/provenance and refuses every dashboard Critical, including
unfixed findings. Only the existing single amd64 dashboard contract is claimed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

from scripts.ci import (
    native_oci_layout,
    oci_index,
    release_evidence,
    release_manifest,
    release_package,
    release_promotion,
    release_publish,
    release_registry,
    release_trust,
)

DESTINATION = "ghcr.io/kimonus/knowledge-vault-mcp-dashboard"


def scan(document: dict, config: str):
    critical = release_evidence._scan(document, config, "amd64")
    if critical:
        raise ValueError(
            "dashboard Critical findings need independent disposition; scoped grant refuses"
        )


def authority(args):
    values = release_publish.configured(args.authority, args.allowed_signers_digest)
    policy, _ = release_publish.verify_authority(values)
    grant = release_trust.document(release_trust.read(values.authorization))
    if (
        DESTINATION not in grant["destinations"]
        or grant["release_scope"] != release_publish.RELEASE_SCOPE
    ):
        raise ValueError("dashboard publication is outside signed grant scope")
    return values, policy


def configuration(layout, report, policy):
    """Independently bind the scan to actual config bytes and the workflow's source labels."""
    blobs = layout / "blobs/sha256"
    child = oci_index._parse_json(release_trust.read(blobs / report["child_digest"][7:]))
    descriptor = child["config"]
    if descriptor["digest"] != report["config_digest"]:
        raise ValueError("dashboard scan config differs from actual child descriptor")
    raw = release_trust.read(blobs / descriptor["digest"][7:])
    if len(raw) != descriptor["size"] or release_trust.digest(raw) != descriptor["digest"]:
        raise ValueError("dashboard actual config bytes differ")
    document = oci_index._parse_json(raw)
    labels = document.get("config", {}).get("Labels", {})
    if (
        document.get("os") != "linux"
        or document.get("architecture") != "amd64"
        or labels.get("org.opencontainers.image.revision") != policy["source"]
        or labels.get("org.opencontainers.image.source")
        != "https://github.com/" + release_trust.REPOSITORY
    ):
        raise ValueError("dashboard exact source revision/source labels differ")
    # Labels declare source; the authenticated exact tag workflow supplies the producer
    # association. A contradictory explicit Git material can never override that source.
    index = oci_index._parse_json(release_trust.read(blobs / report["index_digest"][7:]))
    inventory = release_manifest.Inventory()
    for item in index["manifests"]:
        image = oci_index._parse_json(release_trust.read(blobs / item["digest"][7:]))
        for descriptor in [item, image["config"], *image["layers"]]:
            if inventory.record(blobs / descriptor["digest"][7:]) != {
                "digest": descriptor["digest"],
                "size": descriptor["size"],
            }:
                raise ValueError("dashboard referenced graph bytes differ")
        for layer in image["layers"]:
            if layer.get("mediaType") != "application/vnd.in-toto+json":
                continue
            statement = oci_index._parse_json(release_trust.read(blobs / layer["digest"][7:]))
            for material in statement.get("predicate", {}).get("materials", []):
                if (
                    isinstance(material, dict)
                    and material.get("uri", "")
                    .split("#", 1)[0]
                    .removeprefix("git+")
                    .removesuffix(".git")
                    == "https://github.com/" + release_trust.REPOSITORY
                    and material.get("digest", {}).get("sha1") != policy["source"]
                ):
                    raise ValueError("dashboard provenance contradicts source")


def frontend_sbom(layout, report):
    """Read only the fixed frontend inventory through the original bounded OCI layers."""
    target = PurePosixPath("usr/share/knowledge-vault-dashboard/frontend.sbom.json")
    ancestors = {str(parent) for parent in target.parents}
    blobs = layout / "blobs/sha256"
    child = oci_index._parse_json(release_trust.read(blobs / report["child_digest"][7:]))
    result = None
    count, expanded = 0, 0
    for descriptor in child["layers"]:
        with tarfile.open(blobs / descriptor["digest"][7:], "r|*") as layer:
            for member in layer:
                count += 1
                expanded += max(member.size, 0)
                if count > 100000 or expanded > 8 * 1024**3:
                    raise ValueError("dashboard layer expansion exceeds bound")
                name = PurePosixPath(member.name.removeprefix("./"))
                if name.is_absolute() or ".." in name.parts:
                    raise ValueError("unsafe dashboard layer member")
                if str(name) in ancestors and not member.isdir():
                    raise ValueError("dashboard frontend inventory ancestor is not a directory")
                if name.name == ".wh..wh..opq" and str(name.parent) in ancestors:
                    result = None
                if name.name.startswith(".wh."):
                    removed = name.parent / name.name[4:]
                    if removed == target or str(removed) in ancestors:
                        result = None
                if name != target:
                    continue
                if not member.isfile() or not 0 < member.size <= 64 * release_trust.MAX_BYTES:
                    raise ValueError("unsafe dashboard frontend inventory")
                stream = layer.extractfile(member)
                if stream is None:
                    raise ValueError("dashboard frontend inventory missing")
                with stream:
                    result = stream.read(64 * release_trust.MAX_BYTES + 1)
                if len(result) != member.size:
                    raise ValueError("dashboard frontend inventory size differs")
    if result is None:
        raise ValueError("exact dashboard frontend SBOM unavailable")
    document = oci_index._parse_json(result)
    names = {component.get("name") for component in document.get("components", [])}
    if (
        document.get("bomFormat") != "CycloneDX"
        or not {"react", "react-dom", "react-router-dom"} <= names
    ):
        raise ValueError("dashboard frontend SBOM package inventory incomplete")
    return result


def frontend_scan(document):
    results = document.get("Results")
    if not isinstance(results, list) or not results:
        raise ValueError("dashboard frontend advisory report unavailable")
    count = 0
    for result in results:
        vulnerabilities = result.get("Vulnerabilities", [])
        if not isinstance(vulnerabilities, list):
            raise ValueError("dashboard frontend vulnerability inventory invalid")
        count += len(vulnerabilities)
        if count > release_evidence.MAX_FINDINGS:
            raise ValueError("dashboard frontend vulnerability inventory exceeds bound")
        for finding in vulnerabilities:
            severity = finding.get("Severity")
            if severity not in {"UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"}:
                raise ValueError("dashboard frontend advisory severity invalid")
            if severity == "CRITICAL" or (
                severity == "HIGH" and finding.get("FixedVersion", "").strip()
            ):
                raise ValueError("dashboard frontend contains Critical or fixable High findings")


def prepare(args):
    values, policy = authority(args)
    args.output.mkdir(mode=0o700)
    report = native_oci_layout.materialize(args.archive, "amd64", args.output / "layout")
    configuration(args.output / "layout", report, policy)
    version = subprocess.run(  # noqa: S603 - operator-pinned scanner installed by existing script
        [str(args.scanner), "--version", "--format", "json"],
        capture_output=True,
        check=True,
        timeout=15,
    )
    if json.loads(version.stdout).get("Version") != "0.74.0":
        raise ValueError("pinned Trivy version required")
    subprocess.run(  # noqa: S603 - fixed scanner operation, no shell or registry input
        [
            str(args.scanner),
            "image",
            "--input",
            str(args.output / "layout"),
            "--platform",
            "linux/amd64",
            "--format",
            "json",
            "--output",
            str(args.output / "advisories.json"),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=600,
    )
    _, document = release_evidence._read(args.output / "advisories.json")
    scan(document, report["config_digest"])
    frontend = frontend_sbom(args.output / "layout", report)
    (args.output / "frontend.sbom.cdx.json").write_bytes(frontend)
    subprocess.run(  # noqa: S603 - fixed pinned scanner, exact image-extracted bounded SBOM
        [
            str(args.scanner),
            "sbom",
            "--format",
            "json",
            "--output",
            str(args.output / "frontend-advisories.json"),
            str(args.output / "frontend.sbom.cdx.json"),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=600,
    )
    _, frontend_report = release_evidence._read(args.output / "frontend-advisories.json")
    frontend_scan(frontend_report)
    root = oci_index._parse_json(release_trust.read(args.output / "layout/index.json"))
    descriptor = root["manifests"][0]
    plan = {
        "source": policy["source"],
        "policy_digest": release_trust.digest(release_trust.read(values.policy)),
        "authorization_digest": release_trust.digest(release_trust.read(values.authorization)),
        "archive_digest": "sha256:" + release_package.checksum(args.archive),
        "scan_digest": "sha256:" + release_package.checksum(args.output / "advisories.json"),
        "frontend_scan_digest": "sha256:"
        + release_package.checksum(args.output / "frontend-advisories.json"),
        "index": descriptor,
        "native": report,
    }
    (args.output / "dashboard-plan.json").write_bytes(release_manifest.canonical(plan))
    return {"digest": descriptor["digest"], "dashboard_scanned_before_publication": True}


def publish(args):
    values, policy = authority(args)
    plan = release_trust.document(release_trust.read(args.output / "dashboard-plan.json"))
    if (
        plan["source"] != policy["source"]
        or plan["policy_digest"] != release_trust.digest(release_trust.read(values.policy))
        or plan["authorization_digest"]
        != release_trust.digest(release_trust.read(values.authorization))
        or plan["archive_digest"] != "sha256:" + release_package.checksum(args.archive)
        or plan["scan_digest"]
        != "sha256:" + release_package.checksum(args.output / "advisories.json")
        or plan["frontend_scan_digest"]
        != "sha256:" + release_package.checksum(args.output / "frontend-advisories.json")
    ):
        raise ValueError("dashboard prepared inputs changed before publication")
    layout = args.output / "layout"
    with tarfile.open(args.archive, "r:") as original:
        member = original.getmember("index.json")
        if not member.isfile() or member.size > release_trust.MAX_BYTES:
            raise ValueError("unsafe original dashboard root metadata")
        stream = original.extractfile(member)
        if stream is None:
            raise ValueError("original dashboard root metadata unavailable")
        with stream:
            original_root = oci_index._parse_json(stream.read(release_trust.MAX_BYTES + 1))
    if (
        original_root["manifests"] != [plan["index"]]
        or plan["native"]["index_digest"] != plan["index"]["digest"]
    ):
        raise ValueError("dashboard prepared graph differs from original archive index")
    root = oci_index._parse_json(release_trust.read(layout / "index.json"))
    if root["manifests"] != [plan["index"]]:
        raise ValueError("dashboard candidate index changed")
    digest = plan["index"]["digest"]
    index = layout / "blobs/sha256" / digest[7:]
    platforms = frozenset({"linux/amd64"})
    images = oci_index.verify_integrity(
        str(index), digest, str(layout / "blobs/sha256"), expected_platforms=platforms
    )
    oci_index.verify_attestation_bindings(
        str(index), digest, str(layout / "blobs/sha256"), expected_platforms=platforms
    )
    if images["linux/amd64"] != plan["native"]["child_digest"]:
        raise ValueError("dashboard native child changed")
    configuration(layout, plan["native"], policy)
    if (
        frontend_sbom(layout, plan["native"])
        != (args.output / "frontend.sbom.cdx.json").read_bytes()
    ):
        raise ValueError("dashboard frontend inventory changed before publication")
    _, frontend_report = release_evidence._read(args.output / "frontend-advisories.json")
    frontend_scan(frontend_report)
    _, document = release_evidence._read(args.output / "advisories.json")
    scan(document, plan["native"]["config_digest"])
    store = release_promotion.LocalStore(values.journal)
    journal = store.root / "journals" / ("dashboard-" + digest[7:] + ".json")
    with store.locked():

        def intent(operation, repository, subject):
            store.fence()
            release_promotion.atomic_json(
                journal,
                {
                    "plan": plan,
                    "state": "in-progress",
                    "operation": {"kind": operation, "repository": repository, "digest": subject},
                },
                replace=True,
            )

        registry = release_registry.Registry.authenticated(
            DESTINATION.removeprefix("ghcr.io/"),
            os.environ.get("GITHUB_ACTOR", ""),
            os.environ.get("GH_TOKEN", ""),
        )
        release_registry.copy(layout, {"index": plan["index"]}, registry, intent)
        release_promotion.atomic_json(
            journal, {"plan": plan, "state": "complete", "operation": None}, replace=True
        )
    return {
        "digest": digest,
        "dashboard_scanned_before_publication": True,
        "exact_remote_bytes_verified": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "publish"))
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--authority", required=True, type=Path)
    parser.add_argument("--allowed-signers-digest", required=True)
    parser.add_argument("--scanner", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare" and args.scanner is None:
            raise ValueError("pinned scanner path required")
        result = prepare(args) if args.command == "prepare" else publish(args)
        if os.environ.get("GITHUB_OUTPUT"):
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
                output.write("digest=" + result["digest"] + "\n")
        print(json.dumps(result, sort_keys=True))
    except Exception as exc:
        parser.exit(
            1, f"dashboard publication refused ({type(exc).__name__}); preserve exact inputs\n"
        )


if __name__ == "__main__":
    main()
