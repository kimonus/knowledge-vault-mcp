"""A zero exit status alone is not sufficient native runtime evidence."""

from pathlib import Path

import pytest

from scripts.ci.native_runtime_evidence import HISTORICAL, REQUIRED_TESTS, verify_junit


def report(path: Path, failed: str = "", missing: str = "") -> Path:
    cases = []
    for name in sorted(REQUIRED_TESTS):
        if name == missing:
            continue
        detail = "<skipped/>" if name == failed else ""
        cases.append(f'<testcase name="{name}">{detail}</testcase>')
    cases.append(f'<testcase name="{HISTORICAL}"><skipped/></testcase>')
    path.write_text("<testsuites><testsuite>" + "".join(cases) + "</testsuite></testsuites>")
    return path


def test_historical_reproducer_may_skip_but_required_tests_must_pass(tmp_path):
    path = report(tmp_path / "junit.xml")
    assert verify_junit(path) == sorted(REQUIRED_TESTS)
    required = sorted(REQUIRED_TESTS)[0]
    for kwargs in ({"failed": required}, {"missing": required}):
        with pytest.raises(ValueError):
            verify_junit(report(path, **kwargs))
    with pytest.raises(ValueError):
        verify_junit(tmp_path / "missing.xml")
