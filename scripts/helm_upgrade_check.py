#!/usr/bin/env python3
"""Refuse a Helm upgrade that changes more than the verified image digests.

Renders the chart with the operator's values and the delivery bundle's images.yaml and compares
the result, object by object, with what the release currently holds (manifest and hooks).
Read-only: it runs `helm status`, `helm get` and `helm template`, writes no files and never prints
a configuration value.

Exit status: 0 only expected image changes (or an accepted difference), 1 other differences,
2 the comparison could not be made.

Comparison is deliberately stricter than YAML typing: an unquoted scalar that any parser might
read as something else than text (number, date, boolean) is compared as written, so two spellings
are never taken for equal. A manifest that parsers can read in more than one way despite that (the
"!" tag, a "<<" merge key, keys that may become the same JSON key) is refused. Only known structural
field names are printed.

It does not see changes made to live objects behind Helm's back; use `kubectl diff` for those.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import yaml

IMAGE_ROLES = ("image", "backupImage", "dashboard.image")
# The only places where the chart puts a bundle image, and which one belongs there:
# (apiVersion, kind, object name suffix, container list, container name).
IMAGE_SLOTS = {
    ("apps/v1", "Deployment", "api", "containers", "api"): "image",
    ("apps/v1", "Deployment", "api", "initContainers", "wait-for-migration"): "image",
    ("apps/v1", "Deployment", "worker", "containers", "worker"): "image",
    ("apps/v1", "Deployment", "worker", "initContainers", "wait-for-migration"): "image",
    ("apps/v1", "Deployment", "dashboard", "containers", "dashboard"): "dashboard.image",
    ("batch/v1", "Job", "migration", "containers", "migrate"): "image",
    ("batch/v1", "CronJob", "watchdog", "containers", "watchdog"): "image",
    ("batch/v1", "CronJob", "backup", "containers", "backup"): "backupImage",
}
BUILTIN_GROUPS = {"", "apps", "batch", "networking.k8s.io", "policy", "rbac.authorization.k8s.io"}
BUILTIN_KINDS = set(
    [
        "ClusterRole",
        "ClusterRoleBinding",
        "ConfigMap",
        "CronJob",
        "DaemonSet",
        "Deployment",
        "Ingress",
        "Job",
        "Namespace",
        "NetworkPolicy",
        "PersistentVolume",
        "PersistentVolumeClaim",
        "PodDisruptionBudget",
        "Role",
        "RoleBinding",
        "Secret",
        "Service",
        "ServiceAccount",
        "StatefulSet",
    ]
)
# Field names that may be printed. Everything else may be a name the operator chose.
FIELDS = set(
    [
        "accessModes",
        "activeDeadlineSeconds",
        "affinity",
        "allowPrivilegeEscalation",
        "annotations",
        "apiGroups",
        "args",
        "automountServiceAccountToken",
        "backend",
        "backoffLimit",
        "binaryData",
        "capabilities",
        "cidr",
        "claimName",
        "clusterIP",
        "command",
        "concurrencyPolicy",
        "configMap",
        "configMapKeyRef",
        "containerPort",
        "containers",
        "data",
        "drop",
        "egress",
        "emptyDir",
        "env",
        "envFrom",
        "exec",
        "failureThreshold",
        "from",
        "fsGroup",
        "host",
        "hostNetwork",
        "hostPID",
        "hostPath",
        "hosts",
        "http",
        "httpGet",
        "image",
        "imagePullPolicy",
        "imagePullSecrets",
        "ingress",
        "ingressClassName",
        "initContainers",
        "initialDelaySeconds",
        "ipBlock",
        "jobTemplate",
        "key",
        "labels",
        "limits",
        "livenessProbe",
        "matchExpressions",
        "matchLabels",
        "metadata",
        "mountPath",
        "name",
        "namespace",
        "namespaceSelector",
        "nodeSelector",
        "path",
        "paths",
        "pathType",
        "periodSeconds",
        "persistentVolumeClaim",
        "podSelector",
        "policyTypes",
        "port",
        "ports",
        "privileged",
        "protocol",
        "readinessProbe",
        "readOnly",
        "readOnlyRootFilesystem",
        "replicas",
        "requests",
        "resourceNames",
        "resources",
        "restartPolicy",
        "roleRef",
        "rules",
        "runAsGroup",
        "runAsNonRoot",
        "runAsUser",
        "schedule",
        "secret",
        "secretKeyRef",
        "secretName",
        "securityContext",
        "selector",
        "service",
        "serviceAccountName",
        "spec",
        "startupProbe",
        "storage",
        "storageClassName",
        "strategy",
        "stringData",
        "subjects",
        "suspend",
        "targetPort",
        "tcpSocket",
        "template",
        "timeoutSeconds",
        "tls",
        "to",
        "tolerations",
        "type",
        "value",
        "valueFrom",
        "verbs",
        "volumeClaimTemplates",
        "volumeMounts",
        "volumeName",
        "volumes",
    ]
)
# Keys below these are chosen by the operator even when they look like field names.
PRIVATE_MAPS = {
    "annotations",
    "labels",
    "matchLabels",
    "data",
    "binaryData",
    "stringData",
    "nodeSelector",
}
RESOURCE_NAMES = {"cpu", "memory", "ephemeral-storage", "storage"}
# Unquoted text that some YAML parser may type as something other than a string.
AMBIGUOUS = re.compile(r"(?:[-+.0-9].*|<<|=|(?i:y|n|yes|no|true|false|on|off))\Z", re.DOTALL)
NULLS = {"", "~", "null", "Null", "NULL"}
Key = tuple[str, str, str, str]
Path_ = tuple[Any, ...]


@dataclass(frozen=True)
class Plain:
    """A scalar kept as written, because its type depends on who reads it."""

    text: str


def key_reading(key: Any) -> tuple[str, str]:
    """What a mapping key may become in JSON, erring towards calling two keys the same."""
    written = text(key)
    if written.startswith("tag:yaml.org,2002:"):  # an explicitly typed scalar
        written = written.partition(" ")[2]
    lowered = written.lower()
    if lowered in ("y", "yes", "true", "on"):
        return "boolean", "true"
    if lowered in ("n", "no", "false", "off"):
        return "boolean", "false"
    number = key_number(lowered.replace("_", ""))
    return ("text", written) if number is None else ("number", number)


def key_number(written: str) -> str | None:
    """A number in the single precision Kubernetes keeps for keys, or None for other text."""
    unsigned = written.lstrip("+-")
    sign = -1 if written.startswith("-") else 1
    if unsigned in (".inf", ".nan"):
        return unsigned if unsigned == ".nan" else repr(sign * math.inf)
    try:
        if re.fullmatch(r"[-+]?0[0-7]+", written):
            value = float(int(written, 8))
        elif re.match(r"[-+]?0[box]", written):
            value = float(int(written, 0))
        else:
            value = float(written)
        return repr(struct.unpack("f", struct.pack("f", value))[0] + 0.0)
    except OverflowError:
        return repr(sign * math.inf)
    except ValueError:
        return None


def text(value: Any) -> str:
    return value.text if isinstance(value, Plain) else str(value)


def key_order(key: Any) -> tuple[bool, str]:
    return isinstance(key, Plain), text(key)


class CheckError(Exception):
    """The comparison could not be made. The message never contains configuration."""


def read_mapping(path: Path, what: str) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise CheckError(f"{what} file cannot be read: {error.strerror}") from None
    except (ValueError, yaml.YAMLError):
        raise CheckError(f"{what} file is not valid YAML") from None
    if not isinstance(loaded, dict) or not loaded:
        raise CheckError(f"{what} file is empty or not a mapping")
    return loaded


def image_references(path: Path) -> dict[str, str]:
    """Return the three pinned references, refusing an images file that sets anything else."""
    remaining = read_mapping(path, "images")
    references = {}
    for role in IMAGE_ROLES:
        keys = role.split(".")
        parents, node = [], remaining
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                raise CheckError(f"images file does not pin {role}")
            parents.append((node, key))
            node = node[key]
        if not isinstance(node, dict) or set(node) - {"repository", "digest", "tag"}:
            raise CheckError(f"images file has unexpected settings in {role}")
        name, digest = node.get("repository"), node.get("digest")
        if not name or not str(digest).startswith("sha256:") or len(str(digest)) != 71:
            raise CheckError(f"images file does not pin {role} by digest")
        references[role] = f"{name}@{digest}"
        for parent, key in reversed(parents):
            if key == keys[-1] or not parent[key]:
                del parent[key]
    if remaining:
        raise CheckError("images file sets something other than the three images")
    return references


class ManifestLoader(yaml.SafeLoader):
    """Loads every scalar as a string, null or Plain: nothing is converted."""

    yaml_implicit_resolvers: ClassVar[dict[str, Any]] = {}  # pyright: ignore[reportIncompatibleVariableOverride]

    def compose_scalar_node(self, anchor: Any) -> Any:
        # "! yes" is the text "yes" to Kubernetes, but PyYAML reads it like an untagged yes.
        if self.peek_event().tag == "!":
            raise CheckError('a manifest uses the "!" tag')
        return super().compose_scalar_node(anchor)

    def resolve(self, kind: Any, value: Any, implicit: Any) -> Any:
        if kind is yaml.ScalarNode and implicit[0]:
            if value in NULLS:
                return "tag:yaml.org,2002:null"
            if AMBIGUOUS.match(value):
                return "!plain"
        return super().resolve(kind, value, implicit)


def construct_plain(loader: ManifestLoader, node: Any) -> Plain:
    return Plain(loader.construct_scalar(node))


def construct_tagged(loader: ManifestLoader, node: Any) -> Plain:
    return Plain(f"{node.tag} {loader.construct_scalar(node)}")


def construct_mapping(loader: ManifestLoader, node: Any) -> dict[Any, Any]:
    """Keys keep the same distinction as values: an unquoted `yes` is not the string "yes"."""
    result: dict[Any, Any] = {}
    readings: dict[tuple[str, str], bool] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key is None:
            key = Plain(key_node.value)
        if not isinstance(key, (str, Plain)) or key in result:
            raise CheckError("a manifest has a duplicate or non-scalar mapping key")
        if key == Plain("<<"):  # which value wins depends on the order of the keys
            raise CheckError('a manifest uses a "<<" merge key')
        if isinstance(key, Plain) and key.text.startswith("tag:yaml.org,2002:binary "):
            # Kubernetes decodes it to text that may equal another key.
            raise CheckError('a manifest has a "!!binary" mapping key')
        # Kubernetes keeps one of two keys that become the same, chosen by order or by chance.
        reading, plain = key_reading(key), isinstance(key, Plain)
        if reading in readings and (plain or readings[reading]):
            raise CheckError("a manifest has mapping keys that may become the same key")
        readings[reading] = readings.get(reading, False) or plain
        result[key] = loader.construct_object(value_node, deep=True)
    return result


ManifestLoader.add_constructor("!plain", construct_plain)
ManifestLoader.add_constructor("tag:yaml.org,2002:map", construct_mapping)
for tag in ("int", "float", "bool", "timestamp", "binary"):
    ManifestLoader.add_constructor(f"tag:yaml.org,2002:{tag}", construct_tagged)


def objects(document: str, namespace: str) -> dict[Key, Any]:
    try:
        loaded = list(yaml.load_all(document, Loader=ManifestLoader))
    except (ValueError, yaml.YAMLError):
        raise CheckError("a manifest is not valid YAML") from None
    result: dict[Key, Any] = {}
    for item in loaded:
        if item is None:
            continue
        try:
            metadata = item["metadata"]
            key = (
                text(item["apiVersion"]),
                text(item["kind"]),
                text(metadata.get("namespace") or namespace),
                text(metadata["name"]),
            )
        except (KeyError, TypeError, AttributeError):
            raise CheckError("a manifest holds something that is not a named object") from None
        if key in result:
            raise CheckError("a manifest holds two objects with the same identity")
        result[key] = item
    if not result:
        raise CheckError("a manifest holds no objects")
    return result


def differences(old: Any, new: Any, path: Path_ = ()) -> list[tuple[str, Path_, Any, Any]]:
    """Return (operation, path, before, after). List indexes are int, mapping keys str."""
    if isinstance(old, dict) and isinstance(new, dict):
        found = []
        for key in sorted(set(old) | set(new), key=key_order):
            if key not in old:
                found.append(("add", (*path, key), None, new[key]))
            elif key not in new:
                found.append(("remove", (*path, key), old[key], None))
            else:
                found += differences(old[key], new[key], (*path, key))
        return found
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        pairs = enumerate(zip(old, new, strict=True))
        return [d for i, pair in pairs for d in differences(*pair, (*path, i))]
    return [] if type(old) is type(new) and old == new else [("replace", path, old, new)]


def entry_order(entry: tuple[Any, Any]) -> tuple[bool, str]:
    return key_order(entry[0])


def canonical(value: Any) -> Any:
    """An unambiguous JSON form: every list says what it stands for."""
    if isinstance(value, dict):
        entries = sorted(value.items(), key=entry_order)
        return ["map", [[canonical(k), canonical(v)] for k, v in entries]]
    if isinstance(value, list):
        return ["list", [canonical(v) for v in value]]
    if isinstance(value, Plain):
        return ["plain", value.text]
    return value


def repository(reference: str) -> str:
    name = reference.split("@")[0]
    head, _, tag = name.rpartition(":")
    return head if head and "/" not in tag else name


def is_image_update(
    key: Key,
    item: Any,
    path: Path_,
    old: Any,
    new: Any,
    images: dict[str, str],
    release: str,
    namespace: str,
) -> bool:
    """Whether this is a chart-owned container moving to its own image from the bundle."""
    api_version, kind, _, name = key
    pod = (
        ("spec", "jobTemplate", "spec", "template", "spec")
        if kind == "CronJob"
        else ("spec", "template", "spec")
    )
    if len(path) != len(pod) + 3 or path[: len(pod)] != pod or path[-1] != "image":
        return False
    containers, index = path[-3], path[-2]
    if containers not in ("containers", "initContainers") or not isinstance(index, int):
        return False
    node = item
    for part in (*pod, containers, index):
        node = node[part]
    labels = item["metadata"].get("labels") or {}
    if key[2] != namespace or text(labels.get("app.kubernetes.io/instance")) != release:
        return False
    for (version, slot_kind, suffix, slot_list, container), role in IMAGE_SLOTS.items():
        if (
            (version, slot_kind, slot_list) == (api_version, kind, containers)
            and name.endswith(f"-{suffix}")
            and text(node.get("name")) == container
        ):
            return (
                isinstance(old, str) and new == images[role] and repository(old) == repository(new)
            )
    return False


def safe_path(path: Path_, builtin: bool) -> str:
    shown: list[str] = []
    previous = ""
    for part in path:
        if isinstance(part, int):
            shown.append(str(part))
            continue
        if not isinstance(part, str):  # a key whose type depends on the reader
            shown.append("*")
            break
        hidden = part not in FIELDS or previous in PRIVATE_MAPS or (not builtin and bool(shown))
        if previous in ("limits", "requests"):
            hidden = part not in RESOURCE_NAMES or not builtin
        if hidden:
            shown.append("*")
            break
        shown.append(part)
        previous = part
    return ".".join(shown)


@dataclass
class Comparison:
    lines: list[str]
    updated: int
    fingerprint: str
    details: list[Any]


def compare(
    old: dict[Key, Any],
    new: dict[Key, Any],
    images: dict[str, str],
    release: str,
    namespace: str,
    show_names: bool = False,
) -> Comparison:
    """Compare the objects. Lines are safe to print; details hold configuration."""
    lines: list[str] = []
    material: list[Any] = []
    updated = 0

    def builtin(key: Key) -> bool:
        group = key[0].rpartition("/")[0]
        return group in BUILTIN_GROUPS and key[1] in BUILTIN_KINDS

    def label(key: Key) -> str:
        if show_names:
            return f"{key[1]} {key[3]}"
        digest = hashlib.sha256("/".join(key).encode()).hexdigest()[:8]
        return f"{key[1] if builtin(key) else 'CustomObject'} #{digest}"

    for key in sorted(set(old) | set(new)):
        if key not in new:
            lines.append(f"REMOVED {label(key)}")
            material.append(["remove-object", key, [], canonical(old[key]), None])
        elif key not in old:
            lines.append(f"ADDED   {label(key)}")
            material.append(["add-object", key, [], None, canonical(new[key])])
        else:
            for operation, path, before, after in differences(old[key], new[key]):
                if operation == "replace" and is_image_update(
                    key, new[key], path, before, after, images, release, namespace
                ):
                    updated += 1
                    continue
                lines.append(f"CHANGED {label(key)}: {safe_path(path, builtin(key))}")
                where = [canonical(part) for part in path]
                material.append([operation, key, where, canonical(before), canonical(after)])
    encoded = json.dumps(material, sort_keys=True).encode()
    return Comparison(lines, updated, hashlib.sha256(encoded).hexdigest()[:16], material)


def write_details(path: Path, details: list[Any]) -> None:
    """Create a new owner-only file; an existing file or link is never written through."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            json.dump(details, target, indent=1)
    except OSError as error:
        raise CheckError(f"details file cannot be created: {error.strerror}") from None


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


def release_state(args: argparse.Namespace) -> tuple[str, str]:
    """Return the manifest and hooks of one revision, and how to name what was compared."""
    if args.baseline:
        try:
            saved = "\n---\n".join(p.read_text(encoding="utf-8") for p in args.baseline)
        except (OSError, UnicodeError):
            raise CheckError("a baseline file cannot be read") from None
        return saved, "the saved baseline"
    target = (args.release, "-n", args.namespace)

    def deployed_revision() -> int:
        status = helm(args.helm, "status", *target, "-o", "json", show_errors=args.show_helm_errors)
        try:
            loaded = json.loads(status)
            state, revision = loaded["info"]["status"], int(loaded["version"])
        except (ValueError, KeyError, TypeError):
            raise CheckError("helm status returned no release status and revision") from None
        if state != "deployed":
            raise CheckError("the latest revision is not deployed; compare with --baseline instead")
        return revision

    revision = deployed_revision()
    parts = "\n---\n".join(
        helm(
            args.helm,
            "get",
            part,
            *target,
            "--revision",
            str(revision),
            show_errors=args.show_helm_errors,
        )
        for part in ("manifest", "hooks")
    )
    if deployed_revision() != revision:
        raise CheckError("the release changed during the comparison; run it again")
    return parts, f"revision {revision}"


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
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
    parser.add_argument(
        "--details",
        type=Path,
        help="write the differences with their values to this new owner-only file",
    )
    parser.add_argument(
        "--show-names", action="store_true", help="print object names and kinds (may be private)"
    )
    parser.add_argument(
        "--show-helm-errors",
        action="store_true",
        help="print Helm's error output (may contain configuration)",
    )
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    images = image_references(args.images)
    for path in args.values:
        read_mapping(path, "values")
    command = ["template", args.release, args.chart, "-n", args.namespace, "--is-upgrade"]
    if args.kube_version:
        command += ["--kube-version", args.kube_version]
    for path in (*args.values, args.images):
        command += ["-f", str(path)]
    rendered = objects(helm(args.helm, *command, show_errors=args.show_helm_errors), args.namespace)
    state, source = release_state(args)
    old = objects(state, args.namespace)
    result = compare(old, rendered, images, args.release, args.namespace, args.show_names)
    if args.details:
        write_details(args.details, result.details)
    print(f"compared with {source}: {len(old)} objects; expected image updates: {result.updated}")
    if not result.lines:
        print("no other differences")
        return 0
    print("\n".join(result.lines))
    if args.accept == result.fingerprint:
        print(f"accepted reviewed differences {result.fingerprint}")
        return 0
    print(
        f"REFUSED: {len(result.lines)} other differences, fingerprint {result.fingerprint}",
        file=sys.stderr,
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    if args.show_names or args.show_helm_errors:
        print("warning: the output may now contain private configuration", file=sys.stderr)
    try:
        return run(args)
    except CheckError as error:
        print(f"helm-upgrade-check: cannot compare: {error}", file=sys.stderr)
    except Exception as error:  # a traceback could quote configuration
        print(
            f"helm-upgrade-check: cannot compare: internal error ({type(error).__name__})",
            file=sys.stderr,
        )
    return 2


if __name__ == "__main__":
    sys.exit(main())
