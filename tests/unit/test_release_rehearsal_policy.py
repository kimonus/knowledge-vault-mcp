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
    assert "source_sha=$(git rev-parse HEAD)" in build
    assert '--tag "kv-native-$IMAGE_KIND:rehearsal-$source_sha"' in build
    assert "--output" in build and "type=oci," in build
    for job in rehearsal["jobs"].values():
        assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}
        for step in job.get("steps", []):
            assert "docker/login-action@" not in step.get("uses", "")
            command = step.get("run", "")
            assert "secrets." not in str(step)
            for forbidden in ("--push", "docker push", "gh release", "cosign attest", "cache-to"):
                assert forbidden not in command


def test_native_recovery_and_final_inventory_use_exported_child_and_complete_assets():
    rehearsal = yaml.load(
        (ROOT / ".github/workflows/release-rehearsal.yml").read_text(),
        Loader=yaml.BaseLoader,  # noqa: S506 - scalar-only workflow inspection
    )
    native = rehearsal["jobs"]["native"]
    assert native["if"] == "github.event.repository.private == false"
    recovery = next(
        step
        for step in native["steps"]
        if "scripts.ci.native_backup_archive" in step.get("run", "")
    )
    assert recovery["if"] == "matrix.kind == 'backup'"
    command = recovery["run"]
    assert 'docker load --input "$RUNNER_TEMP/backup-load.tar"' in command
    assert 'timeout 300 sh scripts/ci/test_backup_restore.sh "$image_id"' in command
    assert "expected_docker_image_id" in command
    assert "docker build" not in command
    assert command.index("known_images=$(docker image ls") < command.index("docker load")
    assembly = next(
        step["run"]
        for step in rehearsal["jobs"]["assemble"]["steps"]
        if "scripts.ci.release_evidence" in step.get("run", "")
    )
    assert assembly.index("scripts.ci.release_evidence") < assembly.index(
        "scripts.ci.release_manifest build"
    )
    assert 'release_package verify "$RUNNER_TEMP/release-assets"' in assembly
    assert '"$RUNNER_TEMP/release-assets"' in assembly


def test_native_scan_uses_verified_oci_directory_and_retains_failed_gate_artifacts():
    rehearsal = yaml.load(
        (ROOT / ".github/workflows/release-rehearsal.yml").read_text(),
        Loader=yaml.BaseLoader,  # noqa: S506 - scalar-only workflow inspection
    )
    steps = rehearsal["jobs"]["native"]["steps"]
    export = next(step for step in steps if step.get("id") == "export")
    layout = next(step for step in steps if step.get("id") == "layout")
    scan = next(step for step in steps if step.get("id") == "scan")
    assert steps.index(export) < steps.index(layout) < steps.index(scan)
    assert "scripts.ci.native_oci_layout" in layout["run"]
    assert scan["if"] == "always() && steps.layout.outcome == 'success'"
    assert scan["run"].count('--input "$RUNNER_TEMP/native-layout"') == 1
    assert '"oci-dir:$RUNNER_TEMP/native-layout"' in scan["run"]
    critical = next(step for step in steps if step.get("id") == "critical")
    assert critical["if"] == "always() && steps.scan.outcome == 'success'"
    assert "scripts.ci.release_zero_critical" in critical["run"]
    fixable = next(
        step
        for step in steps
        if step.get("name") == "Preserve the existing fixable HIGH and CRITICAL gate"
    )
    assert fixable["if"] == critical["if"]
    assert "--exit-code 1 --ignore-unfixed --severity HIGH,CRITICAL" in fixable["run"]
    upload = next(step for step in steps if "actions/upload-artifact@" in step.get("uses", ""))
    assert upload["if"] == "always() && steps.export.outcome == 'success'"
    assert upload["with"]["retention-days"] == "1"
    assert "job-outcomes.json" in upload["with"]["path"]
    assert "native-layout.json" in upload["with"]["path"]
    assert not any(step.get("continue-on-error") for step in steps)


def test_native_rehearsal_requires_exact_runtime_before_assembly_and_publication():
    rehearsal = yaml.load(
        (ROOT / ".github/workflows/release-rehearsal.yml").read_text(),
        Loader=yaml.BaseLoader,  # noqa: S506 - scalar-only workflow inspection
    )
    jobs = rehearsal["jobs"]
    assert set(jobs["assemble"]["needs"]) == {"native", "runtime-docker", "runtime-podman"}
    assert set(jobs["native-runtime-gate"]["needs"]) == {
        "native",
        "runtime-docker",
        "runtime-podman",
        "assemble",
    }
    assert jobs["native-runtime-gate"]["if"] == "always()"
    for engine in ("docker", "podman"):
        call = jobs[f"runtime-{engine}"]
        assert call["needs"] == "native"
        assert call["with"]["release_candidate"] == "true"
        runtime = yaml.load(
            (ROOT / call["uses"].removeprefix("./")).read_text(),
            Loader=yaml.BaseLoader,  # noqa: S506
        )
        steps = runtime["jobs"][f"standalone-{engine}"]["steps"]
        build = next(
            step for step in steps if step.get("name") == "Build local immutable candidates"
        )
        assert build["if"] == "inputs.release_candidate != true"
        load = next(
            step for step in steps if "load_native_runtime_images.sh" in step.get("run", "")
        )
        assert load["if"] == "inputs.release_candidate == true"
        assert any("verify-junit" in step.get("run", "") for step in steps)


def test_podman_scenarios_are_separate_native_matrix_jobs():
    runtime = yaml.load(
        (ROOT / ".github/workflows/standalone-podman.yml").read_text(),
        Loader=yaml.BaseLoader,  # noqa: S506 - scalar-only workflow inspection
    )
    job = runtime["jobs"]["standalone-podman"]
    assert set(job["strategy"]["matrix"]["arch"]) == {"amd64", "arm64"}
    assert set(job["strategy"]["matrix"]["suite"]) == {"lifecycle", "upgrade"}
    steps = job["steps"]
    assert any("--durations=0" in step.get("run", "") for step in steps)
    assert any("--suite" in step.get("run", "") for step in steps)
