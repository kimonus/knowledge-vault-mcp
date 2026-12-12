"""Mocked verifier outputs only; no cryptographic positive, network, signing or Git mutation."""

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.ci import release_manifest
from scripts.ci import release_trust as trust

SOURCE = "a" * 40
TAG = "b" * 40
FINGERPRINT = "C" * 40
MOCK_COSIGN = b"MOCKED COSIGN BINARY; NOT A CRYPTOGRAPHIC VERIFIER"


def test_runner_network_namespace_drops_privileges_before_verifier(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_VAULT_RELEASE_RUNNER_NETNS", "1")
    monkeypatch.setattr(trust.os, "getuid", lambda: 1001)
    monkeypatch.setattr(trust.os, "getgid", lambda: 1001)
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        kwargs["stdout"].write(b"ok")
        return SimpleNamespace(returncode=0)

    assert trust.OfflineVerifier(_runner=runner).run(["/usr/bin/true"], tmp_path) == b"ok"
    argv = calls[0]
    assert argv[3:8] == ["/usr/bin/sudo", "-n", "/usr/bin/unshare", "--net", "--"]
    assert argv[8:13] == [
        "/usr/bin/setpriv",
        "--reuid=1001",
        "--regid=1001",
        "--clear-groups",
        "--no-new-privs",
    ]
    assert argv.index("/usr/bin/true") > argv.index("/usr/bin/env")


def test_runner_network_namespace_refuses_root_or_failed_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_VAULT_RELEASE_RUNNER_NETNS", "1")
    monkeypatch.setattr(trust.os, "getuid", lambda: 0)
    with pytest.raises(trust.TrustError, match="non-root"):
        trust.OfflineVerifier(_runner=lambda *a, **k: None).run(["/usr/bin/true"], tmp_path)
    monkeypatch.setattr(trust.os, "getuid", lambda: 1001)
    monkeypatch.setattr(trust.os, "getgid", lambda: 1001)
    with pytest.raises(trust.TrustError, match="refused"):
        trust.OfflineVerifier(_runner=lambda *a, **k: SimpleNamespace(returncode=1)).run(
            ["/usr/bin/true"], tmp_path
        )


class FakeProcesses:
    def __init__(self):
        self.calls = []
        self.tag_failure = None
        self.namespace_failure = False

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        assert argv[:11] == [
            "/usr/bin/timeout",
            "--signal=KILL",
            "25s",
            "/usr/bin/unshare",
            "--user",
            "--map-root-user",
            "--net",
            "--",
            "/usr/bin/prlimit",
            "--fsize=1048576:1048576",
            "--",
        ]
        assert kwargs["env"]["GIT_CONFIG_GLOBAL"] == "/dev/null"
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        command = argv[11:]
        output = kwargs["stdout"]
        if self.namespace_failure:
            output.write(b"UNTRUSTED VERIFIER DETAIL MUST NOT ESCAPE")
            return SimpleNamespace(returncode=1)
        if command == [trust.COSIGN, "version", "--json"]:
            output.write(b'{"gitVersion":"v3.1.3"}')
            return SimpleNamespace(returncode=0)
        if command[:2] == [trust.COSIGN, "verify-blob"]:

            def value(flag):
                return command[command.index(flag) + 1]

            # Synthetic records stand in for the pinned verifier enforcing these flags.
            # They are not valid Sigstore bundles and can never be production evidence.
            bundle = json.loads(Path(value("--bundle")).read_bytes())
            for flag in (
                "--certificate-identity",
                "--certificate-oidc-issuer",
                "--certificate-github-workflow-repository",
                "--certificate-github-workflow-ref",
                "--certificate-github-workflow-sha",
                "--certificate-github-workflow-trigger",
            ):
                if bundle[flag] != value(flag):
                    return SimpleNamespace(returncode=1)
            assert "--insecure-ignore-tlog" not in command
            assert "--insecure-ignore-sct" not in command
            assert Path(value("--trusted-root")).is_file()
            if bundle["mock_signature"] != "MOCKED_VALID" or bundle["mock_blob_digest"] != (
                trust.digest(Path(command[-1]).read_bytes())
            ):
                return SimpleNamespace(returncode=1)
            return SimpleNamespace(returncode=0)
        assert command[:7] == [
            "/usr/bin/git",
            "-c",
            "gpg.format=openpgp",
            "-c",
            "gpg.program=/usr/bin/gpg",
            "-c",
            "gpg.openpgp.program=/usr/bin/gpg",
        ]
        operation = command[7:]
        code = 0
        if operation[:2] == ["rev-parse", "--verify"]:
            if operation[-1].startswith("refs/tags/"):
                code = 1 if self.tag_failure == "unsigned" else 0
                output.write((TAG + "\n").encode())
            else:
                output.write((("d" * 40 if self.tag_failure == "main" else SOURCE) + "\n").encode())
        elif operation[:2] == ["cat-file", "tag"]:
            source = "e" * 40 if self.tag_failure == "source" else SOURCE
            output.write(
                f"object {source}\ntype commit\ntag v0.8.1\ntagger Fixture\n\nMock\n".encode()
            )
        elif operation[:2] == ["verify-tag", "--raw"]:
            fingerprint = "D" * 40 if self.tag_failure == "signer" else FINGERPRINT
            output.write(
                (
                    "[GNUPG:] GOODSIG fixture Fixture\n"
                    f"[GNUPG:] VALIDSIG {fingerprint} 2026-01-01 1 0 4 0 1 10 00 {fingerprint}\n"
                ).encode()
            )
            if self.tag_failure == "expired":
                output.write(b"[GNUPG:] EXPKEYSIG fixture Fixture\n")
            if self.tag_failure == "signature":
                code = 1
        elif operation[:2] == ["merge-base", "--is-ancestor"]:
            code = 1 if self.tag_failure == "ancestry" else 0
        else:
            pytest.fail(f"Unexpected mocked Git operation: {operation}")
        return SimpleNamespace(returncode=code)


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    paths = {
        name: tmp_path / name
        for name in (
            "policy",
            "candidate",
            "release_statement",
            "release_bundle",
            "context_statement",
            "context_bundle",
            "trusted_root",
            "public_keyring",
        )
    }
    paths["repository"] = tmp_path
    manifest = {
        "declared_source": SOURCE,
        "images": {
            "app": {"index": {"digest": "sha256:" + "1" * 64}},
            "backup": {"index": {"digest": "sha256:" + "2" * 64}},
        },
        "artifacts": {"SHA256SUMS": {"digest": "sha256:" + "3" * 64}},
    }
    paths["candidate"].write_bytes(release_manifest.canonical(manifest))
    paths["trusted_root"].write_bytes(b"MOCKED PUBLIC SIGSTORE ROOT")
    paths["public_keyring"].write_bytes(b"MOCKED PUBLIC OPENPGP KEYRING")
    policy = {
        "schema_version": 1,
        "repository": trust.REPOSITORY,
        "workflow": trust.WORKFLOW,
        "issuer": trust.ISSUER,
        "tag": "v0.8.1",
        "source": SOURCE,
        "tag_object": TAG,
        "tag_primary_fingerprint": FINGERPRINT,
        "cosign_digest": trust.digest(MOCK_COSIGN),
        "trusted_root_digest": trust.digest(paths["trusted_root"].read_bytes()),
        "public_keyring_digest": trust.digest(paths["public_keyring"].read_bytes()),
        "candidate_manifest": trust.digest(paths["candidate"].read_bytes()),
        "subjects": {
            "app_index": "sha256:" + "1" * 64,
            "backup_index": "sha256:" + "2" * 64,
            "assets": {"SHA256SUMS": "sha256:" + "3" * 64},
        },
        "rehearsal": {"run_id": "123456", "attempt": 1, "event": "workflow_dispatch"},
    }
    paths["policy"].write_bytes(release_manifest.canonical(policy))
    release, context = trust.statements(policy, trust.digest(paths["policy"].read_bytes()))
    for role, statement in (("release", release), ("context", context)):
        raw = release_manifest.canonical(statement)
        paths[role + "_statement"].write_bytes(raw)
        paths[role + "_bundle"].write_text(
            json.dumps(
                {
                    "--certificate-identity": f"https://github.com/{trust.REPOSITORY}/{trust.WORKFLOW}"
                    "@refs/tags/v0.8.1",
                    "--certificate-oidc-issuer": trust.ISSUER,
                    "--certificate-github-workflow-repository": trust.REPOSITORY,
                    "--certificate-github-workflow-ref": "refs/tags/v0.8.1",
                    "--certificate-github-workflow-sha": SOURCE,
                    "--certificate-github-workflow-trigger": "push",
                    "mock_signature": "MOCKED_VALID",
                    "mock_blob_digest": trust.digest(raw),
                }
            )
        )
    monkeypatch.setattr(
        trust,
        "binary_digest",
        lambda path: trust.digest(MOCK_COSIGN),
    )
    return paths


def test_mocked_acceptance_never_claims_actual_crypto_or_release_readiness(evidence):
    process = FakeProcesses()
    result = trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert result["trust_contract"] == "MOCKED_ONLY"
    assert result["cryptographic_execution_proven"] is False
    assert result["release_ready"] is False and result["publication_authorized"] is False
    assert sum("verify-blob" in command for command in process.calls) == 2
    assert sum("verify-tag" in command for command in process.calls) == 1


@pytest.mark.parametrize(
    "field",
    [
        "mock_signature",
        "--certificate-identity",
        "--certificate-oidc-issuer",
        "--certificate-github-workflow-repository",
        "--certificate-github-workflow-ref",
        "--certificate-github-workflow-sha",
        "--certificate-github-workflow-trigger",
    ],
)
def test_untrusted_signature_or_certificate_claim_refused(evidence, field):
    bundle = json.loads(evidence["release_bundle"].read_bytes())
    bundle[field] = "WRONG_MOCK_VALUE"
    evidence["release_bundle"].write_text(json.dumps(bundle))
    with pytest.raises(trust.TrustError):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=FakeProcesses()))


@pytest.mark.parametrize(
    "mutation",
    [
        "source",
        "index",
        "asset",
        "run",
        "attempt",
        "checks",
        "protection",
        "role",
        "boolean",
    ],
)
def test_context_subject_run_policy_and_role_replay_refused_before_verifier(evidence, mutation):
    context = json.loads(evidence["context_statement"].read_bytes())
    if mutation == "source":
        context["source"] = "d" * 40
    elif mutation == "index":
        context["subjects"]["app_index"] = "sha256:" + "d" * 64
    elif mutation == "asset":
        context["subjects"]["assets"]["SHA256SUMS"] = "sha256:" + "d" * 64
    elif mutation in {"run", "attempt"}:
        context["rehearsal"]["run_id" if mutation == "run" else "attempt"] = (
            "999999" if mutation == "run" else 2
        )
    elif mutation == "checks":
        context["protected_main"]["required_checks"]["quality"] = "skipped"
    elif mutation == "protection":
        context["protected_main"]["protection"] = "unprotected"
    elif mutation == "role":
        context["role"] = "knowledge-vault-release-subjects-v1"
    else:
        context["schema_version"] = True
    evidence["context_statement"].write_bytes(release_manifest.canonical(context))
    process = FakeProcesses()
    with pytest.raises(trust.TrustError):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert process.calls == []


@pytest.mark.parametrize(
    "failure", ["unsigned", "source", "signer", "expired", "signature", "main", "ancestry"]
)
def test_tag_and_local_main_contracts_refuse(evidence, failure):
    process = FakeProcesses()
    process.tag_failure = failure
    with pytest.raises(trust.TrustError):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))


@pytest.mark.parametrize("name", ["release_bundle", "context_bundle", "context_statement"])
def test_missing_production_evidence_refuses_without_crypto_execution(evidence, name):
    evidence[name].unlink()
    process = FakeProcesses()
    with pytest.raises(trust.TrustError):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert process.calls == []


def test_unsupported_network_namespace_cannot_fallback_or_echo_details(evidence):
    process = FakeProcesses()
    process.namespace_failure = True
    with pytest.raises(trust.TrustError, match="verification refused") as refused:
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert "UNTRUSTED" not in str(refused.value)
    assert len(process.calls) == 1


def test_untrusted_policy_or_trust_root_replacement_refuses(evidence):
    evidence["trusted_root"].write_bytes(b"REPLACED PUBLIC ROOT")
    process = FakeProcesses()
    with pytest.raises(trust.TrustError, match="digest differs"):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert process.calls == []


def test_context_bundle_signature_is_independently_required(evidence):
    bundle = json.loads(evidence["context_bundle"].read_bytes())
    bundle["mock_signature"] = "MOCKED_INVALID"
    evidence["context_bundle"].write_text(json.dumps(bundle))
    process = FakeProcesses()
    with pytest.raises(trust.TrustError):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert sum("verify-blob" in command for command in process.calls) == 2
    assert not any("verify-tag" in command for command in process.calls)


def test_modified_candidate_manifest_refuses_before_verification(evidence):
    candidate = json.loads(evidence["candidate"].read_bytes())
    candidate["artifacts"]["SHA256SUMS"]["digest"] = "sha256:" + "f" * 64
    evidence["candidate"].write_bytes(release_manifest.canonical(candidate))
    process = FakeProcesses()
    with pytest.raises(trust.TrustError, match="digest differs"):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert process.calls == []


def test_cli_sanitizes_refusal(monkeypatch, capsys, evidence):
    import sys

    argv = ["release_trust.py"]
    for key, path in evidence.items():
        argv.extend(["--" + key.replace("_", "-"), str(path)])
    monkeypatch.setattr(sys, "argv", argv)

    def refused(**kwargs):
        raise trust.TrustError("UNTRUSTED VERIFIER DETAIL")

    monkeypatch.setattr(trust, "verify", refused)
    with pytest.raises(SystemExit) as stopped:
        trust.main()
    assert stopped.value.code == 1
    result = capsys.readouterr()
    assert "UNTRUSTED" not in result.out + result.err
    assert json.loads(result.out)["trust_contract"] == "REFUSED"


def test_missing_real_context_cli_refuses_before_any_verifier(evidence, monkeypatch, capsys):
    import sys

    evidence["context_bundle"].unlink()
    argv = ["release_trust.py"]
    for key, path in evidence.items():
        argv.extend(["--" + key.replace("_", "-"), str(path)])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(trust.subprocess, "run", lambda *a, **k: pytest.fail("Verifier invoked"))
    with pytest.raises(SystemExit) as stopped:
        trust.main()
    assert stopped.value.code == 1
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "trust_contract": "REFUSED",
        "cryptographic_execution_proven": False,
        "release_ready": False,
        "publication_authorized": False,
    }


def test_unbounded_verifier_output_refused(tmp_path):
    def oversized(argv, **kwargs):
        kwargs["stdout"].write(b"x" * (trust.MAX_BYTES + 1))
        return SimpleNamespace(returncode=0)

    verifier = trust.OfflineVerifier(_runner=oversized)
    with pytest.raises(trust.TrustError, match="output exceeds bound"):
        verifier.run([trust.COSIGN, "version", "--json"], tmp_path)


def test_unsigned_policy_cannot_add_a_verification_waiver(evidence):
    policy = json.loads(evidence["policy"].read_bytes())
    policy["insecure_ignore_tlog"] = True
    evidence["policy"].write_bytes(release_manifest.canonical(policy))
    process = FakeProcesses()
    with pytest.raises(trust.TrustError, match="policy fields"):
        trust.verify(**evidence, _verifier=trust.OfflineVerifier(_runner=process))
    assert process.calls == []


def test_approved_verifier_larger_than_128_mib_is_streamed_not_executed(tmp_path, monkeypatch):
    binary = tmp_path / "sparse-cosign"
    with binary.open("wb") as target:
        target.truncate(129 * trust.MAX_BYTES + 17)
        target.seek(129 * trust.MAX_BYTES)
        target.write(b"MOCKED-NOT-AN-ELF!")
    with binary.open("rb") as source:
        expected = "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()
    calls = []

    def mocked_verifier(argv, **kwargs):
        calls.append(argv)
        assert str(binary) in argv
        if "version" in argv:
            kwargs["stdout"].write(b'{"gitVersion":"v3.1.3"}')
        else:
            assert "verify-blob" in argv
        return SimpleNamespace(returncode=0)

    # Only the test substitutes the fixed executable path. The sparse file is never executed.
    monkeypatch.setattr(trust, "COSIGN", str(binary))
    verifier = trust.OfflineVerifier(_runner=mocked_verifier)
    verifier.cosign(
        {"cosign_digest": expected, "tag": "v0.8.1", "source": SOURCE},
        tmp_path / "blob",
        tmp_path / "bundle",
        tmp_path / "root",
        tmp_path,
    )
    assert verifier.mocked and len(calls) == 2


@pytest.mark.parametrize("kind", ["oversized", "symlink", "fifo"])
def test_unsafe_verifier_binary_refused_without_execution(tmp_path, kind):
    path = tmp_path / "binary"
    if kind == "oversized":
        with path.open("wb") as target:
            target.truncate(trust.MAX_VERIFIER_BYTES + 1)
    elif kind == "symlink":
        target = tmp_path / "regular"
        target.write_bytes(b"mock executable")
        path.symlink_to(target)
    else:
        os.mkfifo(path)
    with pytest.raises(trust.TrustError):
        trust.binary_digest(path)


def test_verifier_binary_mutation_during_stream_refused(tmp_path, monkeypatch):
    path = tmp_path / "binary"
    path.write_bytes(b"mock executable")
    original_read = trust.os.read
    changed = False

    def mutate(fd, limit):
        nonlocal changed
        chunk = original_read(fd, limit)
        if chunk and not changed:
            changed = True
            path.write_bytes(b"replacement of another size")
        return chunk

    monkeypatch.setattr(trust.os, "read", mutate)
    with pytest.raises(trust.TrustError, match="changed during read"):
        trust.binary_digest(path)
