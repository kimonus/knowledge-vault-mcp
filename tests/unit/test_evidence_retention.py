from pathlib import Path

import pytest
from scripts.ci.evidence_retention import inventory


def test_inventory_detects_modified_missing_and_extra_evidence(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    item = evidence / "original.zip"
    item.write_bytes(b"original")
    original = inventory(evidence)
    item.write_bytes(b"modified")
    assert inventory(evidence) != original
    item.write_bytes(b"original")
    assert inventory(evidence) == original
    (evidence / "extra").write_bytes(b"extra")
    assert inventory(evidence) != original
    item.unlink()
    assert inventory(evidence) != original


def test_inventory_refuses_links_and_empty_roots(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty"):
        inventory(tmp_path)
    (tmp_path / "unsafe").symlink_to("/etc/hosts")
    with pytest.raises(ValueError, match="regular"):
        inventory(tmp_path)
