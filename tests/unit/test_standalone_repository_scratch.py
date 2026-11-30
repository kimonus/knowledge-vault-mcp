"""Private scratch ownership is checked before consuming repository credentials."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "scratch", ["1000:1000:700", "1001:1000:700", "1000:1001:700", "1000:1000:770"]
)
def test_repository_refuses_scratch_drift_before_unpacking_stdin(tmp_path, scratch):
    tools = tmp_path / "tools"
    tools.mkdir()
    marker = tmp_path / "stdin-consumed"
    scripts = {
        "stat": '#!/bin/sh\nprintf "%s\\n" "$FIXTURE_SCRATCH"\n',
        "id": '#!/bin/sh\nprintf "1000\\n"\n',
        "tar": '#!/bin/sh\nprintf "invoked\\n" > "$FIXTURE_TAR_MARKER"\n',
        "restic": "#!/bin/sh\nexit 0\n",
    }
    for name, script in scripts.items():
        path = tools / name
        path.write_text(script)
        path.chmod(0o700)
    env = os.environ | {
        "PATH": str(tools),
        "FIXTURE_SCRATCH": scratch,
        "FIXTURE_TAR_MARKER": str(marker),
    }
    result = subprocess.run(  # noqa: S603  # Fixed repository script and synthetic local tools.
        ["/bin/bash", str(ROOT / "deploy/standalone/repository.sh"), "init"],
        env=env,
        input=b"synthetic credential archive",
        capture_output=True,
        check=False,
    )
    assert (result.returncode == 0) == (scratch == "1000:1000:700")
    assert marker.exists() == (scratch == "1000:1000:700")
