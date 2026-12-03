"""Exact local dashboard graph and prepublication advisory/source controls."""

import copy
import io
import json
import tarfile
from types import SimpleNamespace

import pytest
from scripts.ci import native_oci_layout, release_dashboard, release_manifest, release_trust
from test_release_candidate import native_export


@pytest.fixture
def dashboard(tmp_path):
    source = "a" * 40
    archive = tmp_path / "dashboard.tar"
    native_export(
        archive,
        "amd64",
        labels={
            "org.opencontainers.image.revision": source,
            "org.opencontainers.image.source": "https://github.com/kimonus/knowledge-vault-mcp",
        },
    )
    layout = tmp_path / "layout"
    report = native_oci_layout.materialize(archive, "amd64", layout)
    scan = {
        "ArtifactType": "container_image",
        "Metadata": {
            "ImageID": report["config_digest"],
            "ImageConfig": {"os": "linux", "architecture": "amd64"},
        },
        "Results": [{"Vulnerabilities": []}],
    }
    return SimpleNamespace(layout=layout, report=report, policy={"source": source}, scan=scan)


def test_actual_dashboard_config_graph_and_declared_source_match(dashboard):
    item = dashboard
    release_dashboard.configuration(item.layout, item.report, item.policy)
    release_dashboard.scan(item.scan, item.report["config_digest"])


@pytest.mark.parametrize("failure", ["source", "config-subject", "actual-config", "layer"])
def test_dashboard_source_config_or_graph_substitution_refuses(dashboard, failure):
    item = dashboard
    if failure == "source":
        item.policy["source"] = "f" * 40
    elif failure == "config-subject":
        item.report["config_digest"] = "sha256:" + "f" * 64
    elif failure == "actual-config":
        (item.layout / "blobs/sha256" / item.report["config_digest"][7:]).write_bytes(b"corrupt")
    else:
        blobs = item.layout / "blobs/sha256"
        child = json.loads((blobs / item.report["child_digest"][7:]).read_bytes())
        (blobs / child["layers"][0]["digest"][7:]).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        release_dashboard.configuration(item.layout, item.report, item.policy)


@pytest.mark.parametrize("severity,fixed", [("CRITICAL", ""), ("CRITICAL", "2.0"), ("HIGH", "2.0")])
def test_dashboard_refuses_unfixed_critical_and_fixable_high_before_publication(
    dashboard, severity, fixed
):
    item = dashboard
    document = copy.deepcopy(item.scan)
    document["Results"][0]["Vulnerabilities"] = [
        {
            "VulnerabilityID": "CVE-synthetic",
            "PkgName": "synthetic",
            "InstalledVersion": "1.0",
            "Severity": severity,
            "FixedVersion": fixed,
        }
    ]
    with pytest.raises(ValueError):
        release_dashboard.scan(document, item.report["config_digest"])


def test_dashboard_cannot_transfer_clean_scan_to_another_config(dashboard):
    with pytest.raises(ValueError, match="identity differs"):
        release_dashboard.scan(dashboard.scan, "sha256:" + "f" * 64)


@pytest.mark.parametrize("case", ["valid", "override", "whiteout", "symlink", "traversal"])
def test_frontend_inventory_is_read_from_exact_bounded_oci_overlay(tmp_path, case):
    blobs = tmp_path / "blobs/sha256"
    blobs.mkdir(parents=True)
    target = "usr/share/knowledge-vault-dashboard/frontend.sbom.json"
    sbom = {
        "bomFormat": "CycloneDX",
        "components": [{"name": name} for name in ("react", "react-dom", "react-router-dom")],
    }
    raw = release_manifest.canonical(sbom)
    layers = []

    def store(content):
        digest = release_trust.digest(content)
        (blobs / digest[7:]).write_bytes(content)
        return digest

    def layer(entries):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            for name, content, symbolic in entries:
                member = tarfile.TarInfo(name)
                member.size = len(content)
                if symbolic:
                    member.type, member.linkname, member.size = tarfile.SYMTYPE, "unrelated", 0
                archive.addfile(member, io.BytesIO(content))
        layers.append({"digest": store(stream.getvalue())})

    layer([(target, raw, False)])
    expected = raw
    if case == "override":
        sbom["version"] = 2
        expected = release_manifest.canonical(sbom)
        layer([(target, expected, False)])
    elif case == "whiteout":
        layer([("usr/share/knowledge-vault-dashboard/.wh.frontend.sbom.json", b"", False)])
    elif case == "symlink":
        layer([("usr/share/knowledge-vault-dashboard", b"", True)])
    elif case == "traversal":
        layer([("../escape", b"", False)])
    digest = store(release_manifest.canonical({"layers": layers}))
    if case in {"valid", "override"}:
        assert release_dashboard.frontend_sbom(tmp_path, {"child_digest": digest}) == expected
    else:
        with pytest.raises(ValueError):
            release_dashboard.frontend_sbom(tmp_path, {"child_digest": digest})


@pytest.mark.parametrize("severity,fixed", [("CRITICAL", ""), ("CRITICAL", "2.0"), ("HIGH", "2.0")])
def test_frontend_advisories_refuse_critical_or_fixable_high(severity, fixed):
    with pytest.raises(ValueError):
        release_dashboard.frontend_scan(
            {"Results": [{"Vulnerabilities": [{"Severity": severity, "FixedVersion": fixed}]}]}
        )


def test_frontend_report_is_required_and_clean_report_accepts():
    release_dashboard.frontend_scan({"Results": [{"Vulnerabilities": []}]})
    with pytest.raises(ValueError):
        release_dashboard.frontend_scan({"Results": []})
