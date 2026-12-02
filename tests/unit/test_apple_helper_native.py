"""Failure receipts must not claim cleanup while a built image can remain.

Run the real collector entry point against a synthetic subprocess boundary;
these cases never invoke Docker or build an image.
"""

import json
import platform
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "a" * 40
IMAGE = "sha256:" + "b" * 64
ALLOCATION = "c" * 32


@pytest.mark.parametrize(
    ("failure", "cleanup_verified"),
    [
        ("expected-image-mismatch", True),
        ("failed-build-with-id", True),
        ("timedout-build-with-id", True),
        ("failed-inspect-once", True),
        ("foreign-image-allocation", False),
        ("failed-build-without-id", False),
        ("engine-changed", False),
        ("image-in-use", False),
    ],
)
def test_image_cleanup_after_interrupted_or_rejected_build(
    tmp_path, monkeypatch, failure, cleanup_verified
):
    output = tmp_path / "evidence"
    calls = []
    built = False
    inspections = 0
    for key in (
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_TLS",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
        "DOCKER_CONFIG",
        "DOCKER_DEFAULT_PLATFORM",
        "BUILDX_BUILDER",
        "BUILDKIT_HOST",
        "CONTAINER_HOST",
        "CONTAINER_CONNECTION",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in {
        "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "KV_REPOSITORY_VISIBILITY": "public",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(Path, "is_socket", lambda _path: True)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=6 * 1024**3))

    def check_output(argv, **kwargs):
        nonlocal inspections
        calls.append(argv)
        if argv == ["/usr/bin/git", "rev-parse", "HEAD"]:
            return SOURCE + "\n"
        if argv == ["/usr/bin/git", "status", "--porcelain", "--untracked-files=no"]:
            return b""
        assert argv[:3] == ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
        command = argv[3:]
        if command == ["info", "--format", "{{json .}}"]:
            return json.dumps(
                {
                    "ID": "other-engine" if built and failure == "engine-changed" else "engine",
                    "OSType": "linux",
                    "Architecture": "amd64",
                    "ServerVersion": "28.0.0",
                    "MemTotal": 3 * 1024**3,
                    "NCPU": 2,
                    "DockerRootDir": str(tmp_path),
                }
            ).encode()
        if command == ["image", "inspect", IMAGE]:
            inspections += 1
            if inspections == 1 and failure == "failed-inspect-once":
                raise subprocess.CalledProcessError(1, argv)
            return json.dumps(
                [
                    {
                        "Id": IMAGE,
                        "Architecture": "amd64",
                        "Os": "linux",
                        "Config": {
                            "Labels": {
                                "io.knowledge-vault.review": "task0018-helper-ci",
                                "io.knowledge-vault.test-allocation": (
                                    "d" * 32
                                    if failure == "foreign-image-allocation"
                                    else ALLOCATION
                                ),
                                "org.opencontainers.image.revision": SOURCE,
                            }
                        },
                    }
                ]
            ).encode()
        if command == ["ps", "--all", "--quiet", "--filter", "ancestor=" + IMAGE]:
            return b"consumer\n" if failure == "image-in-use" else b""
        if command == ["image", "rm", IMAGE]:
            return IMAGE.encode()
        pytest.fail(f"Unexpected command: {command}")

    def build(argv, **kwargs):
        nonlocal built
        calls.append(argv)
        assert argv[:4] == ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "build"]
        built = True
        if failure != "failed-build-without-id":
            (output / "image-id").write_text(IMAGE)
        if failure in {"failed-build-with-id", "failed-build-without-id"}:
            raise subprocess.CalledProcessError(1, argv)
        if failure == "timedout-build-with-id":
            raise subprocess.TimeoutExpired(argv, 600)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "check_output", check_output)
    monkeypatch.setattr(subprocess, "run", build)
    # All cases stop before runtime setup, either in build/inspection or at the
    # expected-image check. Cleanup must use the actual built ID, never this pin.
    expected = (
        IMAGE
        if failure in {"failed-inspect-once", "foreign-image-allocation"}
        else ("sha256:" + "e" * 64)
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "apple_helper_native.py",
            "--source",
            SOURCE,
            "--arch",
            "amd64",
            "--output",
            str(output),
            "--allocation",
            ALLOCATION,
            "--image-id",
            expected,
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(ROOT / "scripts/ci/apple_helper_native.py"), run_name="__main__")
    assert stopped.value.code == 1
    receipt = json.loads((output / "helper-linux-contract.json").read_text())
    assert receipt["status"] == "FAILED" and receipt["actual_runtime_contracts"] == []
    assert receipt["owned_cleanup_verified"] is cleanup_verified
    assert (receipt["cleanup_error_type"] is None) is cleanup_verified
    removals = [argv for argv in calls if argv[3:5] == ["image", "rm"]]
    assert removals == (
        [["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "image", "rm", IMAGE]]
        if cleanup_verified
        else []
    )
