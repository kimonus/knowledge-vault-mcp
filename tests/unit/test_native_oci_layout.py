"""Complete native scan layouts preserve export bytes without general tar extraction."""

import io
import json
import tarfile

import pytest
from scripts.ci import native_oci_layout, oci_index, release_candidate
from test_release_candidate import native_export


@pytest.mark.parametrize("architecture", ["amd64", "arm64"])
def test_native_scanner_directory_preserves_all_original_bytes_and_graph(tmp_path, architecture):
    archive_path = tmp_path / "native.tar"
    native_export(archive_path, architecture)
    output = tmp_path / "layout"
    result = native_oci_layout.materialize(archive_path, architecture, output)
    with tarfile.open(archive_path, "r:") as archive:
        names = {member.name for member in archive if member.isfile()}
        assert names == {
            str(path.relative_to(output)) for path in output.rglob("*") if path.is_file()
        }
        for name in names:
            assert (output / name).read_bytes() == archive.extractfile(name).read()
    assert output.stat().st_mode & 0o777 == 0o700
    assert result["architecture"] == "linux/" + architecture
    assert result["published"] is result["source_authenticated"] is False
    assert len(result["predicates"]) == 2
    root = json.loads((output / "index.json").read_bytes())
    assert root["manifests"][0]["digest"] == result["index_digest"]
    # Native opt-in does not relax the existing default two-platform release contract.
    index = output / "blobs/sha256" / result["index_digest"][7:]
    with pytest.raises(oci_index.IndexError, match="missing required platform"):
        oci_index.verify_integrity(str(index), result["index_digest"], str(output / "blobs/sha256"))
    with pytest.raises(FileExistsError):
        native_oci_layout.materialize(archive_path, architecture, output)


@pytest.mark.parametrize("case", ["config", "sbom", "missing_layer", "corrupt", "traversal"])
def test_native_scanner_directory_rejects_bad_graph_before_entrypoint(tmp_path, case):
    native_export(tmp_path / "native.tar", "arm64", case=case)
    with pytest.raises((ValueError, OSError)):
        native_oci_layout.materialize(tmp_path / "native.tar", "arm64", tmp_path / "layout")
    assert not (tmp_path / "layout/index.json").exists()
    assert not (tmp_path / "layout/oci-layout").exists()
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "duplicate", "directory", "absolute"])
def test_native_scanner_directory_refuses_unsafe_or_duplicate_tar_members(tmp_path, kind):
    archive_path = tmp_path / "native.tar"
    native_export(archive_path, "amd64")
    with tarfile.open(archive_path, "a") as archive:
        item = tarfile.TarInfo("index.json" if kind == "duplicate" else "unexpected")
        if kind == "symlink":
            item.type, item.linkname = tarfile.SYMTYPE, "/etc/passwd"
        elif kind == "hardlink":
            item.type, item.linkname = tarfile.LNKTYPE, "index.json"
        elif kind == "directory":
            item.type = tarfile.DIRTYPE
        elif kind == "absolute":
            item.name = "/outside"
        archive.addfile(item, io.BytesIO())
    with pytest.raises(ValueError):
        native_oci_layout.materialize(archive_path, "amd64", tmp_path / "layout")
    assert not (tmp_path / "layout/index.json").exists()


@pytest.mark.parametrize("case", ["member_count", "export_bytes", "wrong_arch", "unsupported_arch"])
def test_native_scanner_directory_limits_and_architecture_fail_closed(tmp_path, monkeypatch, case):
    native_export(tmp_path / "native.tar", "amd64")
    expected = "amd64"
    if case == "member_count":
        monkeypatch.setattr("scripts.ci.oci_archive.MAX_MEMBERS", 1)
    elif case == "export_bytes":
        monkeypatch.setattr(release_candidate, "MAX_EXPORT_BYTES", 1)
    elif case == "wrong_arch":
        expected = "arm64"
    else:
        expected = "riscv64"
    with pytest.raises(ValueError):
        native_oci_layout.materialize(tmp_path / "native.tar", expected, tmp_path / "layout")
    assert not (tmp_path / "layout/index.json").exists()


def test_native_platform_opt_in_refuses_missing_or_unsupported_policy(tmp_path):
    native_export(tmp_path / "native.tar", "amd64")
    output = tmp_path / "layout"
    result = native_oci_layout.materialize(tmp_path / "native.tar", "amd64", output)
    index = output / "blobs/sha256" / result["index_digest"][7:]
    for required in (frozenset(), frozenset({"linux/riscv64"}), frozenset({"linux/arm64"})):
        with pytest.raises(oci_index.IndexError):
            oci_index.verify_integrity(
                str(index),
                result["index_digest"],
                str(output / "blobs/sha256"),
                expected_platforms=required,
            )


def test_missing_attestation_config_is_refused_even_when_subject_checks_pass(tmp_path):
    archive_path = tmp_path / "native.tar"
    native_export(archive_path, "amd64")
    with tarfile.open(archive_path) as archive:
        files = {member.name: archive.extractfile(member).read() for member in archive}
    root = json.loads(files["index.json"])
    index = json.loads(files["blobs/sha256/" + root["manifests"][0]["digest"][7:]])
    attestation = json.loads(files["blobs/sha256/" + index["manifests"][1]["digest"][7:]])
    del files["blobs/sha256/" + attestation["config"]["digest"][7:]]
    with tarfile.open(tmp_path / "missing.tar", "w") as archive:
        for name, value in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    with pytest.raises(OSError):
        native_oci_layout.materialize(tmp_path / "missing.tar", "amd64", tmp_path / "layout")
    assert not (tmp_path / "layout/index.json").exists()
