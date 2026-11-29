"""Explicit engine selection for the shared native lifecycle test contract."""

from pathlib import Path


def command_for_engine(args, *, engine: str, controller: Path) -> list[str]:
    if engine not in {"docker", "podman"}:
        raise ValueError("Unsupported lifecycle test engine")
    command = [str(value) for value in args]
    if command[0] == "docker" and engine == "podman":
        return ["podman", "--remote=false", *command[1:]]
    # Initialization selects the backend once; subsequent operations load it from
    # the durable instance record, including the real interruption harnesses.
    if (
        engine == "podman"
        and len(command) > 4
        and command[1] == str(controller)
        and command[2] == "--state"
        and command[4] in {"init", "restore"}
    ):
        command += ["--engine", "podman"]
    return command
