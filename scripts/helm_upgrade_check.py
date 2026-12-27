#!/usr/bin/env python3
"""Refuse a Helm upgrade that changes more than the verified image digests.

Renders the chart with the operator's values and the delivery bundle's images.yaml and compares
the result, object by object, with what the release currently holds (manifest and hooks).
Read-only: it runs `helm status`, `helm get` and `helm template`, writes no files and never prints
a configuration value.

Exit status: 0 only expected image changes (or an accepted difference), 1 other differences,
2 the comparison could not be made.

It does not see changes made to live objects behind Helm's back; use `kubectl diff` for those.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

IMAGE_PATHS = (("image",), ("backupImage",), ("dashboard", "image"))
# Map keys below these names are chosen by the operator and may identify private infrastructure.
PRIVATE_MAPS = {"annotations", "labels", "matchLabels", "data", "stringData", "nodeSelector"}
Key = tuple[str, str, str, str]


class CheckError(Exception):
    """The comparison could not be made. The message never contains configuration."""


def read_mapping(path: Path, what: str) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise CheckError(f"{what} file cannot be read: {error.strerror}") from None
    except (UnicodeError, yaml.YAMLError):
        raise CheckError(f"{what} file is not valid YAML") from None
    if not isinstance(loaded, dict) or not loaded:
        raise CheckError(f"{what} file is empty or not a mapping")
    return loaded


def image_references(path: Path) -> set[str]:
    """Return the three pinned references, refusing an images file that sets anything else."""
    remaining = read_mapping(path, "images")
    references = set()
    for keys in IMAGE_PATHS:
        parents, node = [], remaining
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                raise CheckError(f"images file does not pin {'.'.join(keys)}")
            parents.append((node, key))
            node = node[key]
        if not isinstance(node, dict) or set(node) - {"repository", "digest", "tag"}:
            raise CheckError(f"images file has unexpected settings in {'.'.join(keys)}")
        repository, digest = node.get("repository"), node.get("digest")
        if not repository or not str(digest).startswith("sha256:") or len(str(digest)) != 71:
            raise CheckError(f"images file does not pin {'.'.join(keys)} by digest")
        references.add(f"{repository}@{digest}")
        for parent, key in reversed(parents):
            if key == keys[-1] or not parent[key]:
                del parent[key]
    if remaining:
        raise CheckError("images file sets something other than the three images")
    return references


def objects(document: str, namespace: str) -> dict[Key, Any]:
    try:
        loaded = list(yaml.safe_load_all(document))
    except yaml.YAMLError:
        raise CheckError("a manifest is not valid YAML") from None
    result: dict[Key, Any] = {}
    for item in loaded:
        if item is None:
            continue
        try:
            metadata = item["metadata"]
            key = (
                str(item["apiVersion"]),
                str(item["kind"]),
                str(metadata.get("namespace") or namespace),
                str(metadata["name"]),
            )
        except (KeyError, TypeError, AttributeError):
            raise CheckError("a manifest holds something that is not a named object") from None
        if key in result:
            raise CheckError(f"two {key[1]} objects have the same name")
        result[key] = item
    if not result:
        raise CheckError("a manifest holds no objects")
    return result


def differences(
    old: Any, new: Any, path: tuple[str, ...] = ()
) -> list[tuple[tuple[str, ...], Any, Any]]:
    if isinstance(old, dict) and isinstance(new, dict):
        found = []
        for key in sorted(set(old) | set(new), key=str):
            if key not in old or key not in new:
                found.append(((*path, str(key)), old.get(key), new.get(key)))
            else:
                found += differences(old[key], new[key], (*path, str(key)))
        return found
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        return [
            d
            for i, pair in enumerate(zip(old, new, strict=True))
            for d in differences(*pair, (*path, str(i)))
        ]
    # `1`, `1.0` and `true` compare equal in Python but not to Kubernetes.
    return [] if type(old) is type(new) and old == new else [(path, old, new)]


def repository(reference: str) -> str:
    name = reference.split("@")[0]
    head, _, tag = name.rpartition(":")
    return head if head and "/" not in tag else name


def is_image_update(path: tuple[str, ...], old: Any, new: Any, images: set[str]) -> bool:
    return (
        len(path) >= 3
        and path[-1] == "image"
        and path[-3] in {"containers", "initContainers"}
        and isinstance(old, str)
        and new in images
        and repository(old) == repository(new)
    )


def safe_path(path: tuple[str, ...]) -> str:
    shown = []
    for index, part in enumerate(path):
        if index and path[index - 1] in PRIVATE_MAPS:
            shown.append("*")
            break
        shown.append(part)
    return ".".join(shown)


def compare(
    old: dict[Key, Any], new: dict[Key, Any], images: set[str], show_names: bool
) -> tuple[list[str], int, str]:
    """Return redacted report lines, the image update count and a fingerprint of the differences."""
    lines: list[str] = []
    material: list[Any] = []
    updated = 0

    def label(key: Key) -> str:
        name = (
            key[3] if show_names else "#" + hashlib.sha256("/".join(key).encode()).hexdigest()[:8]
        )
        return f"{key[1]} {name}"

    for key in sorted(set(old) | set(new)):
        if key not in new:
            lines.append(f"REMOVED {label(key)}")
            material.append([key, "removed", old[key]])
        elif key not in old:
            lines.append(f"ADDED   {label(key)}")
            material.append([key, "added", new[key]])
        else:
            for path, before, after in differences(old[key], new[key]):
                if is_image_update(path, before, after, images):
                    updated += 1
                    continue
                lines.append(f"CHANGED {label(key)}: {safe_path(path)}")
                material.append([key, path, before, after])
    encoded = json.dumps(material, sort_keys=True, default=str).encode()
    return lines, updated, hashlib.sha256(encoded).hexdigest()[:16]


def helm(binary: str, *arguments: str, show_errors: bool = False) -> str:
    try:
        completed = subprocess.run(  # noqa: S603 - the operator chooses the helm binary
            [binary, *arguments], capture_output=True, text=True, check=False
        )
    except OSError as error:
        raise CheckError(f"helm cannot be run: {error.strerror}") from None
    if completed.returncode:
        if show_errors:
            print(completed.stderr, file=sys.stderr)
        # Helm quotes values and template source in errors, so they are not repeated by default.
        raise CheckError(
            f"helm {arguments[0]} failed with status {completed.returncode} "
            "(--show-helm-errors prints its message, which may contain configuration)"
        )
    return completed.stdout


def release_state(args: argparse.Namespace) -> str:
    if args.baseline:
        try:
            return "\n---\n".join(p.read_text(encoding="utf-8") for p in args.baseline)
        except (OSError, UnicodeError):
            raise CheckError("a baseline file cannot be read") from None
    target = (args.release, "-n", args.namespace)
    status = helm(args.helm, "status", *target, "-o", "json", show_errors=args.show_helm_errors)
    try:
        deployed = json.loads(status)["info"]["status"] == "deployed"
    except (ValueError, KeyError, TypeError):
        raise CheckError("helm status returned no release status") from None
    if not deployed:
        raise CheckError("the latest revision is not deployed; compare with --baseline instead")
    return "\n---\n".join(
        helm(args.helm, "get", part, *target, show_errors=args.show_helm_errors)
        for part in ("manifest", "hooks")
    )


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--release", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--chart", required=True, help="the chart from the delivery bundle")
    parser.add_argument("-f", "--values", type=Path, action="append", required=True)
    parser.add_argument("--images", type=Path, required=True, help="images.yaml of the bundle")
    parser.add_argument(
        "--baseline",
        type=Path,
        action="append",
        help="saved manifest and hooks to compare with instead of the live release",
    )
    parser.add_argument("--kube-version")
    parser.add_argument("--helm", default="helm")
    parser.add_argument("--accept", help="fingerprint of differences that were reviewed")
    parser.add_argument("--show-names", action="store_true", help="print object names")
    parser.add_argument("--show-helm-errors", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    try:
        images = image_references(args.images)
        for path in args.values:
            read_mapping(path, "values")
        command = ["template", args.release, args.chart, "-n", args.namespace, "--is-upgrade"]
        if args.kube_version:
            command += ["--kube-version", args.kube_version]
        for path in (*args.values, args.images):
            command += ["-f", str(path)]
        rendered = helm(args.helm, *command, show_errors=args.show_helm_errors)
        old = objects(release_state(args), args.namespace)
        lines, updated, fingerprint = compare(
            old, objects(rendered, args.namespace), images, args.show_names
        )
    except CheckError as error:
        print(f"helm-upgrade-check: cannot compare: {error}", file=sys.stderr)
        return 2
    print(f"objects in release: {len(old)}; expected image updates: {updated}")
    if not lines:
        print("no other differences")
        return 0
    print("\n".join(lines))
    if args.accept == fingerprint:
        print(f"accepted reviewed differences {fingerprint}")
        return 0
    print(f"REFUSED: {len(lines)} other differences, fingerprint {fingerprint}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
