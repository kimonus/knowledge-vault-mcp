"""Create-only provider diagnostic with sterile allocations and no credentials."""

import json
import os
import runpy
import secrets
import shutil
import subprocess
from pathlib import Path

IMAGE = (
    "docker.io/pgvector/pgvector@sha256:"
    "137f044b0efe3d57f39b972b9b53641b1f2045b99d879e298bbf514a25787dcf"
)


class ProbeRefused(RuntimeError):
    """No actual controller stderr is exposed by this diagnostic."""


def require(condition):
    if not condition:
        raise ProbeRefused("Synthetic Compose probe verification failed")


def checked(argv):
    result = subprocess.run(  # noqa: S603 - fixed native/provider operation, no shell
        argv, capture_output=True, text=True, timeout=60, check=False
    )
    if result.returncode:
        raise ProbeRefused("Synthetic probe engine operation failed")
    return result.stdout


def synthetic_spec(database, credentials):
    """No host binds, passwords, tokens or generated credential inputs."""
    return {
        "services": {
            "db": {
                "image": IMAGE,
                "user": "999:999",
                "userns_mode": "host",
                "read_only": True,
                # Private container tmpfs paths, never host files.
                "tmpfs": ["/tmp", "/var/run/postgresql:uid=999,gid=999,mode=0770"],  # noqa: S108
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "pids_limit": 128,
                "mem_limit": "1g",
                "restart": "unless-stopped",
                "stop_grace_period": "60s",
                "environment": {
                    "POSTGRES_USER": "synthetic_probe",
                    "POSTGRES_DB": "synthetic_probe",
                    "POSTGRES_PASSWORD_FILE": "/run/kv-secrets/absent-synthetic-file",
                },
                "healthcheck": {
                    "test": ["CMD-SHELL", "pg_isready -U synthetic_probe -d synthetic_probe"],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 30,
                },
                "networks": ["private"],
                "volumes": ["database:/var/lib/postgresql/data", "credentials:/run/kv-secrets:ro"],
            }
        },
        "volumes": {
            "database": {"external": True, "name": database},
            "credentials": {"external": True, "name": credentials},
        },
        "networks": {"private": {"internal": True, "driver_opts": {"isolate": "true"}}},
    }


def classification(result):
    if result.returncode == 0:
        return "success"
    text = result.stderr.lower()
    if "external volume" in text and ("not found" in text or "does not exist" in text):
        return "external_volume_not_found"
    if "volume" in text and any(
        value in text for value in ("no such", "not found", "does not exist")
    ):
        return "volume_lookup"
    return "provider_rejected"


def diagnostic(label, result):
    # Called ONLY for the literal spec and its newly allocated empty volumes.
    require(label in {"PODMAN_SYNTHETIC_COMPOSE_CREATE", "PODMAN_SYNTHETIC_VOLUME_LOOKUP"})
    print(
        label
        + " "
        + json.dumps(
            {
                "returncode": result.returncode,
                "classification": classification(result),
                "stdout": result.stdout[:16384],
                "stderr": result.stderr[:16384],
            },
            sort_keys=True,
        )
    )


def run_probe(instance, inventory, runner_temp, cleanup_inventory, *, execute=subprocess.run):
    specification = inventory / "compose.json"
    environment = inventory / "empty.env"
    environment.write_bytes(b"")
    provider = shutil.which("docker")
    require(provider is not None)
    project = instance.config["project"]
    socket = instance.config["podman_socket"]
    provider_environment = {
        key: value for key, value in os.environ.items() if not key.startswith(("KV_", "COMPOSE_"))
    }
    provider_environment["DOCKER_HOST"] = socket
    provider_environment["DOCKER_API_VERSION"] = "1.41"
    instance.save()
    try:
        # Reuse the controller's durable source-less allocation contract and its
        # stopped ownership anchors. Never call init or seed any credentials.
        database = instance.fresh_volume(IMAGE, "/var/lib/postgresql/data")
        credentials = instance.fresh_volume(instance.config["app_image"], "/run/kv-secrets")
        specification.write_text(json.dumps(synthetic_spec(database, credentials)))
        require(instance.engine_id() == instance.config["engine_id"])
        lookup = execute(
            [provider, "--host", socket, "volume", "inspect", database, credentials],
            env=provider_environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        diagnostic("PODMAN_SYNTHETIC_VOLUME_LOOKUP", lookup)
        result = execute(
            [
                provider,
                "--host",
                socket,
                "compose",
                "--env-file",
                str(environment),
                "-p",
                project,
                "-f",
                str(specification),
                "create",
                "--no-build",
                "--pull",
                "never",
                "db",
            ],
            env=provider_environment,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        diagnostic("PODMAN_SYNTHETIC_COMPOSE_CREATE", result)
        require(lookup.returncode == 0 and result.returncode == 0)
    finally:
        # Reviewed cleanup verifies all identities/ownership/current users before
        # its first destructive operation. No images are selected for removal.
        record = cleanup_inventory(inventory, runner_temp, [])
        print("PODMAN_SYNTHETIC_PROBE_CLEANUP " + json.dumps(record, sort_keys=True))


def main():
    require(os.environ.get("GITHUB_ACTIONS") == "true")
    require(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.getuid() != 0)
    root = Path(__file__).resolve().parents[2]
    backend = runpy.run_path(str(root / "deploy/standalone/podman-engine.py"))
    identity = backend["podman_configuration"](checked)
    controller = runpy.run_path(str(root / "deploy/standalone/docker.py"))
    cleanup_inventory = runpy.run_path(str(root / "scripts/ci/standalone_podman_ci_cleanup.py"))[
        "cleanup"
    ]
    app_image = os.environ["KV_DOCKER_TEST_APP_IMAGE"]
    require(controller["PIN"].fullmatch(app_image) is not None)
    checked(["podman", "--remote=false", "image", "inspect", app_image])
    temporary = Path(os.environ["RUNNER_TEMP"]).resolve()
    inventory = temporary / "podman-compose-probe"
    inventory.mkdir(mode=0o700, exist_ok=False)
    fixture = inventory / "test_synthetic"
    fixture.mkdir(mode=0o700)
    with controller["lifecycle_lock"](fixture / "state", create=True) as state:
        instance = controller["Instance"](
            state,
            {
                "engine": "podman",
                "engine_id": identity["engine_id"],
                "podman_socket": identity["socket"],
                "project": "kv" + secrets.token_hex(12),
                "app_image": app_image,
            },
        )
        run_probe(instance, inventory, temporary, cleanup_inventory)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Synthetic Compose probe refused ({type(exc).__name__})")
        raise SystemExit(1) from None
