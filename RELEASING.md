# Releasing

> Native standalone release rehearsal now runs Docker and rootless Podman lifecycle, offline-model, upgrade and recovery tests on both native architectures against the exact exported OCI children. Publication requires authenticated runtime receipts matching each candidate child/config digest (both Docker architectures and both Podman scenario shards per architecture) and the successful exact-run runtime gate; historical source-built checks cannot substitute. See [CI policy](docs/runbooks/ci-policy.md).
>
> **Routine delivery:** main CI builds and publishes commit-addressed images and a signed Helm bundle after all normal gates pass. See [README](README.md#development-and-delivery). The following procedure applies only to optional formal tagged distribution, including native multi-platform standalone packages; it is not required for routine homelab delivery.

The standalone app/backup tag path now consumes an exact reviewed native multi-platform
candidate rather than rebuilding amd64 images. See the [native publisher procedure](docs/runbooks/native-release-publisher.md)
for the signed operator grant, individual residual decisions, authenticated exact-main context,
digest-only transport, immutable asset recovery and consumer verification prerequisites. Absent
authority fails closed. Preparing or testing this implementation does not authorize a release.

The [local standalone Docker workflow](docs/runbooks/docker-standalone.md) also accepts complete
local source-build image IDs. This permits offline functional verification without publishing a
release or changing registry tags. Such IDs are not signed releases or evidence of multi-platform
support. Registry-based installation continues to require the signature/digest checks below;
the historical multi-platform design remains separate until its publication gates are implemented.

Only the maintainer publishes releases. Releases use semantic version tags (`vMAJOR.MINOR.PATCH`)
and are produced by the tag-driven GitHub Actions workflow.

## Prepare

1. Move relevant entries from `Unreleased` in [CHANGELOG.md](CHANGELOG.md) into a dated release.
2. Set the same version, without the `v` prefix, in:
   - `pyproject.toml`;
   - `charts/knowledge-vault/Chart.yaml` (`version` and `appVersion`); and
   - `plugin/knowledge-vault/.codex-plugin/plugin.json`.
3. Update migrations, contracts, runbooks, threat model, and rollback notes for behavioral changes.
4. Run every gate documented in [CONTRIBUTING.md](CONTRIBUTING.md).
5. Restore the release-candidate backup into a disposable PostgreSQL instance. A successful backup
   alone is not a recovery test.

## Rehearse

Native amd64/arm64 app/backup preparation is in the
[unpublished candidate runbook](docs/runbooks/release-candidate.md). A separate read-only workflow
assembles OCI indexes and standalone packages without registry publication. Rehearsal candidates
remain unsigned. The tag publisher consumes the approved native bytes through the separately
authorized, fail-closed [native publisher](docs/runbooks/native-release-publisher.md).

Run the release workflow manually before the first tag and after changing it:

```bash
gh workflow run release.yml --ref main
gh run watch
```

A manual run executes the verification job and builds all three images. The tag-only publisher,
including registry credentials and release publication, is skipped. Chart packaging remains in
the read-only verification job. Use the separate native rehearsal
for OCI assembly and standalone packaging. Its existing signing test uses a loopback registry and throwaway
key; it never publishes a signature or attestation to GHCR or a transparency service.

The first rehearsal (2026-10-02) caught the secret scan running after the tests and flagging
their cached fixtures; the scan now runs on the fresh checkout.

## Tag and publish

Create an annotated, signed tag from the reviewed `main` commit—the one the rehearsal passed
on—and push only that tag:

```bash
git tag -s vX.Y.Z -m "Knowledge Vault vX.Y.Z"
git push origin vX.Y.Z
```

When signing from SSH, set GPG's terminal in the same interactive shell before creating the tag:

```bash
export GPG_TTY="$(tty)"
gpg-connect-agent updatestartuptty /bye
```

If `git tag -s` reports `gpg: signing failed: Inappropriate ioctl for device`, pinentry could not
use the terminal. Confirm that `tty` prints a terminal such as `/dev/pts/0` (not `not a tty`), run
the two commands above, and retry `git tag -s`. A failed signing attempt does not create the tag;
the draft message in `.git/TAG_EDITMSG` is not a tag. Verify the signature with
`git tag -v vX.Y.Z` before pushing. Run these commands in your interactive terminal, not through
a non-interactive agent command runner.

`git tag -s` signs with the key named by this repository's `user.signingkey`. Use a key made for
releases whose identity matches the commit identity, and register its public half with the
hosting account so the tag shows as verified. Release 0.1.0 was tagged without a signature,
before that key existed; later tags are signed.

The release workflow verifies the tag/version agreement, reruns quality and security gates, and
requires the signed operator grant and authenticated exact-main native rehearsal, then publishes:

- `ghcr.io/kimonus/knowledge-vault-mcp`;
- `ghcr.io/kimonus/knowledge-vault-mcp-backup`;
- `ghcr.io/kimonus/knowledge-vault-mcp-dashboard` (independent optional BFF/SPA image);
- OCI provenance and SBOM attestations for all three images;
- keyless Sigstore signatures for all three immutable image digests;
- Dashboard runtime and frontend CycloneDX SBOMs, each signed as an attestation against the
  Dashboard digest, alongside the existing core/backup SBOMs; and
- the packaged Helm chart attached to the GitHub release.

The workflow scans every original native child before copying and signs the verified remote
index digests. Native app/backup and dashboard transport use digest-only references; no mutable
image alias is created by this path. Older release workflows used version/minor conveniences.
Kubernetes deployments must pin the reported `sha256` image digest.

Release 0.1.0 is the exception: its workflow still let the metadata action add `latest`, so both
0.1.0 images also carry that tag. Later releases do not move it. Do not use it.

## Verify

The prepared [offline release trust policy](docs/reviews/task-0018-release-trust-policy.md)
defines exact publisher, signed-tag, image/asset subjects and authenticated main-rehearsal context
checks. The authenticated context producer, native publisher and consumer verification are now
implemented; actual production bundles still require authorized tag execution. Missing evidence
refuses. Real offline conformance cryptography verifies mechanics under a separate public test
identity; it does not establish production trust or release readiness.

Inspect the release and copy the digest from GHCR. Verify a signature with the expected workflow
identity:

```bash
cosign verify \
  --certificate-identity-regexp \
  '^https://github.com/kimonus/knowledge-vault-mcp/.github/workflows/release.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ghcr.io/kimonus/knowledge-vault-mcp@sha256:RELEASE_DIGEST
```

Without a local `cosign`, the pinned container image does the same; give it a writable home:

```bash
docker run --rm --read-only --tmpfs /tmp:mode=1777 -e HOME=/tmp -e TUF_ROOT=/tmp/tuf \
  ghcr.io/sigstore/cosign/cosign:v3.1.3 verify \
  --certificate-identity \
  'https://github.com/kimonus/knowledge-vault-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ghcr.io/kimonus/knowledge-vault-mcp@sha256:RELEASE_DIGEST
```

Provenance and SBOM are BuildKit attestations stored in the image index, not GitHub artifact
attestations, so `gh attestation verify` does not find them.

Confirm the SBOM/provenance attestations in GHCR, install the packaged chart into a disposable
namespace by digest, run an authenticated MCP tools/list and search/fetch smoke test, and repeat the
backup/restore exercise before promoting the release to the homelab.

For native releases, verify the expected-source Sigstore bundle for `RELEASE.SHA256SUMS`,
download its complete inventory and run `sha256sum -c RELEASE.SHA256SUMS`. The original candidate
`SHA256SUMS` is preserved separately inside that inventory. Historical releases used `SHA256SUMS`
for the chart and four SBOMs. Releases through v0.6.0 recorded CI runner paths in that file;
for those historical releases, compare each published hash with the downloaded file of the same
basename instead.

## Rollback

Before upgrading a production deployment, create and restore-test a
[pre-upgrade recovery point](docs/runbooks/backup-restore.md#pre-upgrade-recovery-point).

Roll back application and backup images to the previous verified digests. Database rollback is a
separate decision: never reverse a migration unless its downgrade path and data-loss implications
were tested. If compatibility is uncertain, stop writes, preserve the volume, restore the last
verified off-host backup into a disposable database, and follow
[the migration runbook](docs/runbooks/migrations.md).

Never delete a published tag or silently replace an image under an existing version. Publish a new
patch version for corrections.

## Optional dashboard package

The [Dashboard](docs/runbooks/dashboard.md) has independent Python/frontend locks, wheel tests,
browser tests and `dashboard/Dockerfile`. Its final image includes compiled assets and a frontend
SBOM, with no Node or core runtime. CI and release rehearsal build, scan and inventory it
separately; release verification retains the PR2/PR3 browser, package and image regression tests.
The tag workflow publishes it independently without enabling it in the chart. Core/API/worker
images do not contain it. Its package/frontend versions are independently maintained; the release
image metadata follows the repository release version; distribution uses the verified OCI digest.

The runtime SBOM inventories Python and OS packages. The frontend inventory is extracted from
the exact image being published; it inventories the full installed dependency graph restricted
to the closure of exact production package pins, including shared runtime peers and their
transitive dependencies. Development-only roots are excluded; ambiguous/missing pins and dangling
graph references fail the build. Both inventories must contain the expected packages or the release fails. A runtime image scan
does not replace `npm audit`, which also runs on the locked frontend before publication.

Before deploying the optional image, verify its digest signature using the command above with
`knowledge-vault-mcp-dashboard@sha256:DASHBOARD_DIGEST`. Then verify its signed SBOM attestations:

```bash
cosign verify-attestation --type cyclonedx \
  --certificate-identity \
  'https://github.com/kimonus/knowledge-vault-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ghcr.io/kimonus/knowledge-vault-mcp-dashboard@sha256:DASHBOARD_DIGEST \
  > dashboard-attestations.jsonl
jq -esr '[.[] | .payload | @base64d | fromjson] |
  any(.[]; any(.predicate.components[]; .name == "fastapi")) and
  any(.[]; any(.predicate.components[]; .name == "react"))' dashboard-attestations.jsonl
```

Use the exact reviewed tag in the certificate identity. Cosign validates signatures and digest
subjects; the second command checks that both runtime and frontend inventories were returned.
Compare the decoded CycloneDX predicates with the downloaded release inventories as well as
checking `SHA256SUMS`. BuildKit SBOM/provenance attestations remain separate from these explicitly
signed Dashboard CycloneDX attestations.

Signed publication uses GitHub OIDC on the maintainer-pushed release tag. A branch rehearsal
does not prove that provider identity or publish a signed release. A disposable local-registry
rehearsal can test the digest/signature/SBOM mechanics with a throwaway key; it cannot substitute
for verifying the eventual GHCR release under the expected workflow certificate identity.

With Docker, pinned `cosign`/`syft` from the CI installers and `jq` on `PATH`, run the same bounded
mechanical rehearsal locally against a review-built image:

```bash
timeout 300 sh scripts/ci/rehearse_dashboard_signing.sh knowledge-vault-dashboard:review
```

This pulls the digest-pinned registry test image, binds it only on loopback at a random port,
pushes a local copy of the image, signs it and both SBOMs, verifies their subjects, and rejects
the wrong key and a different unsigned manifest. Cleanup removes only the registry/container IDs,
temporary tags and key files it created. A successful result proves these mechanics, not GitHub
OIDC, GHCR availability, release identity or a live deployment.

Deploy, upgrade, roll back or remove only Dashboard resources through the
[Dashboard runbook](docs/runbooks/dashboard.md). Enabling it requires operator authorization,
private TLS and separately provisioned Secrets; publication itself does not authorize deployment.
