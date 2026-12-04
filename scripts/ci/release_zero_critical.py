"""Reject every Critical in a complete native Trivy image report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.ci import release_evidence


def require_zero_critical(document: dict, config_digest: str, architecture: str) -> None:
    """Apply existing identity and fixable-finding checks, then reject all Criticals.

    The producer must scan without severity, status, ignore or VEX filters; a JSON
    report alone cannot prove which scanner options produced it.
    """
    critical = release_evidence._scan(document, config_digest, architecture)
    if critical:
        raise ValueError(f"{len(critical)} Critical vulnerability finding(s) remain")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("layout_receipt", type=Path)
    parser.add_argument("architecture", choices=("amd64", "arm64"))
    args = parser.parse_args()
    try:
        _, report = release_evidence._read(args.report)
        _, receipt = release_evidence._read(args.layout_receipt)
        require_zero_critical(report, receipt["config_digest"], args.architecture)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, json.JSONDecodeError) as exc:
        parser.exit(1, f"zero-Critical gate refused: {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    main()
