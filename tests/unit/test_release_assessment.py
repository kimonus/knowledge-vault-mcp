import copy
import datetime as dt
import json

import pytest
import test_release_evidence
from scripts.ci import (
    oci_index,
    release_evidence,
    release_manifest,
)
from scripts.ci import release_assessment as assessment
from test_release_evidence import SOURCE

TODAY = dt.date(2026, 12, 3)
evidence = test_release_evidence.evidence


@pytest.fixture
def reports(evidence):
    layouts, native, package, output = evidence
    original = release_manifest.build(SOURCE, *layouts, package)
    for kind in ("app", "backup"):
        for arch in ("amd64", "arm64"):
            directory = native / f"native-{kind}-{arch}"
            path = directory / "advisories.json"
            document = json.loads(path.read_text())
            document["Results"][0]["Vulnerabilities"][0]["Status"] = "affected"
            path.write_text(json.dumps(document))
            path = directory / "sbom.cdx.json"
            document = json.loads(path.read_text())
            document["metadata"] = {
                "component": {
                    "type": "container",
                    "version": original["images"][kind]["platforms"][f"linux/{arch}"]["manifest"],
                },
                "tools": {
                    "components": [
                        {
                            "type": "application",
                            "author": "anchore",
                            "name": "syft",
                            "version": "1.51.1",
                        }
                    ]
                },
            }
            path.write_text(json.dumps(document))
    release_evidence.collect(SOURCE, *layouts, native, package, output)
    manifest = output.parent / "manifest.json"
    manifest.write_bytes(
        release_manifest.canonical(release_manifest.build(SOURCE, *layouts, output))
    )
    return manifest, oci_index._sha256(manifest.read_bytes()), output


def pending(reports):
    path, digest, assets = reports
    return assessment.template(path, digest, SOURCE, assets)


def complete(document):
    document = copy.deepcopy(document)
    for item in document["assessments"]:
        item["review"].update(
            state="COMPLETE",
            owner_identity="synthetic-reviewer@example.invalid",
            decision="accept-residual-risk",
            reason="Synthetic per-finding fixture rationale only",
            vendor_status="synthetic affected status",
            vendor_url="https://vendor.invalid/advisory",
            reachability_evidence=[
                {
                    "url": "https://evidence.invalid/immutable/report",
                    "digest": "sha256:" + "a" * 64,
                    "explanation": "Synthetic call graph fixture evidence only",
                }
            ],
            recheck_condition="Recheck on any image or vendor status change",
            reviewed_on="2026-12-02",
            expires_on="2026-12-10",
        )
    return document


def test_exact_declared_binding_and_complete_structure_never_authenticates(reports):
    template = pending(reports)
    assert len(template["assessments"]) == 4
    assert all(item["review"]["state"] == "PENDING" for item in template["assessments"])
    result = assessment.validate(complete(template), template, TODAY)
    assert result["assessment_structure_complete"] is True
    assert (
        result["production_gate_cleared"]
        is result["owner_approval_authenticated"]
        is result["source_authenticated"]
        is False
    )
    _, bindings = assessment.context(reports[0], reports[1], SOURCE, reports[2])
    assert len(bindings) == 4
    assert all(
        row["declared_subject_metadata_verified"]
        and not row["semantic_completeness_verified"]
        and not row["producer_authenticated"]
        for row in bindings.values()
    )


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "wrong-child",
        "config-substitution",
        "tool-name",
        "tool-version",
        "tool-author",
        "empty",
        "component-type",
        "tool-list",
    ],
)
def test_declared_sbom_contract_refuses_missing_wrong_or_substituted_metadata(reports, case):
    _, bindings = assessment.context(reports[0], reports[1], SOURCE, reports[2])
    child = bindings["app-amd64"]["declared_child_digest"]
    document = json.loads((reports[2] / "app-amd64.sbom.cdx.json").read_text())
    if case == "missing":
        del document["metadata"]
    elif case in {"wrong-child", "config-substitution"}:
        manifest = json.loads(reports[0].read_text())
        platform = manifest["images"]["app"]["platforms"]
        document["metadata"]["component"]["version"] = (
            platform["linux/arm64"]["manifest"]
            if case == "wrong-child"
            else platform["linux/amd64"]["config"]
        )
    elif case.startswith("tool-") and case != "tool-list":
        document["metadata"]["tools"]["components"][0][case[5:]] = "wrong"
    elif case == "tool-list":
        document["metadata"]["tools"] = []
    elif case == "empty":
        document["components"] = []
    else:
        document["metadata"]["component"]["type"] = "application"
    with pytest.raises(ValueError):
        assessment.sbom_binding(document, child)


@pytest.mark.parametrize(
    "case",
    [
        "pending",
        "missing",
        "duplicate",
        "blanket",
        "source",
        "manifest",
        "scan",
        "child",
        "config",
        "package",
        "version",
        "status",
        "expired",
        "future",
        "too-long",
        "date-format",
        "owner",
        "decision",
        "reason",
        "vendor",
        "evidence",
        "recheck",
        "extra",
        "boolean-schema",
    ],
)
def test_incomplete_stale_crosswired_or_blanket_review_refused(reports, case):
    expected = pending(reports)
    document = complete(expected)
    item = document["assessments"][0]
    review, binding = item["review"], item["binding"]
    if case == "pending":
        document = expected
    elif case == "missing":
        document["assessments"].pop()
    elif case == "duplicate":
        document["assessments"][1] = copy.deepcopy(item)
    elif case == "blanket":
        item["binding"] = {"finding": "*"}
    elif case in {"source", "manifest"}:
        document["declared_source" if case == "source" else "manifest_digest"] = "b" * 40
    elif case in {"scan", "child", "config"}:
        binding[case + "_digest"] = "sha256:" + "f" * 64
    elif case in {"package", "version", "status"}:
        binding["finding"][
            {"package": "PkgName", "version": "InstalledVersion", "status": "Status"}[case]
        ] = "substituted"
    elif case == "expired":
        review["expires_on"] = TODAY.isoformat()
    elif case == "future":
        review["reviewed_on"] = "2026-12-04"
    elif case == "too-long":
        review["expires_on"] = "2027-01-03"
    elif case == "date-format":
        review["expires_on"] = "20261210"
    elif case in {"owner", "reason", "recheck"}:
        review[
            {"owner": "owner_identity", "reason": "reason", "recheck": "recheck_condition"}[case]
        ] = ""
    elif case == "decision":
        review["decision"] = "all-clear"
    elif case == "vendor":
        review["vendor_url"] = "http://vendor.invalid/"
    elif case == "evidence":
        review["reachability_evidence"] = []
    elif case == "extra":
        review["approved"] = True
    else:
        document["schema_version"] = True
    with pytest.raises(ValueError):
        assessment.validate(document, expected, TODAY)


@pytest.mark.parametrize("case", ["scan-bytes", "sbom-bytes", "source", "digest"])
def test_pinned_input_replay_and_report_tampering_refused(reports, case):
    path, digest, assets = reports
    source = SOURCE
    if case.endswith("bytes"):
        name = "app-amd64." + ("advisories.json" if case == "scan-bytes" else "sbom.cdx.json")
        report = assets / name
        report.write_bytes(report.read_bytes() + b" ")
    elif case == "source":
        source = "b" * 40
    else:
        digest = "sha256:" + "f" * 64
    with pytest.raises(ValueError):
        assessment.template(path, digest, source, assets)


@pytest.mark.parametrize("suffix", ["advisories.json", "sbom.cdx.json"])
def test_architecture_substitution_refused_even_when_manifest_repins_substituted_report(
    reports, suffix
):
    path, _, assets = reports
    wrong = (assets / ("app-arm64." + suffix)).read_bytes()
    target = "app-amd64." + suffix
    (assets / target).write_bytes(wrong)
    manifest = json.loads(path.read_text())
    manifest["artifacts"][target] = {"digest": oci_index._sha256(wrong), "size": len(wrong)}
    path.write_bytes(release_manifest.canonical(manifest))
    with pytest.raises(ValueError):
        assessment.template(path, oci_index._sha256(path.read_bytes()), SOURCE, assets)
