import copy

import pytest
from scripts.ci.release_zero_critical import require_zero_critical


@pytest.fixture
def report():
    return {
        "ArtifactType": "container_image",
        "Metadata": {
            "ImageID": "sha256:abc",
            "ImageConfig": {"os": "linux", "architecture": "amd64"},
        },
        "Results": [{"Vulnerabilities": []}],
    }


def test_clean_report_passes(report):
    require_zero_critical(report, "sha256:abc", "amd64")


@pytest.mark.parametrize("status", ["affected", "will_not_fix", "fixed"])
def test_every_critical_is_rejected_even_without_a_fix(report, status):
    report["Results"][0]["Vulnerabilities"].append(
        {
            "Severity": "CRITICAL",
            "Status": status,
            "FixedVersion": "",
            "VulnerabilityID": "CVE-test",
            "PkgName": "test",
        }
    )
    with pytest.raises(ValueError, match="Critical"):
        require_zero_critical(report, "sha256:abc", "amd64")


def test_existing_fixable_high_gate_is_preserved(report):
    report["Results"][0]["Vulnerabilities"].append({"Severity": "HIGH", "FixedVersion": "2"})
    with pytest.raises(ValueError, match="fixable"):
        require_zero_critical(report, "sha256:abc", "amd64")


@pytest.mark.parametrize("mutation", ["identity", "architecture", "empty", "severity"])
def test_rejects_mismatched_or_incomplete_report(report, mutation):
    report = copy.deepcopy(report)
    if mutation == "identity":
        report["Metadata"]["ImageID"] = "sha256:other"
    elif mutation == "architecture":
        report["Metadata"]["ImageConfig"]["architecture"] = "arm64"
    elif mutation == "empty":
        report["Results"] = []
    else:
        report["Results"][0]["Vulnerabilities"].append({"Severity": "critical"})
    with pytest.raises(ValueError):
        require_zero_critical(report, "sha256:abc", "amd64")
