"""Offline declared SBOM binding and residual review structure; never release approval."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from urllib.parse import urlsplit

from scripts.ci import oci_index, release_evidence, release_manifest, release_package

REVIEW_FIELDS = {
    "state",
    "owner_identity",
    "decision",
    "reason",
    "vendor_status",
    "vendor_url",
    "reachability_evidence",
    "recheck_condition",
    "reviewed_on",
    "expires_on",
}
MAX_REVIEW_DAYS = 30


def sbom_binding(document: dict, child: str) -> dict:
    """Check pinned Syft's declared subject, not producer authenticity or completeness."""
    metadata = document.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("SBOM metadata missing")
    component, tools = metadata.get("component"), metadata.get("tools")
    if (
        document.get("bomFormat") != "CycloneDX"
        or not isinstance(component, dict)
        or component.get("type") != "container"
        or component.get("version") != oci_index._digest(child)
        or not isinstance(tools, dict)
        or tools.get("components")
        != [{"type": "application", "author": "anchore", "name": "syft", "version": "1.51.1"}]
        or not isinstance(document.get("components"), list)
        or not 1 <= len(document["components"]) <= release_evidence.MAX_FINDINGS
        or any(not isinstance(item, dict) for item in document["components"])
    ):
        raise ValueError("pinned Syft declared child binding differs")
    return {
        "declared_subject_metadata_verified": True,
        "declared_child_digest": child,
        "producer_authenticated": False,
        "semantic_completeness_verified": False,
    }


def context(path: Path, expected_digest: str, source: str, assets: Path) -> tuple[list, dict]:
    """Verify report bytes against an externally pinned canonical manifest, not an OCI graph."""
    raw = oci_index._read_regular(str(path), release_manifest.MAX_BYTES)
    manifest = oci_index._parse_json(raw)
    if (
        oci_index._sha256(raw) != oci_index._digest(expected_digest)
        or not isinstance(manifest, dict)
        or release_manifest.canonical(manifest) != raw
        or not release_package.SHA.fullmatch(source)
        or manifest.get("declared_source") != source
        or type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or set(manifest.get("images", {})) != {"app", "backup"}
        or manifest.get("trust")
        != {
            "builder_authenticated": False,
            "source_binding_verified": False,
            "native_execution_verified": False,
            "publication_authorized": False,
        }
    ):
        raise ValueError("pinned candidate source, bytes or structure differs")
    findings, bindings = [], {}

    def report(name):
        descriptor = manifest["artifacts"][name]
        data, document = release_evidence._read(assets / name)
        if descriptor != {"digest": oci_index._sha256(data), "size": len(data)}:
            raise ValueError("report differs from pinned candidate inventory")
        return descriptor["digest"], document

    for kind in ("app", "backup"):
        platforms = manifest["images"][kind]["platforms"]
        if set(platforms) != {"linux/amd64", "linux/arm64"}:
            raise ValueError("exact native platform inventory required")
        for arch in ("amd64", "arm64"):
            name, platform = f"{kind}-{arch}", f"linux/{arch}"
            child = platforms[platform]
            child_digest = oci_index._digest(child["manifest"])
            config = oci_index._digest(child["config"])
            scan_digest, scan = report(name + ".advisories.json")
            release_evidence._scan(scan, config, arch)  # Existing fixable HIGH/CRITICAL policy.
            sbom_digest, sbom = report(name + ".sbom.cdx.json")
            bindings[name] = {**sbom_binding(sbom, child_digest), "report_digest": sbom_digest}
            for result in scan["Results"]:
                for finding in result.get("Vulnerabilities", []):
                    if finding["Severity"] != "CRITICAL":
                        continue
                    identity = {}
                    for field in release_evidence.CRITICAL_FIELDS:
                        value = finding.get(field, "")
                        if (
                            field in {"VulnerabilityID", "PkgName", "InstalledVersion", "Status"}
                            and not value
                        ):
                            raise ValueError("complete Critical package identity required")
                        identity[field] = value
                    location = {key: result.get(key, "") for key in ("Target", "Class", "Type")}
                    if any(not isinstance(v, str) or len(v) > 2048 for v in location.values()):
                        raise ValueError("invalid scan finding location")
                    findings.append(
                        {
                            "declared_source": source,
                            "native_child": name,
                            "platform": platform,
                            "child_digest": child_digest,
                            "config_digest": config,
                            "scan_digest": scan_digest,
                            "location": location,
                            "finding": identity,
                        }
                    )
    encoded = [release_manifest.canonical(item) for item in findings]
    if len(set(encoded)) != len(encoded) or len(findings) > release_evidence.MAX_FINDINGS:
        raise ValueError("duplicate or oversized residual identities")
    return findings, bindings


def template(path: Path, digest: str, source: str, assets: Path) -> dict:
    findings, _ = context(path, digest, source, assets)
    return {
        "schema_version": 1,
        "manifest_digest": digest,
        "declared_source": source,
        "assessments": [
            {
                "binding": item,
                "review": {
                    "state": "PENDING",
                    "owner_identity": "",
                    "decision": "PENDING",
                    "reason": "",
                    "vendor_status": "",
                    "vendor_url": "",
                    "reachability_evidence": [],
                    "recheck_condition": "",
                    "reviewed_on": "",
                    "expires_on": "",
                },
            }
            for item in findings
        ],
    }


def text(value, minimum=1):
    if (
        not isinstance(value, str)
        or not minimum <= len(value.strip()) <= 2048
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError("bounded nonblank review text required")
    return value


def day(value):
    value = text(value)
    parsed = dt.date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("exact ISO calendar day required")
    return parsed


def https(value):
    url = urlsplit(text(value))
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment:
        raise ValueError("bounded credential-free HTTPS evidence URL required")


def validate(document: dict, expected: dict, as_of: dt.date) -> dict:
    """Validate complete per-finding review structure; no owner authentication is performed."""
    if (
        not isinstance(document, dict)
        or set(document) != set(expected)
        or type(document.get("schema_version")) is not int
        or any(
            document[key] != expected[key]
            for key in ("schema_version", "manifest_digest", "declared_source")
        )
        or not isinstance(document.get("assessments"), list)
        or len(document["assessments"]) != len(expected["assessments"])
    ):
        raise ValueError("assessment source, inventory or manifest differs")
    remaining = {release_manifest.canonical(item["binding"]) for item in expected["assessments"]}
    for item in document["assessments"]:
        if not isinstance(item, dict) or set(item) != {"binding", "review"}:
            raise ValueError("one exact finding binding per review required")
        binding = release_manifest.canonical(item["binding"])
        if binding not in remaining:
            raise ValueError("duplicate, substituted or blanket finding binding")
        remaining.remove(binding)
        review = item["review"]
        if (
            not isinstance(review, dict)
            or set(review) != REVIEW_FIELDS
            or review["state"] != "COMPLETE"
            or review["decision"] not in {"accept-residual-risk", "not-affected"}
        ):
            raise ValueError("complete explicit per-finding disposition required")
        for key in ("owner_identity", "vendor_status", "recheck_condition"):
            text(review[key])
        text(review["reason"], 20)
        https(review["vendor_url"])
        reviewed, expires = day(review["reviewed_on"]), day(review["expires_on"])
        if not reviewed <= as_of < expires <= reviewed + dt.timedelta(days=MAX_REVIEW_DAYS):
            raise ValueError("future, expired or overlong assessment")
        evidence = review["reachability_evidence"]
        if not isinstance(evidence, list) or not 1 <= len(evidence) <= 16:
            raise ValueError("bounded reachability evidence required")
        for record in evidence:
            if not isinstance(record, dict) or set(record) != {"url", "digest", "explanation"}:
                raise ValueError("exact reachability evidence fields required")
            https(record["url"])
            oci_index._digest(record["digest"])
            text(record["explanation"], 20)
    if remaining:
        raise ValueError("missing residual assessment")
    return {
        "assessment_structure_complete": True,
        "assessed_findings": len(document["assessments"]),
        "as_of": as_of.isoformat(),
        "owner_approval_authenticated": False,
        "source_authenticated": False,
        "production_gate_cleared": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect", "template", "verify"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("assets", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--expected-digest", required=True)
    parser.add_argument("--assessment", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            findings, bindings = context(
                args.manifest, args.expected_digest, args.source, args.assets
            )
            result = {
                "declared_sbom_bindings": bindings,
                "residual_critical_count": len(findings),
                "source_authenticated": False,
                "production_gate_cleared": False,
            }
        else:
            expected = template(args.manifest, args.expected_digest, args.source, args.assets)
            if args.command == "template":
                result = expected
            else:
                if args.assessment is None:
                    raise ValueError("assessment required")
                _, document = release_evidence._read(args.assessment)
                result = validate(document, expected, dt.datetime.now(dt.UTC).date())
        print(json.dumps(result, indent=2, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        parser.exit(1, f"release assessment refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
