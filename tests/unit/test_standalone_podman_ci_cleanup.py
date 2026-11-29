"""Cleanup must refuse unrelated resources before making any Docker mutation."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "standalone_podman_ci_cleanup", ROOT / "scripts/ci/standalone_podman_ci_cleanup.py"
)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
CleanupRefused, cleanup, main = module.CleanupRefused, module.cleanup, module.main

PROJECT = "kv" + "a" * 24
CONTAINER = "c" * 64
NETWORK = "d" * 64
OUTSIDE = "f" * 64
IMAGE = "sha256:" + "b" * 64
ANCHOR = PROJECT + "-anchor-" + "e" * 24


@pytest.fixture(autouse=True)
def identity_probe(monkeypatch):
    # Production uses the same native rootless/socket/store verifier as the
    # controller; backend tests independently cover that verifier's trust guards.
    monkeypatch.setattr(module, "engine_identity", lambda run: run("info").strip())


class Engine:
    def __init__(self, fault=""):
        self.fault = fault
        self.mutations = []

    def __call__(self, *args):
        if args[:1] == ("info",):
            return "other-engine" if self.fault == "engine" else "fixture-engine"
        if args[:1] == ("ps",):
            query = args[-1]
            if query.startswith("label="):
                if self.fault == "too_many_containers":
                    return "\n".join(str(i) for i in range(257))
                return CONTAINER
            if query.startswith("network="):
                return CONTAINER + ("\n" + OUTSIDE if self.fault == "network_user" else "")
            if query.startswith("volume="):
                return CONTAINER + ("\n" + OUTSIDE if self.fault == "volume_user" else "")
            if query.startswith("ancestor="):
                return CONTAINER + ("\n" + OUTSIDE if self.fault == "image_user" else "")
        if args == ("inspect", CONTAINER):
            return json.dumps(
                [
                    {
                        "Id": CONTAINER,
                        "Name": "/" + ANCHOR,
                        "Config": {
                            "Image": IMAGE,
                            "CreateCommand": []
                            if self.fault == "missing_create_request"
                            else [
                                "podman",
                                "--remote=false",
                                "create",
                                "--userns=host",
                                "--user",
                                "0:0",
                                "--pull=never",
                                "--name",
                                ANCHOR,
                                "--network",
                                "none",
                                "--label",
                                "knowledge-vault.instance=" + PROJECT,
                                "--mount",
                                "type=volume,"
                                + (
                                    "src=fixture-volume,"
                                    if self.fault == "unrelated_volume"
                                    else ""
                                )
                                + "dst=/run/kv-secrets",
                                "--entrypoint",
                                "/bin/true",
                                IMAGE,
                            ],
                            "Labels": {
                                "knowledge-vault.instance": "unrelated"
                                if self.fault == "container_label"
                                else PROJECT,
                                "com.docker.compose.project": "unrelated"
                                if self.fault == "container_label"
                                else PROJECT,
                            },
                        },
                        "HostConfig": {
                            "NetworkMode": "none",
                            "Mounts": [
                                {
                                    "Type": "volume",
                                    "Target": "/run/kv-secrets",
                                    **(
                                        {"Source": "fixture-volume"}
                                        if self.fault == "unrelated_volume"
                                        else {}
                                    ),
                                }
                            ],
                        },
                        "Mounts": [
                            {
                                "Type": "volume",
                                "Name": "fixture-volume",
                                "Destination": "/run/kv-secrets",
                            },
                            {"Type": "bind"},
                        ],
                    }
                ]
            )
        if args == ("volume", "inspect", "fixture-volume"):
            return json.dumps(
                [
                    {
                        "Name": "wrong" if self.fault == "volume_identity" else "fixture-volume",
                        "Driver": "local",
                        "Options": None,
                        "Anonymous": self.fault != "volume_unowned",
                    }
                ]
            )
        if args[:2] == ("network", "ls"):
            return NETWORK
        if args == ("network", "inspect", NETWORK):
            return json.dumps(
                [
                    {
                        "labels": {
                            "com.docker.compose.project": "unrelated"
                            if self.fault == "network_label"
                            else PROJECT
                        },
                        "Containers": {OUTSIDE if self.fault == "network_user" else CONTAINER: {}},
                    }
                ]
            )
        if args == ("image", "inspect", IMAGE):
            tags = ["localhost/knowledge-vault:standalone-test"]
            if self.fault == "image_tag":
                tags.append("unrelated:keep")
            return json.dumps([{"Id": IMAGE, "RepoTags": tags}])
        if args[:1] == ("rm",) or args[:2] in {
            ("network", "rm"),
            ("volume", "rm"),
            ("image", "rm"),
        }:
            self.mutations.append(args)
            return ""
        raise AssertionError(args)


def fixture(tmp_path):
    root = tmp_path / "standalone-lifecycle"
    config = root / "test_native" / "full" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {
                "engine": "podman",
                "engine_id": "fixture-engine",
                "project": PROJECT,
                "resource_intents": [
                    {
                        "name": ANCHOR,
                        "image": IMAGE,
                        "destination": "/run/kv-secrets",
                        "container_id": CONTAINER,
                    }
                ],
                "anchors": [CONTAINER],
            }
        )
    )
    return root


def test_cleanup_removes_only_verified_exact_ids(tmp_path):
    root = fixture(tmp_path)
    engine = Engine()
    result = cleanup(root, tmp_path, [IMAGE, IMAGE], engine)
    assert result == {"projects": 1, "containers": 1, "networks": 1, "volumes": 1, "images": 1}
    assert engine.mutations == [
        ("rm", "--force", CONTAINER),
        ("network", "rm", NETWORK),
        ("volume", "rm", "fixture-volume"),
        ("image", "rm", IMAGE),
    ]


@pytest.mark.parametrize(
    "fault",
    [
        "engine",
        "container_label",
        "network_label",
        "network_user",
        "volume_user",
        "image_user",
        "image_tag",
        "too_many_containers",
        "volume_identity",
        "volume_unowned",
        "missing_create_request",
    ],
)
def test_cleanup_refuses_shared_or_unverified_resources_before_any_mutation(tmp_path, fault):
    root = fixture(tmp_path)
    engine = Engine(fault)
    with pytest.raises(CleanupRefused):
        cleanup(root, tmp_path, [IMAGE], engine)
    assert engine.mutations == []


def test_cleanup_refuses_a_root_outside_runner_temp(tmp_path):
    engine = Engine()
    with pytest.raises(CleanupRefused):
        cleanup(tmp_path.parent, tmp_path, [], engine)
    assert engine.mutations == []


def test_cleanup_refuses_unrelated_volume_exclusively_used_by_fixture(tmp_path):
    root = fixture(tmp_path)
    engine = Engine("unrelated_volume")
    with pytest.raises(CleanupRefused):
        cleanup(root, tmp_path, [IMAGE], engine)
    assert engine.mutations == []


def test_cleanup_refuses_volume_without_recorded_allocation(tmp_path):
    root = fixture(tmp_path)
    config = root / "test_native" / "full" / "config.json"
    record = json.loads(config.read_text())
    record["resource_intents"] = []
    config.write_text(json.dumps(record))
    engine = Engine()
    with pytest.raises(CleanupRefused):
        cleanup(root, tmp_path, [IMAGE], engine)
    assert engine.mutations == []


def test_cleanup_refuses_config_symlink_escape(tmp_path):
    root = fixture(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (root / "test_native" / "config.json").symlink_to(outside)
    engine = Engine()
    with pytest.raises(CleanupRefused):
        cleanup(root, tmp_path, [], engine)
    assert engine.mutations == []


def test_cleanup_does_nothing_without_fixture_records_or_images(tmp_path):
    engine = Engine()
    assert cleanup(tmp_path / "standalone-lifecycle", tmp_path, [], engine) == {
        "projects": 0,
        "containers": 0,
        "networks": 0,
        "volumes": 0,
        "images": 0,
    }
    assert engine.mutations == []


def test_command_refuses_an_operator_environment(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(CleanupRefused):
        main()
