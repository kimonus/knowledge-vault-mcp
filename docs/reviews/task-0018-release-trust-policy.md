# TASK-0018 offline release trust policy

This candidate adds a consumer-side verification contract. It does not change the
tag publisher, rehearsal permissions, signing identity, repository protection or
release authorization. It creates no key, signature, tag, release or registry data.
No real cryptographic positive has been executed. Production bundles and an
authenticated context producer are absent, so the current production trust gate
refuses. Mocked tests establish contract behavior only.

## Trust boundary

`scripts/ci/release_trust.py` accepts a separately approved canonical policy and
local evidence. The policy must come from the operator's reviewed trust channel;
a policy supplied by the release candidate is not a trust anchor. It fixes the
repository `kimonus/knowledge-vault-mcp`, existing `release.yml` publisher, GitHub
OIDC issuer, exact semantic tag, source commit, annotated tag object, full OpenPGP
primary fingerprint, installed Cosign binary digest, public keyring and Sigstore
trusted-root digests, candidate-manifest digest, app/backup OCI index subjects,
every asset digest, and the expected main rehearsal run/attempt/event.

The current policy supports the existing OpenPGP signed-tag procedure in
`RELEASING.md`. Supply an already trusted **public** OpenPGP keyring; never supply a
private keyring or a signing credential. The verifier neither reads the repository
`user.signingkey` nor accesses the operator's GPG home. OpenPGP signing subkeys are
accepted only under the exact approved primary fingerprint; expired/revoked/bad
signature status is refused. No SSH-tag fallback or key discovery is provided.

Two different canonical statements are required, with separate Sigstore bundles:

- `knowledge-vault-release-subjects-v1` binds the policy digest, source, tag,
  candidate manifest, both immutable image indexes, and all immutable assets.
- `knowledge-vault-release-context-v1` binds those same subjects and policy to a
  protected-main head, the required `quality`, `supply-chain`, `kubernetes` and
  `inspector` successes, and an exact successful `release-rehearsal.yml` main run,
  attempt and trigger. Its origin is the future tag publisher's GitHub API
  validation of that context.

Both statements must authenticate under the **existing tag publisher** certificate
identity `https://github.com/kimonus/knowledge-vault-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z`.
Cosign also enforces exact issuer, repository, source SHA, tag ref and push trigger.
The read-only rehearsal does not acquire OIDC permission or a signing identity.
Role, policy, source, tag, subjects, run or attempt substitutions are refused;
reverifying identical evidence is intentionally deterministic. An old context for
a different run/attempt/policy cannot be replayed as the approved context.

Local JSON fields such as protection or success are assertions until their exact
bytes have passed the signature checks. Even signed assertions require independent
review of the exact publisher/context-producing source. Local Git ancestry does
not authenticate GitHub branch protection or CI conclusions. The producer that
queries and validates GitHub API context, binds check-run results to exact source,
enforces accepted workflow/run provenance, and emits these two bundles remains
unimplemented. This contract does not silently replace it with unsigned metadata.

## Verification mechanics and limits

Input files are bounded regular files with final symlinks refused, canonical JSON
and duplicate-key rejection. Local trust material is digest-pinned and all evidence
is snapshotted privately before verification. The adapter uses fixed executables:
`/usr/local/bin/cosign` (approved SHA-256 and exact v3.1.3), `/usr/bin/git`,
`/usr/bin/gpg`, `/usr/bin/unshare`, `/usr/bin/prlimit` and `/usr/bin/timeout`. It accepts no executable,
key service, registry, issuer URL, arbitrary Git ref or verification bypass option
from an evidence document.

The fixed Cosign binary is SHA-256 hashed in one-MiB chunks with a 256-MiB size
limit, regular-file and final-symlink guards, and size/metadata consistency checks.
A sparse-file regression larger than 128 MiB exercises the approved digest path
without executing that file or performing real cryptographic verification.

Every verifier runs in a new unprivileged user/network namespace with a private
home, no ambient credentials or Git/GPG configuration, and a 25-second process-group
deadline with a 30-second parent timeout. Git replacement objects and lazy object
fetching are disabled.
Verifier output has a one-MiB file limit and is never echoed on refusal. Git/GPG
checks the exact existing annotated tag object, commit target and trusted primary
signature fingerprint. It also checks the local `origin/main` snapshot and source
ancestry; the authenticated publisher context must independently attest the
corresponding GitHub state. No Git fetch or repository modification occurs.

`cosign verify-blob` uses only the supplied bundle and local trusted root. Its
v3.1.3 command has no `--offline` flag; the network namespace prevents network or
TUF fallback. Transparency and SCT checks are never disabled. A host without
working unprivileged user/network namespaces, the fixed tools, an approved public
keyring/root or actual bundles refuses. No real adapter positive or namespace
preflight has been run here, so executable compatibility remains a real-evidence
gate.

The canonical candidate manifest supplies image/asset digest subjects; existing
`release_manifest.verify` must separately verify referenced OCI and asset bytes.
This trust verifier does not read every referenced image layer or asset. Its result
therefore keeps candidate-byte verification, builder authentication and independent context review false,
and always keeps release readiness and publication authorization false. Security,
residual-advisory, recovery, promotion and authorization gates remain independent.

## Reproducible consumer command

After the operator independently supplies and reviews every required input:

```bash
python3 -m scripts.ci.release_trust \
  --policy /private/reviewed-policy.json \
  --candidate /private/candidate-manifest.json \
  --release-statement /private/release-subjects.json \
  --release-bundle /private/release-subjects.sigstore.json \
  --context-statement /private/release-context.json \
  --context-bundle /private/release-context.sigstore.json \
  --trusted-root /private/trusted-root.json \
  --public-keyring /private/public-release-keyring.gpg \
  --repository /private/reviewed-checkout
```

This command verifies existing local assets only; it cannot produce missing
statements or evidence. `statements(policy, digest(policy_bytes))` defines the
required canonical signed payloads but is not a producer or authentication step.
No example containing a production trust root or invented signer is shipped.

## Source verification

`tests/unit/test_release_trust.py` uses fake subprocess outputs and explicitly marks
its successful contract `MOCKED_ONLY`, with cryptographic proof false. Negatives
cover signatures, issuer/identity/repository/ref/source, exact subject and role
binding, prior run/attempt replay, unsigned/untrusted/expired tags, wrong source,
main snapshot and ancestry, absent evidence, changed trust material and unsupported
network isolation. These outcomes are not production publisher acceptance.
