"""Publisher contract controls, real local authorization signatures, and immutable recovery."""

import copy
import datetime as dt
import io
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.ci import native_runtime_evidence, release_manifest, release_publish, release_trust
from scripts.ci import release_assets as assets
from scripts.ci import release_context as context
from scripts.ci import release_inputs as inputs
from scripts.ci.release_candidate import assemble
from test_release_candidate import native_export
from test_release_trust import evidence as trust_evidence


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    return trust_evidence.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def api_policy(evidence):
    policy = release_trust.policy_document(evidence["policy"].read_bytes())
    source, tag = policy["source"], policy["tag"]
    environment = {
        "GITHUB_REPOSITORY": release_trust.REPOSITORY,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/tags/" + tag,
        "GITHUB_SHA": source,
        "GITHUB_WORKFLOW_REF": (
            f"{release_trust.REPOSITORY}/{release_trust.WORKFLOW}@refs/tags/{tag}"
        ),
    }
    documents = {
        "/branches/main": {
            "protected": True,
            "commit": {"sha": source},
            "protection": {
                "enabled": True,
                "required_status_checks": {
                    "enforcement_level": "everyone",
                    "contexts": [],
                    "checks": [{"context": name, "app_id": 15368} for name in release_trust.CHECKS],
                },
            },
        },
        "/git/ref/tags/" + tag: {
            "object": {
                "sha": policy["tag_object"],
                "type": "tag",
                "url": f"https://api.github.com/repos/{release_trust.REPOSITORY}/git/tags/{policy['tag_object']}",
            }
        },
        "/git/tags/" + policy["tag_object"]: {
            "tag": tag,
            "object": {"type": "commit", "sha": source},
            "verification": {"verified": True},
        },
        "/actions/runs/123456": {
            "head_sha": source,
            "head_branch": "main",
            "status": "completed",
            "conclusion": "success",
            "event": "workflow_dispatch",
            "run_attempt": 1,
            "path": release_trust.REHEARSAL,
            "repository": {"full_name": release_trust.REPOSITORY},
        },
    }
    runs = [
        {
            "name": name,
            "head_sha": source,
            "status": "completed",
            "conclusion": "success",
            "app": {"slug": "github-actions", "id": 15368},
        }
        for name in release_trust.CHECKS
    ]
    artifacts = [
        {
            "name": name,
            "expired": False,
            "workflow_run": {"head_sha": source},
            "digest": "sha256:" + "1" * 64,
        }
        for name in [
            *(f"native-{kind}-{arch}" for kind in ("app", "backup") for arch in ("amd64", "arm64")),
            *(name for _, _, _, name in native_runtime_evidence.runtime_matrix()),
        ]
    ]
    jobs = [
        {
            "name": "native-runtime-gate",
            "head_sha": source,
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "success",
        }
    ]

    class API:
        def branch_rules(self):
            return documents.get("/rules/branches/main", [])

        def get(self, suffix):
            return documents[suffix]

        def pages(self, suffix, field):
            return {"check_runs": runs, "jobs": jobs, "artifacts": artifacts}[field]

    return SimpleNamespace(
        policy=policy,
        environment=environment,
        api=API(),
        documents=documents,
        checks=runs,
        artifacts=artifacts,
        jobs=jobs,
    )


def test_context_produces_exact_consumer_statements(api_policy):
    item = api_policy
    result = context.produce(item.policy, item.api, item.environment)
    assert result == release_trust.statements(
        item.policy, release_trust.digest(release_manifest.canonical(item.policy))
    )


@pytest.mark.parametrize("failure", [None, "missing", "not-strict", "wrong-app", "unbound", "api"])
def test_context_effective_ruleset(api_policy, failure):
    item = api_policy
    item.documents["/branches/main"]["protection"] = {"enabled": False}
    entries = [{"context": name, "integration_id": 15368} for name in release_trust.CHECKS]
    parameters = {
        "strict_required_status_checks_policy": True,
        "required_status_checks": entries,
    }
    item.documents["/rules/branches/main"] = [
        {"type": "required_status_checks", "parameters": parameters}
    ]
    if failure == "missing":
        entries.pop()
    elif failure == "not-strict":
        parameters["strict_required_status_checks_policy"] = False
    elif failure == "wrong-app":
        entries[0]["integration_id"] = 123
    elif failure == "unbound":
        entries[0].pop("integration_id")
    elif failure == "api":

        def unavailable():
            raise context.ContextError("API refused")

        item.api.branch_rules = unavailable
    if failure is None:
        assert context.produce(item.policy, item.api, item.environment) == release_trust.statements(
            item.policy, release_trust.digest(release_manifest.canonical(item.policy))
        )
    else:
        with pytest.raises(context.ContextError):
            context.produce(item.policy, item.api, item.environment)


@pytest.mark.parametrize(
    "failure",
    [
        "manual",
        "main",
        "protection",
        "admin",
        "missing-check",
        "stale-check",
        "unsigned",
        "run",
        "attempt",
        "check",
        "wrong-app",
        "duplicate",
        "artifact-expired",
        "artifact-source",
        "missing-runtime-gate",
        "failed-runtime-gate",
        "missing-runtime-artifact",
    ],
)
def test_context_refuses_untrusted_source_execution_or_protection(api_policy, failure):
    item = api_policy
    if failure == "manual":
        item.environment["GITHUB_EVENT_NAME"] = "workflow_dispatch"
    if failure == "main":
        item.documents["/branches/main"]["commit"]["sha"] = "f" * 40
    if failure == "protection":
        item.documents["/branches/main"]["protection"]["enabled"] = False
    if failure == "admin":
        item.documents["/branches/main"]["protection"]["required_status_checks"][
            "enforcement_level"
        ] = "non_admins"
    if failure == "missing-check":
        item.documents["/branches/main"]["protection"]["required_status_checks"]["checks"].pop()
    if failure == "stale-check":
        item.checks[0]["head_sha"] = "f" * 40
    if failure == "unsigned":
        item.documents["/git/tags/" + item.policy["tag_object"]]["verification"]["verified"] = False
    if failure == "run":
        item.documents["/actions/runs/123456"]["head_sha"] = "f" * 40
    if failure == "attempt":
        item.documents["/actions/runs/123456"]["run_attempt"] = 2
    if failure == "check":
        item.checks[0]["conclusion"] = "neutral"
    if failure == "wrong-app":
        item.checks[0]["app"]["id"] = 123
    if failure == "duplicate":
        item.checks.append(copy.deepcopy(item.checks[0]))
    if failure == "artifact-expired":
        item.artifacts[0]["expired"] = True
    if failure == "artifact-source":
        item.artifacts[0]["workflow_run"]["head_sha"] = "f" * 40
    if failure == "missing-runtime-gate":
        item.jobs.clear()
    if failure == "failed-runtime-gate":
        item.jobs[0]["conclusion"] = "skipped"
    if failure == "missing-runtime-artifact":
        item.artifacts.pop()
    with pytest.raises(context.ContextError):
        context.produce(item.policy, item.api, item.environment)


def test_context_detects_main_advance_during_api_validation(api_policy):
    item = api_policy
    original = item.api.get
    calls = []

    def get(suffix):
        if suffix == "/branches/main":
            calls.append(suffix)
            if len(calls) == 2:
                return {"commit": {"sha": "f" * 40}}
        return original(suffix)

    item.api.get = get
    with pytest.raises(context.ContextError, match="advanced"):
        context.produce(item.policy, item.api, item.environment)


def test_real_operator_grant_signature_and_changed_digest_refusal(tmp_path, evidence):
    policy = release_trust.policy_document(evidence["policy"].read_bytes())
    key = tmp_path / "key"
    subprocess.run(  # noqa: S603 - fixed local ephemeral key generator
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        timeout=15,
    )
    allowed = tmp_path / "allowed"
    public = " ".join(key.with_suffix(".pub").read_text().split()[:2])
    allowed.write_text("operator@example.invalid " + public + "\n")
    assessment = tmp_path / "assessment"
    assessment.write_bytes(b"bounded exact individually reviewed dispositions")
    grant = {
        "schema_version": 1,
        "source": policy["source"],
        "tag": policy["tag"],
        "policy_digest": release_trust.digest(evidence["policy"].read_bytes()),
        "candidate_manifest": policy["candidate_manifest"],
        "destinations": release_publish.AUTHORIZED_DESTINATIONS,
        "release_scope": release_publish.RELEASE_SCOPE,
        "assessment_digest": release_trust.digest(assessment.read_bytes()),
        "publication": "explicitly-authorized",
        "reviewed_on": "2026-12-03",
        "expires_on": "2026-12-05",
    }
    authorization = tmp_path / "authorization"
    authorization.write_bytes(release_manifest.canonical(grant))
    subprocess.run(  # noqa: S603 - fixed local ephemeral signature operation
        [
            "/usr/bin/ssh-keygen",
            "-Y",
            "sign",
            "-f",
            str(key),
            "-n",
            release_publish.NAMESPACE,
            str(authorization),
        ],
        check=True,
        timeout=15,
    )
    args = SimpleNamespace(
        authorization=authorization,
        allowed_signers=allowed,
        allowed_signers_digest=release_trust.digest(allowed.read_bytes()),
        authorization_signature=authorization.with_suffix(".sig"),
        assessment=assessment,
        policy=evidence["policy"],
    )
    assert release_publish.authorize(args, policy, today=dt.date(2026, 12, 3)) == grant
    assessment.write_bytes(b"unapproved replacement dispositions")
    with pytest.raises(ValueError, match="differs"):
        release_publish.authorize(args, policy, today=dt.date(2026, 12, 3))
    assessment.write_bytes(b"bounded exact individually reviewed dispositions")
    with pytest.raises(ValueError, match="expired"):
        release_publish.authorize(args, policy, today=dt.date(2026, 12, 5))
    authorization.write_bytes(authorization.read_bytes().replace(b"2026-12-05", b"2026-12-06"))
    with pytest.raises(ValueError, match="signature refused"):
        release_publish.authorize(args, policy, today=dt.date(2026, 12, 3))


@pytest.fixture
def producer(tmp_path):
    native = tmp_path / "native"
    native.mkdir()
    zips = tmp_path / "native-zips"
    zips.mkdir()
    reports = tmp_path / "assets"
    reports.mkdir()
    artifacts = []
    for kind in ("app", "backup"):
        for arch in ("amd64", "arm64"):
            name = f"native-{kind}-{arch}"
            directory = native / name
            directory.mkdir()
            native_export(directory / f"{kind}-{arch}.tar", arch)
            for filename in (
                "advisories.json",
                "sbom.cdx.json",
                "job-outcomes.json",
                "native-layout.json",
                "source-receipt.json",
            ):
                (directory / filename).write_bytes(b'{"synthetic":true}\n')
            (directory / "native-layout.json").write_bytes(
                release_manifest.canonical(
                    {
                        "architecture": "linux/" + arch,
                        "child_digest": "sha256:" + "a" * 64,
                        "config_digest": "sha256:" + "b" * 64,
                    }
                )
            )
            for filename in ("advisories.json", "sbom.cdx.json"):
                (reports / f"{kind}-{arch}.{filename}").write_bytes(
                    (directory / filename).read_bytes()
                )
            path = zips / (name + ".zip")
            with zipfile.ZipFile(path, "w") as archive:
                for member in directory.iterdir():
                    archive.write(member, member.name)
            artifacts.append(
                {
                    "name": name,
                    "expired": False,
                    "digest": release_trust.digest(path.read_bytes()),
                    "workflow_run": {"head_sha": "a" * 40},
                }
            )
    for engine, arch, suite, name in native_runtime_evidence.runtime_matrix():
        path = zips / (name + ".zip")
        value = {
            "schema_version": 1,
            "source": "a" * 40,
            "run_id": "123",
            "run_attempt": 1,
            "engine": engine,
            "architecture": arch,
            "suite": suite,
            "images": {
                kind: {
                    "child_digest": "sha256:" + "a" * 64,
                    "config_digest": "sha256:" + "b" * 64,
                }
                for kind in ("app", "backup")
            },
            "tests": sorted(native_runtime_evidence.SUITES[suite]),
            "backup_restore_retention": "passed",
        }
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("runtime.json", release_manifest.canonical(value))
        artifacts.append(
            {
                "name": name,
                "expired": False,
                "digest": release_trust.digest(path.read_bytes()),
                "workflow_run": {"head_sha": "a" * 40},
            }
        )
    app, backup = tmp_path / "app", tmp_path / "backup"
    for kind, layout in (("app", app), ("backup", backup)):
        assemble(
            native / f"native-{kind}-amd64/{kind}-amd64.tar",
            native / f"native-{kind}-arm64/{kind}-arm64.tar",
            layout,
        )

    class API:
        def pages(self, suffix, field):
            return artifacts

    return SimpleNamespace(
        policy={"source": "a" * 40, "rehearsal": {"run_id": "123", "attempt": 1}},
        api=API(),
        native=native,
        app=app,
        backup=backup,
        assets=reports,
        artifacts=artifacts,
        zips=zips,
    )


def test_original_authenticated_zip_binds_extracted_bytes_reports_and_graph(producer):
    item = producer
    inputs.verify_producer(item.policy, item.api, item.native, item.app, item.backup, item.assets)


def test_authenticated_runtime_receipt_must_match_exact_candidate(producer):
    item = producer
    name = "runtime-podman-arm64-upgrade"
    path = item.zips / (name + ".zip")
    receipt = native_runtime_evidence.read_zip(path)
    receipt["images"]["app"]["child_digest"] = "sha256:" + "f" * 64
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("runtime.json", release_manifest.canonical(receipt))
    artifact = next(entry for entry in item.artifacts if entry["name"] == name)
    artifact["digest"] = release_trust.digest(path.read_bytes())
    with pytest.raises(ValueError, match="runtime evidence differs"):
        inputs.verify_producer(
            item.policy, item.api, item.native, item.app, item.backup, item.assets
        )


def test_authenticated_malformed_zip_cannot_leave_unbound_local_tar(producer):
    item = producer
    path = item.zips / "native-app-amd64.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for member in (item.native / "native-app-amd64").iterdir():
            if not member.name.endswith(".tar"):
                archive.write(member, member.name)
    # Even if the producer API authenticates this incomplete archive, the preexisting
    # local tar must never acquire producer authenticity from an editable sidecar.
    item.artifacts[0]["digest"] = release_trust.digest(path.read_bytes())
    with pytest.raises(ValueError, match="inventory differs"):
        inputs.verify_producer(
            item.policy, item.api, item.native, item.app, item.backup, item.assets
        )


@pytest.mark.parametrize("substitution", ["zip", "extracted", "report", "graph", "producer-source"])
def test_producer_chain_rejects_locally_consistent_substitutions(producer, substitution):
    item = producer
    if substitution == "zip":
        (item.zips / "native-app-amd64.zip").write_bytes(b"not the authenticated ZIP")
    elif substitution == "extracted":
        (item.native / "native-app-amd64/source-receipt.json").write_bytes(b'{"synthetic":null}\n')
    elif substitution == "report":
        (item.assets / "app-amd64.advisories.json").write_bytes(b'{"synthetic":null}\n')
    elif substitution == "graph":
        root = release_trust.document(
            release_manifest.canonical(
                __import__("json").loads((item.app / "index.json").read_bytes())
            )
        )
        root["manifests"][0]["digest"] = "sha256:" + "f" * 64
        (item.app / "index.json").write_bytes(release_manifest.canonical(root))
    else:
        item.artifacts[0]["workflow_run"]["head_sha"] = "f" * 40
    with pytest.raises(ValueError):
        inputs.verify_producer(
            item.policy, item.api, item.native, item.app, item.backup, item.assets
        )


def native_zip(extra=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name in (
            "app-amd64.tar",
            "advisories.json",
            "sbom.cdx.json",
            "job-outcomes.json",
            "native-layout.json",
            "source-receipt.json",
        ):
            archive.writestr(name, b"synthetic")
        if extra is not None:
            archive.writestr(extra, b"untrusted")
    stream.seek(0)
    return stream


def test_safe_native_zip_requires_exact_inventory_and_refuses_traversal(tmp_path):
    inputs.extract(native_zip(), tmp_path / "valid", "app", "amd64")
    assert (tmp_path / "valid/app-amd64.tar").read_bytes() == b"synthetic"
    for extra in ("../escape", "/absolute", "app-amd64.tar", "foreign.txt"):
        with pytest.raises(ValueError, match="inventory differs"):
            inputs.extract(native_zip(extra), tmp_path / "refused", "app", "amd64")
    assert not (tmp_path / "refused").exists()


def test_release_assets_resume_draft_after_partial_upload_and_refuse_conflict(
    tmp_path, monkeypatch
):
    directory = tmp_path / "assets"
    directory.mkdir()
    (directory / "first.json").write_bytes(b"exact-first")
    (directory / "second.json").write_bytes(b"exact-second")
    remote = {"tag_name": "v1.2.3", "draft": True, "assets": [{"name": "first.json"}]}
    uploaded = {"first.json": b"exact-first"}
    commands = []
    monkeypatch.setattr(assets, "existing", lambda tag: remote)

    def command(argv):
        commands.append(argv)
        assert "--clobber" not in argv
        if argv[:2] == ["release", "download"]:
            name, path = argv[argv.index("--pattern") + 1], Path(argv[argv.index("--dir") + 1])
            (path / name).write_bytes(uploaded[name])
        elif argv[:2] == ["release", "upload"]:
            path = Path(argv[-1])
            uploaded[path.name] = path.read_bytes()
            remote["assets"].append({"name": path.name})
        elif argv[:2] == ["release", "edit"]:
            remote["draft"] = False
        else:
            pytest.fail("unexpected release mutation")

    monkeypatch.setattr(assets, "command", command)
    result = assets.publish("v1.2.3", directory)
    assert result["exact_asset_readback_verified"] is True
    assert sum(argv[:2] == ["release", "upload"] for argv in commands) == 1
    commands.clear()
    assets.publish("v1.2.3", directory)
    assert all(argv[:2] == ["release", "download"] for argv in commands)
    uploaded["first.json"] = b"conflicting immutable release"
    commands.clear()
    with pytest.raises(ValueError, match="readback differs"):
        assets.publish("v1.2.3", directory)
    assert all(argv[:2] == ["release", "download"] for argv in commands)


@pytest.fixture
def final_assets(tmp_path, monkeypatch):
    directory = tmp_path / "release"
    directory.mkdir()
    statements = tmp_path / "statements"
    statements.mkdir()
    native = {
        "standalone.tar.gz": b"exact original approved source package",
        "SHA256SUMS": b"original inventory",
    }
    policy = {
        "tag": "v1.2.3",
        "subjects": {"assets": {name: release_trust.digest(raw) for name, raw in native.items()}},
    }
    for name, raw in native.items():
        (directory / name).write_bytes(raw)
    manifest = b"exact approved candidate manifest"
    policy["candidate_manifest"] = release_trust.digest(manifest)
    (directory / "release-candidate.manifest.json").write_bytes(manifest)
    for name in ("release.json", "context.json", "release.sigstore.json", "context.sigstore.json"):
        (statements / name).write_bytes(b"mocked-contract-only-" + name.encode())
        (directory / name).write_bytes((statements / name).read_bytes())
    for name in (
        "knowledge-vault-1.2.3.tgz",
        "knowledge-vault-1.2.3.sbom.cdx.json",
        "knowledge-vault-backup-1.2.3.sbom.cdx.json",
        "knowledge-vault-dashboard-1.2.3.sbom.cdx.json",
        "knowledge-vault-dashboard-frontend-1.2.3.sbom.cdx.json",
    ):
        (directory / name).write_bytes(b"contract-only supplemental exact-source output")
    checksums = "".join(
        assets.inventory(directory)[name]["digest"] + "  " + name + "\n"
        for name in sorted(assets.inventory(directory))
    )
    (directory / "RELEASE.SHA256SUMS").write_text(checksums)
    (directory / "RELEASE.SHA256SUMS.sigstore.json").write_bytes(b"MOCKED CRYPTO CONTRACT ONLY")
    calls = []
    monkeypatch.setattr(
        release_trust.OfflineVerifier, "cosign", lambda *arguments: calls.append(arguments)
    )
    return SimpleNamespace(
        directory=directory,
        policy=policy,
        calls=calls,
        authority=SimpleNamespace(statements=statements, trusted_root=tmp_path / "root"),
    )


def test_final_actual_directory_preserves_authorized_native_assets_and_checks_outer_signature(
    final_assets,
):
    item = final_assets
    assets.verify_authorized_assets(item.directory, item.policy, item.authority)
    assert len(item.calls) == 1  # Contract only; real cryptography is independently rehearsed.


@pytest.mark.parametrize(
    "substitution", ["native-package", "candidate", "context", "foreign", "outer-inventory"]
)
def test_actual_final_directory_substitution_refuses_before_release_mutation(
    final_assets, substitution
):
    item = final_assets
    paths = {
        "native-package": "standalone.tar.gz",
        "candidate": "release-candidate.manifest.json",
        "context": "context.json",
        "foreign": "unapproved.txt",
        "outer-inventory": "RELEASE.SHA256SUMS",
    }
    (item.directory / paths[substitution]).write_bytes(b"unapproved replacement")
    with pytest.raises(ValueError):
        assets.verify_authorized_assets(item.directory, item.policy, item.authority)
    assert item.calls == []
