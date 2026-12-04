import json

import pytest
from scripts.ci import release_evidence, release_manifest, release_package
from scripts.ci.release_candidate import assemble
from test_release_candidate import native_export

SOURCE = "a" * 40


@pytest.fixture
def evidence(tmp_path):
    for architecture in ("amd64", "arm64"):
        native_export(tmp_path / f"{architecture}.tar", architecture)
    layouts = []
    for kind in ("app", "backup"):
        layout = tmp_path / kind
        assemble(tmp_path / "amd64.tar", tmp_path / "arm64.tar", layout)
        layouts.append(layout)
    package = tmp_path / "package"
    package.mkdir()
    (package / "standalone.tar.gz").write_bytes(b"synthetic source archive")
    (package / "SHA256SUMS").write_text(
        release_package.checksum(package / "standalone.tar.gz") + "  standalone.tar.gz\n"
    )
    manifest = release_manifest.build(SOURCE, *layouts, package)
    native = tmp_path / "native"
    native.mkdir()
    for kind in ("app", "backup"):
        for architecture in ("amd64", "arm64"):
            expected = manifest["images"][kind]["platforms"]["linux/" + architecture]
            directory = native / f"native-{kind}-{architecture}"
            directory.mkdir()
            (directory / "advisories.json").write_text(
                json.dumps(
                    {
                        "ArtifactType": "container_image",
                        "Metadata": {
                            "ImageID": expected["config"],
                            "ImageConfig": {"os": "linux", "architecture": architecture},
                        },
                        "Results": [
                            {
                                "Vulnerabilities": [
                                    {
                                        "VulnerabilityID": "CVE-synthetic",
                                        "PkgName": "synthetic-package",
                                        "InstalledVersion": "1.0",
                                        "Severity": "CRITICAL",
                                        "FixedVersion": "",
                                    }
                                ]
                            }
                        ],
                    }
                )
            )
            (directory / "sbom.cdx.json").write_text(
                json.dumps(
                    {"bomFormat": "CycloneDX", "components": [{"name": "synthetic-package"}]}
                )
            )
            if kind == "backup":
                (directory / "backup-import.json").write_text(
                    json.dumps(
                        {
                            "oci_child_digest": expected["manifest"],
                            "config_digest": expected["config"],
                            "expected_docker_image_id": expected["config"],
                            "architecture": "linux/" + architecture,
                            "backup_restore_retention": "passed",
                            "exact_config_image_id_verified": True,
                        }
                    )
                )
    return layouts, native, package, tmp_path / "release-assets"


def test_complete_final_assets_are_checksummed_and_match_exact_child_receipts(evidence):
    layouts, native, package, output = evidence
    result = release_evidence.collect(SOURCE, *layouts, native, package, output)
    release_package.verify(output)
    release_package.verify(package)  # Original source package inventory remains unchanged.
    assert len(result["native_children"]) == 4
    assert result["source_authenticated"] is result["producer_authenticated"] is False
    for name, child in result["native_children"].items():
        assert child["fixable_high_critical"] == 0
        assert child["independent_sbom_image_binding_verified"] is False
        assert child["residual_critical"][0]["owner_disposition"] == "PENDING"
        if name.startswith("backup"):
            assert child["backup_restore_retention"] == "passed"
    manifest = release_manifest.build(SOURCE, *layouts, output)
    assert "native-evidence.json" in manifest["artifacts"]
    assert "backup-arm64.recovery.json" in manifest["artifacts"]
    (output / "backup-arm64.recovery.json").write_text("changed")
    with pytest.raises(ValueError):
        release_package.verify(output)


@pytest.mark.parametrize(
    "case",
    [
        "image",
        "architecture",
        "fixable_high",
        "fixable_critical",
        "results",
        "fixed_type",
        "severity",
        "empty_sbom",
        "receipt",
        "receipt_config",
        "receipt_pass",
    ],
)
def test_invalid_or_unbound_native_evidence_is_never_accepted(evidence, case):
    layouts, native, package, output = evidence
    directory = native / "native-backup-arm64"
    path = directory / "advisories.json"
    document = json.loads(path.read_text())
    if case == "image":
        document["Metadata"]["ImageID"] = "sha256:" + "b" * 64
    elif case == "architecture":
        document["Metadata"]["ImageConfig"]["architecture"] = "amd64"
    elif case in {"fixable_high", "fixable_critical"}:
        finding = document["Results"][0]["Vulnerabilities"][0]
        finding.update(
            Severity="HIGH" if case == "fixable_high" else "CRITICAL", FixedVersion="2.0"
        )
    elif case == "results":
        document["Results"] = []
    elif case == "fixed_type":
        document["Results"][0]["Vulnerabilities"][0]["FixedVersion"] = None
    elif case == "severity":
        document["Results"][0]["Vulnerabilities"][0]["Severity"] = "critical"
    elif case == "empty_sbom":
        (directory / "sbom.cdx.json").write_text('{"bomFormat":"CycloneDX","components":[]}')
    else:
        receipt_path = directory / "backup-import.json"
        receipt = json.loads(receipt_path.read_text())
        key = {
            "receipt": "oci_child_digest",
            "receipt_config": "expected_docker_image_id",
            "receipt_pass": "backup_restore_retention",
        }[case]
        receipt[key] = "wrong"
        receipt_path.write_text(json.dumps(receipt))
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        release_evidence.collect(SOURCE, *layouts, native, package, output)
    assert not (output / "native-evidence.json").exists()


def test_evidence_has_bounded_reports_and_refuses_existing_destination(evidence, monkeypatch):
    layouts, native, package, output = evidence
    output.mkdir()
    with pytest.raises(FileExistsError):
        release_evidence.collect(SOURCE, *layouts, native, package, output)
    output.rmdir()
    monkeypatch.setattr(release_evidence, "MAX_REPORT_BYTES", 4)
    with pytest.raises(ValueError):
        release_evidence.collect(SOURCE, *layouts, native, package, output)
