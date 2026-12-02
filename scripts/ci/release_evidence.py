"""Bind native scans/recovery receipts to inspected candidate bytes; never authenticate a producer.

Scanner findings remain findings. Residual Critical decisions are explicitly pending and no VEX,
suppression or publication authority is created by this integration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from scripts.ci import oci_index, release_manifest, release_package

MAX_REPORT_BYTES = 64 * 1024**2
MAX_RESULTS = 256
MAX_FINDINGS = 20000
CRITICAL_FIELDS = (
    "VulnerabilityID",
    "PkgName",
    "InstalledVersion",
    "FixedVersion",
    "Status",
    "PrimaryURL",
    "SeveritySource",
)


def _read(path: Path) -> tuple[bytes, dict]:
    raw = oci_index._read_regular(str(path), MAX_REPORT_BYTES)
    document = oci_index._parse_json(raw)
    if not isinstance(document, dict):
        raise ValueError("expected a bounded JSON report object")
    return raw, document


def _scan(document: dict, config_digest: str, architecture: str) -> list[dict]:
    metadata = document.get("Metadata")
    if (
        document.get("ArtifactType") != "container_image"
        or not isinstance(metadata, dict)
        or metadata.get("ImageID") != config_digest
    ):
        raise ValueError("scanner image identity differs from inspected child config")
    image = metadata.get("ImageConfig")
    if (
        not isinstance(image, dict)
        or image.get("architecture") != architecture
        or image.get("os") != "linux"
    ):
        raise ValueError("scanner native image architecture differs")
    results = document.get("Results")
    if not isinstance(results, list) or not 1 <= len(results) <= MAX_RESULTS:
        raise ValueError("missing or oversized scanner results")
    critical = []
    count = 0
    for result in results:
        if not isinstance(result, dict):
            raise ValueError("invalid scanner result")
        vulnerabilities = result.get("Vulnerabilities", [])
        if not isinstance(vulnerabilities, list):
            raise ValueError("invalid vulnerability inventory")
        count += len(vulnerabilities)
        if count > MAX_FINDINGS:
            raise ValueError("too many vulnerability findings")
        for vulnerability in vulnerabilities:
            if not isinstance(vulnerability, dict):
                raise ValueError("invalid vulnerability finding")
            severity = vulnerability.get("Severity")
            if severity not in {"UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"}:
                raise ValueError("unrecognized vulnerability severity")
            fixed = vulnerability.get("FixedVersion", "")
            if not isinstance(fixed, str):
                raise ValueError("invalid fixed-version record")
            if severity in {"HIGH", "CRITICAL"} and fixed.strip():
                raise ValueError("fixable HIGH or CRITICAL vulnerability remains")
            if severity == "CRITICAL":
                row = {}
                for field in CRITICAL_FIELDS:
                    value = vulnerability.get(field, "")
                    if not isinstance(value, str) or len(value) > 2048:
                        raise ValueError("invalid bounded Critical finding field")
                    row[field] = value
                if not row["VulnerabilityID"] or not row["PkgName"]:
                    raise ValueError("Critical finding identity missing")
                row["owner_disposition"] = "PENDING"
                critical.append(row)
    return critical


def collect(
    source: str, app: Path, backup: Path, native: Path, package: Path, output: Path
) -> dict:
    release_package.verify(package)
    candidates = release_manifest.build(source, app, backup, package)
    output.mkdir(mode=0o700)
    for path in sorted(package.iterdir()):
        if path.name != "SHA256SUMS":
            raw = oci_index._read_regular(str(path), MAX_REPORT_BYTES)
            (output / path.name).write_bytes(raw)
    rows = {}
    for kind in ("app", "backup"):
        for architecture in ("amd64", "arm64"):
            name = f"{kind}-{architecture}"
            expected = candidates["images"][kind]["platforms"]["linux/" + architecture]
            directory = native / ("native-" + name)
            scan_raw, scan = _read(directory / "advisories.json")
            critical = _scan(scan, expected["config"], architecture)
            sbom_raw, sbom = _read(directory / "sbom.cdx.json")
            if (
                sbom.get("bomFormat") != "CycloneDX"
                or not isinstance(sbom.get("components"), list)
                or not 1 <= len(sbom["components"]) <= MAX_FINDINGS
            ):
                raise ValueError("missing or oversized independent SBOM components")
            row = {
                "child_digest": expected["manifest"],
                "config_digest": expected["config"],
                "architecture": "linux/" + architecture,
                "scanner_report_sha256": hashlib.sha256(scan_raw).hexdigest(),
                "independent_sbom_sha256": hashlib.sha256(sbom_raw).hexdigest(),
                "independent_sbom_image_binding_verified": False,
                "sbom_semantic_completeness_verified": False,
                "fixable_high_critical": 0,
                "residual_critical": critical,
            }
            (output / (name + ".advisories.json")).write_bytes(scan_raw)
            (output / (name + ".sbom.cdx.json")).write_bytes(sbom_raw)
            if kind == "backup":
                receipt_raw, receipt = _read(directory / "backup-import.json")
                if (
                    receipt.get("oci_child_digest") != expected["manifest"]
                    or receipt.get("config_digest") != expected["config"]
                    or receipt.get("expected_docker_image_id") != expected["config"]
                    or receipt.get("architecture") != "linux/" + architecture
                    or receipt.get("backup_restore_retention") != "passed"
                    or receipt.get("exact_config_image_id_verified") is not True
                ):
                    raise ValueError("native backup recovery receipt differs from exact child")
                (output / (name + ".recovery.json")).write_bytes(receipt_raw)
                row["backup_restore_retention"] = "passed"
                row["recovery_receipt_sha256"] = hashlib.sha256(receipt_raw).hexdigest()
            rows[name] = row
    report = {
        "schema_version": 1,
        "declared_source": source,
        "native_children": rows,
        "source_authenticated": False,
        "producer_authenticated": False,
        "residual_critical_approval": "PENDING",
        "published": False,
    }
    (output / "native-evidence.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )
    # The complete asset set has its own exact checksums; canonical manifest stays outside it.
    checksums = "".join(
        f"{release_package.checksum(path)}  {path.name}\n" for path in sorted(output.iterdir())
    )
    (output / "SHA256SUMS").write_text(checksums)
    release_package.verify(output)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    for name in ("app", "backup", "native", "package", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        collect(args.source, args.app, args.backup, args.native, args.package, args.output)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        parser.exit(1, f"release evidence refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
