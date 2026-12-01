"""Read-only, allowlisted diagnostics for verified hosted Podman test fixtures."""

import json
import os
import re
import runpy
import shutil
import subprocess
from pathlib import Path

SECRETS = (
    "database-url",
    "token-pepper",
    "bootstrap-tokens",
    "postgres-password",
    "tls-cert.pem",
    "tls-key.pem",
)
PROXIES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)
SIGNATURES = {
    "permission_denied": ("permissionerror", "permission denied"),
    "file_missing": ("filenotfounderror", "no such file or directory"),
    "read_only_filesystem": ("read-only file system",),
    "configuration_invalid": ("validationerror", "settingserror"),
    "database_unavailable": (
        "operationalerror",
        "connection refused",
        "could not connect",
        "name or service not known",
    ),
    "schema_unavailable": ("schema unavailable", "schema mismatch"),
    "memory_failure": ("memoryerror", "out of memory"),
    "health_http_400": ("http error 400",),
    "health_http_401": ("http error 401",),
    "health_http_403": ("http error 403",),
    "health_http_503": ("http error 503",),
    "syntax_error": ("syntaxerror", "invalid syntax"),
    "executable_missing": ("executable file not found", "not found in $path"),
}
ERROR_TYPES = {
    "builtins.PermissionError",
    "builtins.FileNotFoundError",
    "builtins.MemoryError",
    "sqlalchemy.exc.OperationalError",
    "sqlalchemy.exc.ProgrammingError",
    "sqlalchemy.exc.DBAPIError",
    "pydantic_core._pydantic_core.ValidationError",
    "asyncpg.exceptions.InvalidPasswordError",
}
SQLSTATES = {
    "28P01",
    "28000",
    "08001",
    "08003",
    "08006",
    "42P01",
    "3D000",
    "42501",
    "53300",
    "57P03",
    "40001",
    "40P01",
}

INSIDE = r"""
import json, os, pathlib, socket, stat, urllib.error, urllib.request
names = ("database-url", "token-pepper", "bootstrap-tokens",
    "postgres-password", "tls-cert.pem", "tls-key.pem")
record = {"uid": os.getuid(), "gid": os.getgid(), "secrets": {}, "proxy_present": {}, "http": {}}
record["cwd_is_app"] = os.getcwd() == "/app"
record["alembic_config_readable"] = os.access("alembic.ini", os.R_OK)
record["migration_directory_readable"] = (os.path.isdir("migrations")
    and os.access("migrations", os.R_OK | os.X_OK))
network = {"dns": False, "tcp": False, "classification": "dns_unavailable"}
try:
    socket.getaddrinfo("db", 5432, type=socket.SOCK_STREAM)
    network["dns"] = True
except OSError:
    pass
if network["dns"]:
    try:
        with socket.create_connection(("db", 5432), timeout=2):
            network.update(tcp=True, classification="reachable")
    except TimeoutError:
        network["classification"] = "tcp_timeout"
    except OSError:
        network["classification"] = "tcp_unavailable"
record["database_network"] = network
for name in names:
    path = pathlib.Path("/run/kv-secrets") / name
    try:
        info = path.lstat()
        record["secrets"][name] = {"exists": True, "uid": info.st_uid, "gid": info.st_gid,
            "mode": stat.S_IMODE(info.st_mode), "regular": stat.S_ISREG(info.st_mode),
            "symlink": stat.S_ISLNK(info.st_mode), "readable": os.access(path, os.R_OK)}
    except FileNotFoundError:
        record["secrets"][name] = {"exists": False}
    except OSError:
        record["secrets"][name] = {"metadata_unavailable": True}
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
    record["proxy_present"][key] = bool(os.environ.get(key))
for mode in ("environment_proxy", "direct"):
    opener = (urllib.request.build_opener() if mode == "environment_proxy"
        else urllib.request.build_opener(urllib.request.ProxyHandler({})))
    for endpoint in ("live", "ready"):
        item = {}
        try:
            response = opener.open("http://127.0.0.1:8000/health/" + endpoint, timeout=2)
        except urllib.error.HTTPError as error:
            response = error
        except Exception:
            response = None
            item["transport_unavailable"] = True
        if response is not None:
            with response:
                item["http_status"] = response.status
                try:
                    body = json.loads(response.read(4096))
                except Exception:
                    body = {}
                if isinstance(body, dict):
                    item["body"] = {}
                    if (isinstance(body.get("status"), str)
                        and body["status"] in {"live", "ready", "not_ready"}):
                        item["body"]["status"] = body["status"]
                    if type(body.get("database")) is bool:
                        item["body"]["database"] = body["database"]
                    if (isinstance(body.get("embedding"), str)
                        and body["embedding"] in {"enabled", "disabled", "degraded"}):
                        item["body"]["embedding"] = body["embedding"]
        record["http"][mode + "_" + endpoint] = item
print(json.dumps(record))
"""

SHELL_METADATA = r"""
printf 'uid %s\ngid %s\n' "$(id -u)" "$(id -g)"
for name in database-url token-pepper bootstrap-tokens \
    postgres-password tls-cert.pem tls-key.pem; do
  if test -e "/run/kv-secrets/$name"; then
    printf 'file %s ' "$name"
    stat -c '%u %g %a' "/run/kv-secrets/$name" 2>/dev/null
    if test -r "/run/kv-secrets/$name"; then printf 'readable %s\n' "$name"; fi
  fi
done
"""


class DiagnosticRefused(RuntimeError):
    """The fixture inventory cannot be established without relaxing guards."""


def require(condition):
    if not condition:
        raise DiagnosticRefused("Fixture diagnostic refused")


def invoke(*args):
    binary = shutil.which("podman")
    require(binary is not None)
    return subprocess.run(  # noqa: S603 - fixed native CLI and bounded verified arguments
        [binary, "--remote=false", *args], capture_output=True, text=True, timeout=20, check=False
    )


def backend_call(argv):
    require(argv[0] in {"podman", "docker"})
    result = subprocess.run(  # noqa: S603 - backend-selected fixed local engine/provider
        argv, capture_output=True, text=True, timeout=20, check=False
    )
    require(result.returncode == 0)
    return result.stdout


def number(value, minimum=0, maximum=2**31 - 1):
    return value if type(value) is int and minimum <= value <= maximum else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def allowed(value, values):
    return isinstance(value, str) and value in values


def log_summary(text):
    truncated = len(text) > 65536
    byte_count = len(text.encode("utf-8", errors="replace"))
    text = text[:65536]
    lower = text.lower()
    result = {
        "signatures": sorted(
            name for name, needles in SIGNATURES.items() if any(value in lower for value in needles)
        ),
        "error_types": [],
        "sqlstates": [],
        "truncated": truncated,
        "bytes_observed": byte_count,
    }
    for line in text.splitlines()[-60:]:
        try:
            value = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(value, dict):
            continue
        if allowed(value.get("error_type"), ERROR_TYPES):
            result["error_types"].append(value["error_type"])
        if allowed(value.get("sqlstate"), SQLSTATES):
            result["sqlstates"].append(value["sqlstate"])
    result["error_types"] = sorted(set(result["error_types"]))
    result["sqlstates"] = sorted(set(result["sqlstates"]))
    return result


def inside_summary(document):
    """Revalidate child output; unknown fields/strings can never reach CI logs."""
    record = {
        "uid": number(document.get("uid")),
        "gid": number(document.get("gid")),
        "secrets": {},
        "proxy_present": {},
        "http": {},
    }
    for key in ("cwd_is_app", "alembic_config_readable", "migration_directory_readable"):
        if type(document.get(key)) is bool:
            record[key] = document[key]
    network = mapping(document.get("database_network"))
    record["database_network"] = {
        key: network[key] for key in ("dns", "tcp") if type(network.get(key)) is bool
    }
    if allowed(
        network.get("classification"),
        {"reachable", "dns_unavailable", "tcp_unavailable", "tcp_timeout"},
    ):
        record["database_network"]["classification"] = network["classification"]
    for name in SECRETS:
        item = mapping(document.get("secrets")).get(name, {})
        if not isinstance(item, dict):
            continue
        safe = {
            key: item[key]
            for key in ("exists", "regular", "symlink", "readable", "metadata_unavailable")
            if type(item.get(key)) is bool
        }
        safe.update(
            {
                key: number(item.get(key), maximum=4095 if key == "mode" else 2**31 - 1)
                for key in ("uid", "gid", "mode")
                if key in item
            }
        )
        record["secrets"][name] = safe
    for key in PROXIES:
        value = mapping(document.get("proxy_present")).get(key)
        if type(value) is bool:
            record["proxy_present"][key] = value
    for key in ("environment_proxy_live", "environment_proxy_ready", "direct_live", "direct_ready"):
        item = mapping(document.get("http")).get(key, {})
        if not isinstance(item, dict):
            continue
        safe = {"http_status": number(item.get("http_status"), minimum=100, maximum=599)}
        if type(item.get("transport_unavailable")) is bool:
            safe["transport_unavailable"] = item["transport_unavailable"]
        body = item.get("body", {})
        if isinstance(body, dict):
            if allowed(body.get("status"), {"live", "ready", "not_ready"}):
                safe["status"] = body["status"]
            if type(body.get("database")) is bool:
                safe["database"] = body["database"]
            if allowed(body.get("embedding"), {"enabled", "disabled", "degraded"}):
                safe["embedding"] = body["embedding"]
        record["http"][key] = safe
    return record


def state_summary(info):
    state = mapping(info.get("State"))
    status = state.get("Status")
    status = (
        status
        if allowed(
            status,
            {
                "configured",
                "created",
                "initialized",
                "running",
                "exited",
                "stopped",
                "paused",
                "removing",
            },
        )
        else "other"
    )
    health = mapping(state.get("Health", state.get("Healthcheck")))
    health_status = health.get("Status")
    health_status = (
        health_status if allowed(health_status, {"healthy", "unhealthy", "starting"}) else "other"
    )
    return {
        "status": status,
        "restart_count": number(info.get("RestartCount")),
        "exit_code": number(state.get("ExitCode"), maximum=255),
        "oom_killed": state.get("OOMKilled") if type(state.get("OOMKilled")) is bool else None,
        "health": health_status,
        "health_failing_streak": number(health.get("FailingStreak")),
        "health_logs": [
            {
                "exit_code": number(row.get("ExitCode"), minimum=-255, maximum=255),
                "classification": log_summary(str(row.get("Output", "")))["signatures"],
            }
            for row in health.get("Log", [])[-5:]
            if isinstance(row, dict)
        ],
    }


def schema_summary(result, revisions):
    rows = result.stdout.strip().splitlines()[:8] if result.returncode == 0 else []
    return {
        "query_exit_code": number(result.returncode, maximum=255),
        "known_revisions": sorted({row for row in rows if row in revisions}),
        "unknown_revision_present": any(row not in revisions for row in rows),
    }


def shell_metadata_summary(text):
    record = {"secrets": {}}
    for line in text[:4096].splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] in {"uid", "gid"} and fields[1].isdigit():
            record[fields[0]] = number(int(fields[1]))
        if (
            len(fields) == 5
            and fields[0] == "file"
            and fields[1] in SECRETS
            and all(value.isdigit() for value in fields[2:4])
            and re.fullmatch(r"[0-7]{1,4}", fields[4])
        ):
            record["secrets"][fields[1]] = {
                "uid": number(int(fields[2])),
                "gid": number(int(fields[3])),
                "mode": number(int(fields[4], 8), maximum=4095),
                "readable": False,
            }
        if len(fields) == 2 and fields[0] == "readable" and fields[1] in record["secrets"]:
            record["secrets"][fields[1]]["readable"] = True
    return record


def collect(root, runner_temp, engine_id, run=invoke, *, only_path=None):
    require(root.absolute() == root.resolve() and root != runner_temp.resolve())
    require(root.is_relative_to(runner_temp.resolve()))
    paths = {path.resolve() for path in root.glob("test_*/**/config.json")}
    require(len(paths) <= 32 and all(path.is_relative_to(root) for path in paths))
    if only_path is not None:
        require(only_path.resolve() in paths)
        paths = {only_path.resolve()}
    revisions = {
        path.stem
        for path in (Path(__file__).resolve().parents[2] / "migrations/versions").glob("*.py")
    }
    records = []
    for path in sorted(paths):
        require(path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0)
        require(path.stat().st_size <= 131072)
        config = json.loads(path.read_text())
        project = config.get("project", "")
        require(config.get("engine") == "podman" and config.get("engine_id") == engine_id)
        require(re.fullmatch(r"kv[0-9a-f]{24}", project) is not None)
        inventory = run(
            "ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project=" + project
        )
        require(inventory.returncode == 0)
        identifiers = inventory.stdout.split()
        require(len(identifiers) <= 16)
        services = []
        for identifier in identifiers:
            require(re.fullmatch(r"[0-9a-f]{64}", identifier) is not None)
            inspected = run("container", "inspect", identifier)
            require(inspected.returncode == 0)
            info = json.loads(inspected.stdout)[0]
            labels = info["Config"]["Labels"]
            service = labels.get("com.docker.compose.service")
            require(
                info["Id"] == identifier and labels.get("com.docker.compose.project") == project
            )
            require(service in {"api", "worker", "db", "gateway", "migrate"})
            record = {"service": service, **state_summary(info)}
            if service in {"api", "worker", "migrate"}:
                record["working_dir_is_app"] = info["Config"].get("WorkingDir") == "/app"
            logs = run("logs", "--tail", "60", identifier)
            record["logs"] = log_summary(logs.stdout + "\n" + logs.stderr)
            if service in {"api", "worker"} and record["status"] == "running":
                inside = run("exec", identifier, "python", "-c", INSIDE)
                record["inside_probe_exit_code"] = number(inside.returncode, maximum=255)
                if inside.returncode == 0:
                    try:
                        document = json.loads(inside.stdout)
                    except ValueError:
                        document = {}
                    if isinstance(document, dict):
                        record["inside"] = inside_summary(document)
            if service == "db" and record["status"] == "running":
                metadata = run(
                    "exec",
                    identifier,
                    "psql",
                    "--no-psqlrc",
                    "--no-password",
                    "-U",
                    "knowledge_vault",
                    "-d",
                    "knowledge_vault",
                    "-At",
                    "-c",
                    "SELECT version_num FROM alembic_version;",
                )
                record["schema"] = schema_summary(metadata, revisions)
            if service in {"db", "gateway"} and record["status"] == "running":
                metadata = run("exec", identifier, "sh", "-c", SHELL_METADATA)
                record["metadata_probe_exit_code"] = number(metadata.returncode, maximum=255)
                if metadata.returncode == 0:
                    record["inside"] = shell_metadata_summary(metadata.stdout)
            services.append(record)
        records.append({"project": project, "services": services})
    return records


def main():
    require(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    )
    temporary = Path(os.environ["RUNNER_TEMP"]).resolve()
    root = temporary / "standalone-podman-lifecycle"
    if not root.exists():
        print("PODMAN_FAILURE_DIAGNOSTICS " + json.dumps({"fixtures": []}))
        return
    backend = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "deploy/standalone/podman-engine.py")
    )
    identity = backend["podman_configuration"](backend_call)
    print(
        "PODMAN_FAILURE_DIAGNOSTICS "
        + json.dumps({"fixtures": collect(root, temporary, identity["engine_id"])}, sort_keys=True)
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("PODMAN_FAILURE_DIAGNOSTICS " + json.dumps({"status": "refused"}))
        raise SystemExit(1) from None
