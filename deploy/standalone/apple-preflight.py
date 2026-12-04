#!/usr/bin/env python3
"""Read-only identity checks for existing Apple Desktop and Podman Machine engines."""

import argparse
import json
import runpy
from pathlib import Path

boundary = runpy.run_path(str(Path(__file__).resolve().with_name("apple.py")))


def inspect(machine, connection):
    boundary["host_guard"]()
    desktop = boundary["DockerDesktop"]("desktop-linux").inspect()
    podman = boundary["PodmanMachine"](machine, connection).inspect()
    return {
        "schema_version": 1,
        "desktop": {"architecture": desktop["architecture"], "versions": desktop["versions"]},
        "machine": {"architecture": podman["architecture"], "versions": podman["versions"]},
        "physical_acceptance": "not-run",
        "image_and_model_inputs": "not-checked",
        "identity_binding": "not-enrolled",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--machine", required=True, help="Existing running Podman Machine name")
    parser.add_argument("--connection", required=True, help="Its existing rootless connection")
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.machine, args.connection), sort_keys=True))
    except Exception as exc:
        # Engine output and paths can contain private information.
        print(f"Apple read-only preflight refused ({type(exc).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
