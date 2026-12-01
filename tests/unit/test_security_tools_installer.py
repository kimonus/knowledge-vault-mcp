"""Exercise native installer selection without downloading or executing upstream tools."""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/install_security_tools.sh"
PINS = {
    "amd64": [
        (
            "gitleaks/gitleaks",
            "v8.30.1",
            "gitleaks_8.30.1_linux_x64.tar.gz",
            "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
        ),
        (
            "hadolint/hadolint",
            "v2.15.1",
            "hadolint-linux-x86_64",
            "c7187db94eeeeca956519a6af171adc31453941a1e777961f6e680f697c8c507",
        ),
        (
            "aquasecurity/trivy",
            "v0.74.0",
            "trivy_0.74.0_Linux-64bit.tar.gz",
            "2ae6fe3ee734b7fdf11335663e18c75ea12dccc76062f09f164a3b0f8be4371a",
        ),
        (
            "anchore/syft",
            "v1.51.1",
            "syft_1.51.1_linux_amd64.tar.gz",
            "8fcb33017a0dc1058298c923c436d19dfa68ae93968e0b423248542e3afb9fc3",
        ),
        (
            "rhysd/actionlint",
            "v1.7.12",
            "actionlint_1.7.12_linux_amd64.tar.gz",
            "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8",
        ),
    ],
    "arm64": [
        (
            "gitleaks/gitleaks",
            "v8.30.1",
            "gitleaks_8.30.1_linux_arm64.tar.gz",
            "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080",
        ),
        (
            "hadolint/hadolint",
            "v2.15.1",
            "hadolint-linux-arm64",
            "f6198ef8090f404dbb771abfee086eb8c48ac177f30da7fd3510aca35b344b5d",
        ),
        (
            "aquasecurity/trivy",
            "v0.74.0",
            "trivy_0.74.0_Linux-ARM64.tar.gz",
            "b94ce1976bbf3c15b514b605ee88be7c6d94a29be2302847ff01cb794d47aad5",
        ),
        (
            "anchore/syft",
            "v1.51.1",
            "syft_1.51.1_linux_arm64.tar.gz",
            "a7fd2b784e6664acd44719270574f6cd8c6864fc2b1700bf9099bd1cccda7d7f",
        ),
        (
            "rhysd/actionlint",
            "v1.7.12",
            "actionlint_1.7.12_linux_arm64.tar.gz",
            "325e971b6ba9bfa504672e29be93c24981eeb1c07576d730e9f7c8805afff0c6",
        ),
    ],
}
TOOLS = ("gitleaks", "hadolint", "trivy", "syft", "actionlint")


def _environment(tmp_path: Path, architecture: str, *, host_os: str = "Linux") -> dict[str, str]:
    binary = tmp_path / "bin"
    binary.mkdir()
    fixture = tmp_path / "fixtures"
    fixture.mkdir()
    digests = {}
    for tool, (_, _, asset, digest) in zip(TOOLS, PINS.get(architecture, []), strict=False):
        content = f"fixture {architecture} {tool}\n".encode()
        if asset.endswith(".tar.gz"):
            with tarfile.open(fixture / asset, "w:gz") as archive:
                member = tarfile.TarInfo(tool)
                member.size, member.mode = len(content), 0o644
                archive.addfile(member, io.BytesIO(content))
            digests[tool + ".tar.gz"] = digest
        else:
            (fixture / asset).write_bytes(content)
            digests[tool] = digest
    # Real tar/install/chmod exercise fixture files. Only identity, transfer and hash output
    # are mocked: matching the exact official digest is required for every successful tool.
    mock = (
        f"#!{sys.executable}\n"
        "import json, os, pathlib, shutil, sys\n"
        "tool = pathlib.Path(sys.argv[0]).name\n"
        "if tool == 'uname':\n"
        "    print(os.environ['MOCK_OS' if sys.argv[1] == '-s' else 'MOCK_ARCH'])\n"
        "elif tool == 'curl':\n"
        "    url = sys.argv[sys.argv.index('--location') + 1]\n"
        "    target = sys.argv[sys.argv.index('--output') + 1]\n"
        "    with open(os.environ['MOCK_LOG'], 'a') as log: log.write(url + '\\n')\n"
        "    fixture = pathlib.Path(os.environ['MOCK_FIXTURES']) / url.rsplit('/', 1)[1]\n"
        "    shutil.copyfile(fixture, target)\n"
        "elif tool == 'sha256sum':\n"
        "    name = pathlib.Path(sys.argv[1]).name\n"
        "    digests = json.loads(os.environ['MOCK_DIGESTS'])\n"
        "    digest = '0' * 64 if os.environ.get('MOCK_CORRUPT') == name else digests[name]\n"
        "    print(digest + '  ' + sys.argv[1])\n"
    )
    for name in ("uname", "curl", "sha256sum"):
        (binary / name).write_text(mock)
        (binary / name).chmod(0o755)
    return os.environ | {
        "PATH": str(binary) + os.pathsep + os.environ["PATH"],
        "MOCK_OS": host_os,
        "MOCK_ARCH": architecture,
        "MOCK_LOG": str(tmp_path / "downloads"),
        "MOCK_FIXTURES": str(fixture),
        "MOCK_DIGESTS": json.dumps(digests),
    }


@pytest.mark.parametrize("machine", ["x86_64", "amd64", "aarch64", "arm64"])
def test_native_assets_use_exact_pins_without_network(tmp_path: Path, machine: str) -> None:
    architecture = "amd64" if machine in ("x86_64", "amd64") else "arm64"
    env = _environment(tmp_path, architecture)
    env["MOCK_ARCH"] = machine
    destination = tmp_path / "installed"
    result = subprocess.run(  # noqa: S603 - fixed script, mocked network
        ["/bin/sh", str(SCRIPT), str(destination)], env=env, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "downloads").read_text().splitlines() == [
        f"https://github.com/{repo}/releases/download/{version}/{asset}"
        for repo, version, asset, _ in PINS[architecture]
    ]
    assert {path.name for path in destination.iterdir()} == set(TOOLS)
    for tool in TOOLS:
        path = destination / tool
        assert path.stat().st_mode & 0o777 == 0o755
        assert path.read_text() == f"fixture {architecture} {tool}\n"


@pytest.mark.parametrize(("host_os", "machine"), [("Linux", "riscv64"), ("Darwin", "arm64")])
def test_unsupported_host_refuses_before_files_or_downloads(
    tmp_path: Path, host_os: str, machine: str
) -> None:
    env = _environment(tmp_path, machine, host_os=host_os)
    destination = tmp_path / "installed"
    result = subprocess.run(  # noqa: S603 - fixed script, mocked network
        ["/bin/sh", str(SCRIPT), str(destination)], env=env, capture_output=True, check=False
    )
    assert result.returncode != 0
    assert b"native Linux amd64 or arm64" in result.stderr
    assert not destination.exists()
    assert not (tmp_path / "downloads").exists()


@pytest.mark.parametrize("architecture", ["amd64", "arm64"])
def test_bad_checksum_stops_before_installation(tmp_path: Path, architecture: str) -> None:
    env = _environment(tmp_path, architecture)
    env["MOCK_CORRUPT"] = "gitleaks.tar.gz"
    destination = tmp_path / "installed"
    result = subprocess.run(  # noqa: S603 - fixed script, mocked network
        ["/bin/sh", str(SCRIPT), str(destination)], env=env, capture_output=True, check=False
    )
    assert result.returncode != 0
    assert list(destination.iterdir()) == []
    assert len((tmp_path / "downloads").read_text().splitlines()) == 1
