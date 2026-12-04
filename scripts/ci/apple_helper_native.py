"""Bounded task-owned Linux helper contracts; never Mac acceptance or production data."""

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import uuid

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", required=True)
parser.add_argument("--arch", required=True, choices=("amd64", "arm64"))
parser.add_argument("--output", required=True, type=pathlib.Path)
parser.add_argument("--allocation", default=uuid.uuid4().hex)
parser.add_argument("--image-id", help="optional expected sha256 image ID after local build")
args = parser.parse_args()
if not __debug__:
    parser.error("optimized Python is forbidden")
if not re.fullmatch("[0-9a-f]{40}", args.source):
    parser.error("source must be an exact lowercase 40-hex commit")
if not re.fullmatch("[0-9a-f]{32}", args.allocation):
    parser.error("allocation must be lowercase 32-hex")
if args.image_id and not re.fullmatch("sha256:[0-9a-f]{64}", args.image_id):
    parser.error("image ID must be sha256 followed by lowercase 64-hex")
OUT = args.output
OUT.mkdir(parents=True, exist_ok=False, mode=0o700)
IMAGE = None
OWNER = "task0018-helper-ci"
ALLOCATION = args.allocation
LABEL = "io.knowledge-vault.review"
containers, volumes, results = [], [], []
engine_id = None
build_started = False


def command(*args):
    return ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args]


def run(*args, data=None):
    # Fixed executable/socket and argument arrays; no shell expansion.
    return subprocess.check_output(  # noqa: S603
        command(*args), input=data, stderr=subprocess.PIPE, timeout=60
    )


def fence():
    assert json.loads(run("info", "--format", "{{json .}}"))["ID"] == engine_id


def inspect_container(identifier):
    value = json.loads(run("inspect", identifier))[0]
    assert value["Id"] == identifier and value["Image"] == IMAGE
    assert value["Config"]["Labels"][LABEL] == OWNER
    assert value["Config"]["Labels"]["io.knowledge-vault.test-allocation"] == ALLOCATION
    return value


def create(identity, volume=None, *, readonly=True, nnp=True, seccomp=True, probe=None):
    fence()
    flags = [
        "create",
        "--interactive",
        "--network=none",
        "--cap-drop=ALL",
        "--pids-limit=32",
        "--memory=128m",
        "--user",
        f"{identity}:{identity}",
        "--label",
        LABEL + "=" + OWNER,
        "--label",
        "io.knowledge-vault.test-allocation=" + ALLOCATION,
    ]
    if readonly:
        flags += ["--read-only"]
    if nnp:
        flags += ["--security-opt", "no-new-privileges"]
    if not seccomp:
        flags += ["--security-opt", "seccomp=unconfined"]
    if volume:
        flags += [
            "--mount",
            f"type=volume,source={volume},target=/handoff/{identity}"
            + (",readonly" if probe else ""),
        ]
    if probe:
        flags += ["--entrypoint", "python3"]
    identifier = run(*flags, IMAGE, *(["-c", probe] if probe else [])).decode().strip()
    assert re.fullmatch("[0-9a-f]{64}", identifier)
    containers.append(identifier)
    inspect_container(identifier)
    return identifier


def reject_before_input(identifier):
    process = subprocess.Popen(  # noqa: S603 -- exact inspected container ID, no shell
        command("start", "--attach", "--interactive", identifier),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        code = process.wait(timeout=15)  # stdin stays OPEN: reading before refusal would block.
        assert code != 0
        assert process.stdout.read() == b""
        assert b"Private handoff refused" in process.stderr.read()
    finally:
        process.stdin.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


error = None
stage = "preflight"
try:
    # Reject ambient selectors and require a free disposable CI runner before effects.
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ.get("RUNNER_OS") == "Linux"
    assert os.environ.get("KV_REPOSITORY_VISIBILITY") == "public"
    assert platform.system() == "Linux"
    assert platform.machine() == {"amd64": "x86_64", "arm64": "aarch64"}[args.arch]
    assert os.environ.get("RUNNER_ARCH") == {"amd64": "X64", "arm64": "ARM64"}[args.arch]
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
        assert not os.environ.get(key), "ambient engine selector refused"
    assert pathlib.Path("/var/run/docker.sock").is_socket()
    assert (
        subprocess.check_output(["/usr/bin/git", "rev-parse", "HEAD"], text=True).strip()
        == args.source
    )
    assert not subprocess.check_output(
        ["/usr/bin/git", "status", "--porcelain", "--untracked-files=no"]
    ).strip()
    engine = json.loads(run("info", "--format", "{{json .}}"))
    assert engine["OSType"] == "linux"
    assert (
        engine["Architecture"]
        in {"amd64": {"amd64", "x86_64"}, "arm64": {"arm64", "aarch64"}}[args.arch]
    )
    assert int(engine["ServerVersion"].split(".")[0]) >= 28
    assert engine["MemTotal"] >= 2 * 1024**3 and engine["NCPU"] >= 2
    assert shutil.disk_usage(engine["DockerRootDir"]).free >= 5 * 1024**3
    engine_id = engine["ID"]
    assert isinstance(engine_id, str) and engine_id
    (OUT / "engine.json").write_text(json.dumps(engine, indent=2) + "\n")
    fence()
    stage = "build"
    # Built-in BuildKit on the fenced modern daemon; no extra builder, login or push.
    build_command = command(
        "build",
        "--builder",
        "default",
        "--platform",
        "linux/" + args.arch,
        "--iidfile",
        str(OUT / "image-id"),
        "--label",
        LABEL + "=" + OWNER,
        "--label",
        "io.knowledge-vault.test-allocation=" + ALLOCATION,
        "--label",
        "org.opencontainers.image.revision=" + args.source,
        "-f",
        "deploy/standalone/Dockerfile.apple-handoff",
        "deploy/standalone",
    )
    with (OUT / "build.log").open("wb") as log:
        build_started = True
        subprocess.run(  # noqa: S603 -- fixed Docker build command, validated source and architecture
            build_command,
            env={**os.environ, "DOCKER_BUILDKIT": "1"},
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=600,
            check=True,
        )
    IMAGE = (OUT / "image-id").read_text().strip()
    assert re.fullmatch("sha256:[0-9a-f]{64}", IMAGE)
    assert args.image_id is None or args.image_id == IMAGE
    image = json.loads(run("image", "inspect", IMAGE))[0]
    assert image["Id"] == IMAGE and image["Architecture"] == args.arch and image["Os"] == "linux"
    assert image["Config"]["Labels"][LABEL] == OWNER
    assert image["Config"]["Labels"]["io.knowledge-vault.test-allocation"] == ALLOCATION
    assert image["Config"]["Labels"]["org.opencontainers.image.revision"] == args.source
    (OUT / "image.json").write_text(json.dumps(image, indent=2) + "\n")
    stage = "security-evidence"
    # Preserve exact layers before cleanup, even when a scanner subsequently refuses.
    archive = OUT / "helper-image.tar"
    fence()
    run("image", "save", "--output", str(archive), IMAGE)
    security_tools = pathlib.Path(os.environ["KV_SECURITY_TOOLS"]).resolve(strict=True)
    subprocess.run(  # noqa: S603 -- operator-selected pinned CI tools, fixed arguments
        [
            str(security_tools / "trivy"),
            "image",
            "--input",
            str(archive),
            "--scanners",
            "vuln",
            "--format",
            "json",
            "--output",
            str(OUT / "advisories.json"),
        ],
        check=True,
        timeout=600,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    subprocess.run(  # noqa: S603 -- same exact exported image; never resolves a registry tag
        [
            str(security_tools / "syft"),
            "docker-archive:" + str(archive),
            "-o",
            "cyclonedx-json=" + str(OUT / "sbom.cdx.json"),
        ],
        check=True,
        timeout=600,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    # Reuse the production zero-fixable HIGH/CRITICAL policy and config/arch binding.
    from scripts.ci.release_evidence import _scan

    _scan(json.loads((OUT / "advisories.json").read_text()), IMAGE, args.arch)
    from scripts.ci.release_zero_critical import require_zero_critical

    require_zero_critical(json.loads((OUT / "advisories.json").read_text()), IMAGE, args.arch)
    evidence = {}
    for artifact in (archive, OUT / "advisories.json", OUT / "sbom.cdx.json"):
        digest = hashlib.sha256()
        with artifact.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        evidence[artifact.name] = {"sha256": digest.hexdigest(), "size": artifact.stat().st_size}
    (OUT / "security-binding.json").write_text(
        json.dumps(
            {
                "source_commit": args.source,
                "config_digest": IMAGE,
                "architecture": args.arch,
                "artifacts": evidence,
                "registry_resolution": False,
                "publication": False,
                "fixable_high_critical": 0,
            },
            indent=2,
        )
        + "\n"
    )
    stage = "runtime-contracts"
    roles = {
        10001: ["database-url", "token-pepper", "bootstrap-tokens"],
        999: ["postgres-password"],
        101: ["tls-cert.pem", "tls-key.pem"],
    }
    for identity, names in roles.items():
        fence()
        name = f"kv-task0018-helper-{ALLOCATION}-{identity}"
        before = run("volume", "ls", "--quiet").decode().splitlines()
        assert name not in before
        created = (
            run(
                "volume",
                "create",
                "--label",
                LABEL + "=" + OWNER,
                "--label",
                "io.knowledge-vault.test-allocation=" + ALLOCATION,
                name,
            )
            .decode()
            .strip()
        )
        assert created == name
        volumes.append(name)
        metadata = json.loads(run("volume", "inspect", name))[0]
        assert metadata["Labels"][LABEL] == OWNER
        assert metadata["Labels"]["io.knowledge-vault.test-allocation"] == ALLOCATION
        request = {"allocation": ALLOCATION, "files": dict.fromkeys(names, "synthetic-only-marker")}
        identifier = create(identity, name)
        for _attempt in range(2):
            fence()
            inspect_container(identifier)
            receipt = json.loads(
                run(
                    "start",
                    "--attach",
                    "--interactive",
                    identifier,
                    data=json.dumps(request).encode(),
                )
            )
            assert receipt == {
                "allocation": ALLOCATION,
                "uid": identity,
                "files": len(names),
                "private": True,
            }
        probe = f"""
import json, os, pathlib, stat
assert os.getuid() == os.getgid() == {identity}
assert os.statvfs('/').f_flag & os.ST_RDONLY
lines = pathlib.Path('/proc/self/status').read_text().splitlines()
values = dict(line.split(':', 1) for line in lines if ':' in line)
assert values['Seccomp'].strip() == '2' and values['NoNewPrivs'].strip() == '1'
assert int(values['CapEff'].strip(), 16) == 0
assert int(pathlib.Path('/sys/fs/cgroup/memory.max').read_text()) <= 134217728
assert int(pathlib.Path('/sys/fs/cgroup/pids.max').read_text()) <= 32
root = pathlib.Path('/handoff/{identity}')
assert stat.S_IMODE(root.stat().st_mode) == 0o700
assert root.stat().st_uid == root.stat().st_gid == {identity}
for name in {names!r}:
 p = root / name
 s = p.stat()
 assert s.st_uid == s.st_gid == {identity} and stat.S_IMODE(s.st_mode) == 0o600
 assert p.read_text() == 'synthetic-only-marker'
print(json.dumps({{'uid': {identity}, 'files': {len(names)}, 'kernel_security': True,
                   'numeric_private_copyup': True}}))
"""
        observer = create(identity, name, probe=probe)
        observation = json.loads(run("start", "--attach", "--interactive", observer))
        results.append(observation)
    for name, options in [
        ("writable-root", {"readonly": False}),
        ("missing-no-new-privileges", {"nnp": False}),
        ("unconfined-seccomp", {"seccomp": False}),
    ]:
        identifier = create(10001, **options)
        reject_before_input(identifier)
        results.append({"negative_contract": name, "refused_before_stdin": True})
except Exception as exc:
    error = type(exc).__name__
finally:
    cleanup_error = None
    try:
        for identifier in reversed(containers):
            fence()
            value = inspect_container(identifier)
            if value["State"]["Running"]:
                run("stop", "--time", "5", identifier)
            run("rm", identifier)
        for name in reversed(volumes):
            fence()
            metadata = json.loads(run("volume", "inspect", name))[0]
            assert metadata["Labels"][LABEL] == OWNER
            assert metadata["Labels"]["io.knowledge-vault.test-allocation"] == ALLOCATION
            assert not run("ps", "--all", "--quiet", "--filter", "volume=" + name).strip()
            run("volume", "rm", name)
        if build_started:
            # A build may export its image before its client fails or times out.
            # Reconcile the durable ID even if normal inspection never completed.
            image_id_path = OUT / "image-id"
            assert image_id_path.is_file() and not image_id_path.is_symlink()
            built_image = image_id_path.read_text().strip()
            assert re.fullmatch("sha256:[0-9a-f]{64}", built_image)
            assert IMAGE is None or built_image == IMAGE
            IMAGE = built_image
            fence()
            metadata = json.loads(run("image", "inspect", IMAGE))[0]
            assert metadata["Id"] == IMAGE
            assert metadata["Config"]["Labels"][LABEL] == OWNER
            assert metadata["Config"]["Labels"]["io.knowledge-vault.test-allocation"] == ALLOCATION
            assert metadata["Config"]["Labels"]["org.opencontainers.image.revision"] == args.source
            assert not run("ps", "--all", "--quiet", "--filter", "ancestor=" + IMAGE).strip()
            run("image", "rm", IMAGE)

    except Exception as exc:
        cleanup_error = type(exc).__name__
    record = {
        "recorded_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "status": "VERIFIED"
        if error is None and cleanup_error is None and len(results) == 6
        else "FAILED",
        "source_commit": args.source,
        "image_id": IMAGE,
        "architecture": "linux/" + args.arch,
        "engine_id": engine_id,
        "allocation": ALLOCATION,
        "actual_runtime_contracts": results,
        "created_containers": containers,
        "created_volumes": volumes,
        "owned_cleanup_verified": cleanup_error is None,
        "error_type": error,
        "failed_stage": stage if error else None,
        "cleanup_error_type": cleanup_error,
        "physical_mac_execution": False,
        "mac_runtime_acceptance": "NOT RUN",
        "model_downloads": 0,
    }
    (OUT / "helper-linux-contract.json").write_text(json.dumps(record, indent=2) + "\n")
    print(
        json.dumps(
            {
                "status": record["status"],
                "runtime_contracts": len(results),
                "owned_cleanup": record["owned_cleanup_verified"],
                "error_type": error,
            }
        )
    )
if error or cleanup_error or len(results) != 6:
    raise SystemExit(1)
