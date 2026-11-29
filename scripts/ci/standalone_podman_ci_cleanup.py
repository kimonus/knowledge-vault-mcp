"""Remove only the hosted job's recorded standalone fixtures; never prune a daemon."""

import json
import os
import re
import runpy
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path


class CleanupRefused(RuntimeError):
    """The resource inventory cannot prove exclusive fixture ownership."""


def require(condition: bool) -> None:
    if not condition:
        raise CleanupRefused("Fixture ownership verification failed")


def podman(*args: str) -> str:
    # Fixed CLI, no shell; callers use bounded fixture selectors and verified IDs.
    binary = shutil.which("podman")
    if binary is None:
        raise CleanupRefused("Podman CLI is unavailable")
    return subprocess.check_output(  # noqa: S603
        [binary, "--remote=false", *args], stderr=subprocess.PIPE, text=True, timeout=30
    )


def engine_identity(run: Callable[..., str]) -> str:
    backend = Path(__file__).resolve().parents[2] / "deploy/standalone/podman-engine.py"
    identity = runpy.run_path(str(backend))["podman_identity"]

    def invoke(argv):
        require(argv[:2] == ["podman", "--remote=false"])
        return run(*argv[2:])

    return identity(invoke)["engine_id"]


def cleanup(
    root: Path, runner_temp: Path, images: list[str], run: Callable[..., str] = podman
) -> dict[str, int]:
    require(root.absolute() == root.resolve() and root != runner_temp.resolve())
    require(root.resolve().is_relative_to(runner_temp.resolve()))
    configs = {p.resolve() for p in root.glob("test_*/**/config.json")}
    require(len(configs) <= 32 and all(p.is_relative_to(root) for p in configs))
    engine = engine_identity(run)
    projects: set[str] = set()
    allocations: dict[str, list[dict]] = {}
    for path in configs:
        record = json.loads(path.read_text())
        require(record.get("engine") == "podman" and record.get("engine_id") == engine)
        project = record.get("project", "")
        require(isinstance(project, str) and re.fullmatch(r"kv[0-9a-f]{24}", project) is not None)
        projects.add(project)
        allocations.setdefault(project, []).extend(record.get("resource_intents", []))
    containers: set[str] = set()
    networks: set[str] = set()
    volumes: set[str] = set()
    owned_volumes: set[str] = set()
    for project in sorted(projects):
        for label in ("com.docker.compose.project", "knowledge-vault.instance"):
            identifiers = run(
                "ps", "-aq", "--no-trunc", "--filter", f"label={label}={project}"
            ).split()
            require(len(identifiers) <= 256)
            for identifier in identifiers:
                info = json.loads(run("inspect", identifier))[0]
                labels = info["Config"]["Labels"]
                require(
                    project
                    in (
                        labels.get("com.docker.compose.project"),
                        labels.get("knowledge-vault.instance"),
                    )
                )
                require(info["Id"] == identifier)
                containers.add(identifier)
                volumes.update(m["Name"] for m in info["Mounts"] if m["Type"] == "volume")
                # The controller durably records each allocation intent before
                # creating its stopped anchor. A source-less Docker mount proves
                # allocation, unlike a volume merely mounted by a fixture user.
                for intent in allocations[project]:
                    name = intent.get("name", "")
                    if info.get("Name") not in {name, "/" + name}:
                        continue
                    require(re.fullmatch(project + r"-anchor-[0-9a-f]{24}", name) is not None)
                    require(labels.get("knowledge-vault.instance") == project)
                    require(intent.get("container_id", identifier) == identifier)
                    require(info["Config"].get("Image") == intent.get("image"))
                    require(info["HostConfig"].get("NetworkMode") == "none")
                    destination = intent.get("destination")
                    require(destination in {"/var/lib/postgresql/data", "/run/kv-secrets"})
                    # Native Podman retains its original CLI creation request.
                    # Mount inspection alone can contain an allocated source and
                    # cannot prove that a caller did not adopt an existing volume.
                    expected = [
                        "podman",
                        "--remote=false",
                        "create",
                        "--userns=host",
                        *(["--user", "0:0"] if destination == "/run/kv-secrets" else []),
                        "--pull=never",
                        "--name",
                        name,
                        "--network",
                        "none",
                        "--label",
                        "knowledge-vault.instance=" + project,
                        "--mount",
                        "type=volume,dst=" + destination,
                        "--entrypoint",
                        "/bin/true",
                        intent["image"],
                    ]
                    require(info["Config"].get("CreateCommand") == expected)
                    allocated = [
                        m["Name"]
                        for m in info["Mounts"]
                        if m["Type"] == "volume" and m.get("Destination") == destination
                    ]
                    require(len(allocated) == 1)
                    owned_volumes.update(allocated)
        networks.update(
            run(
                "network",
                "ls",
                "-q",
                "--no-trunc",
                "--filter",
                f"label=com.docker.compose.project={project}",
            ).split()
        )
    require(len(containers) <= 256 and len(networks) <= 128 and len(volumes) <= 128)
    for volume in volumes:
        info = json.loads(run("volume", "inspect", volume))[0]
        require(info.get("Name") == volume and volume in owned_volumes)
        require(info.get("Driver") == "local" and not info.get("Options"))
        require(info.get("Anonymous") is True)
        require(
            set(run("ps", "-aq", "--no-trunc", "--filter", f"volume={volume}").split())
            <= containers
        )
    for network in networks:
        info = json.loads(run("network", "inspect", network))[0]
        require(info["labels"].get("com.docker.compose.project") in projects)
        require(
            set(run("ps", "-aq", "--no-trunc", "--filter", f"network={network}").split())
            <= containers
        )
    allowed_tags = {
        "localhost/knowledge-vault:standalone-test",
        "localhost/knowledge-vault-backup:standalone-test",
    }
    images = sorted(set(images))
    for image in images:
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image) is not None)
        info = json.loads(run("image", "inspect", image))[0]
        identifier = info["Id"]
        if re.fullmatch(r"[0-9a-f]{64}", identifier):
            identifier = "sha256:" + identifier
        require(identifier == image and set(info.get("RepoTags") or []) <= allowed_tags)
        require(
            set(run("ps", "-aq", "--no-trunc", "--filter", f"ancestor={image}").split())
            <= containers
        )
    # Validate every resource before the first mutation. Docker also refuses busy
    # volumes/networks/images if an unrelated user appears after this inventory.
    for identifier in sorted(containers):
        run("rm", "--force", identifier)
    for network in sorted(networks):
        run("network", "rm", network)
    for volume in sorted(volumes):
        run("volume", "rm", volume)
    for image in images:
        run("image", "rm", image)
    return {
        "projects": len(projects),
        "containers": len(containers),
        "networks": len(networks),
        "volumes": len(volumes),
        "images": len(images),
    }


def main() -> None:
    require(os.environ.get("GITHUB_ACTIONS") == "true")
    require(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted")
    require(os.getuid() != 0)
    temporary = Path(os.environ["RUNNER_TEMP"]).resolve()
    images = [
        os.environ[name]
        for name in ("KV_DOCKER_TEST_APP_IMAGE", "KV_DOCKER_TEST_BACKUP_IMAGE")
        if os.environ.get(name)
    ]
    print(
        json.dumps(
            cleanup(temporary / "standalone-podman-lifecycle", temporary, images), sort_keys=True
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never expose fixture config, credentials or subprocess error payloads.
        print(f"Standalone fixture cleanup refused ({type(exc).__name__})")
        raise SystemExit(1) from None
