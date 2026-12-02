"""Keep the native candidate producer pinned and isolated from publication authority."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_native_rehearsal_reuses_existing_pinned_producer_without_publication():
    def workflow(name):
        return yaml.load(
            (ROOT / ".github/workflows" / name).read_text(),
            Loader=yaml.BaseLoader,  # noqa: S506 - BaseLoader only creates scalar strings
        )

    rehearsal = workflow("release-rehearsal.yml")
    baseline = workflow("ci.yml")["jobs"]["multiarch-archive"]
    native = rehearsal["jobs"]["native"]
    assert rehearsal["permissions"] == {"contents": "read"}
    assert set(native["strategy"]["matrix"]["arch"]) == {"amd64", "arm64"}
    assert set(native["strategy"]["matrix"]["kind"]) == {"app", "backup"}
    builder = next(
        step for step in native["steps"] if "docker/setup-buildx-action@" in step.get("uses", "")
    )
    old_builder = next(
        step for step in baseline["steps"] if "docker/setup-buildx-action@" in step.get("uses", "")
    )
    assert builder["with"]["driver-opts"] == old_builder["with"]["driver-opts"]
    assert "@sha256:" in builder["with"]["driver-opts"]
    build = next(
        step["run"] for step in native["steps"] if "docker buildx build" in step.get("run", "")
    )
    old_build = next(
        step["run"] for step in baseline["steps"] if "docker buildx build" in step.get("run", "")
    )
    generator = next(word for word in old_build.split() if word.startswith("type=sbom,generator="))
    assert generator in build
    assert "--sbom=true" not in build
    assert '--platform "linux/$TARGET_ARCH"' in build
    assert "--provenance=mode=max" in build
    assert "--output" in build and "type=oci," in build
    for job in rehearsal["jobs"].values():
        assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}
        for step in job["steps"]:
            assert "docker/login-action@" not in step.get("uses", "")
            command = step.get("run", "")
            assert "secrets." not in str(step)
            for forbidden in ("--push", "docker push", "gh release", "cosign attest", "cache-to"):
                assert forbidden not in command
