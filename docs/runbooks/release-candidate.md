# Unpublished native release candidates

This procedure prepares infrastructure and evidence; it does not authorize publication.
The operator reported independent acceptance, including real-model verification, for Linux
Docker amd64/arm64 and rootless Podman amd64/arm64, with zero new blocking findings.
Actual PR141/PR57 merges and evidence integrity are separately audited in coordination.

| Runtime | Native amd64 | Native arm64 |
| --- | --- | --- |
| Linux Docker | Independently accepted, real model included | Independently accepted, real model included |
| Linux rootless Podman | Independently accepted, real model included | Independently accepted, real model included |
| macOS Docker Desktop | Not applicable | Not accepted; physical integration pending |
| macOS Podman Machine | Not applicable | Not accepted; physical integration pending |

Kubernetes remains the maintained homelab path; this matrix makes no new independent Kubernetes
hardware/platform acceptance claim. Accepted runtime behavior is preserved.

## Audit and preparation

The existing release implementation already provides tag-driven quality/security verification,
pinned tools/actions, app/backup/dashboard builds, scans, BuildKit SBOM/provenance, digest-bound
keyless signing, dashboard runtime/frontend attestations, chart packaging, checksums and operator
runbooks. Existing OCI graph validators check descriptor structure, SHA-256 integrity and
SBOM/provenance subject binding; they do not authenticate a builder or source identity.
This preparation reuses those implementations.

`release-rehearsal.yml` builds app and backup OCI exports on four native standard free Linux jobs
(two architectures, two image kinds). It has only `contents: read`, no registry login, release
command, package write token or OIDC permission. Each build explicitly uses the local OCI exporter.
It checks native architecture and free disk, saves full advisory reports including unfixed findings,
enforces zero fixable HIGH/CRITICAL, and generates independent CycloneDX inventories. Artifacts expire
after one day: seal durable sanitized evidence in coordination before expiry.

The offline assembler streams and hashes every blob, refuses unsupported archive paths/links,
combines exactly one native image of each architecture, verifies referenced blob sizes/config
architecture and requires both BuildKit predicates for both children. It preserves attachments and
reports the immutable index digest. Output directories must be new; failed output is never resumed.
Limits include 32 GiB per export and the existing member/metadata bounds.

The credentialed publisher now runs **only on tag pushes**. Manual dispatch, even on a tag ref,
cannot enter that job. The existing publisher is still amd64; promotion of assembled multi-platform
OCI bytes is not wired into publication before its trust and scan/signing gates are independently
reviewed. This is a reviewable preparation candidate, not a signed multi-platform release.

## Reproduce offline

With already built native exports and an exact source commit:

```sh
python3 -m scripts.ci.release_candidate app-amd64.tar app-arm64.tar app-layout
python3 -m scripts.ci.release_candidate backup-amd64.tar backup-arm64.tar backup-layout
python3 -m scripts.ci.release_package build . FULL_SOURCE_SHA standalone-package
python3 -m scripts.ci.release_package verify standalone-package
```

The standalone tarball uses an immutable Git commit and fixed source allowlist, including the
controller, Compose templates, model verifier and installation/recovery docs. It excludes operator
working files, credentials and model weights. Normalized ownership/timestamps make it reproducible.
`SOURCE.json` inventories file hashes; `SHA256SUMS` uses basenames and exact inventory verification
rejects changed bytes, links, duplicate/unsafe names and extra/missing assets. Checksums prove byte
integrity, not publisher identity. The package is explicitly unsigned.

After assembly, CI rehearses index and checksum-manifest signatures with the existing pinned
Cosign 3.1.3 tool, disposable local keys and wrong-key/modified-byte negatives. The helper
`scripts/ci/rehearse_asset_signing.sh` can also run locally against existing files. It explicitly
disables ambient OIDC, signing-service configuration and transparency upload, and removes its
temporary keys. This uses pinned legacy blob-signature flags supported by that version; no
registry, timestamp or transparency publication occurs. These throwaway signatures establish
cryptographic behavior only, never trusted release identity or a persistent release signature.

For a separate canonical inventory binding the declared source, both OCI graphs, individual
SBOM/provenance statements and release assets, see [offline candidate statements](offline-release-manifest.md).
Its optional local operator signature verification does not replace production workflow trust.

## Installation, upgrade, rollback and recovery

For a future independently reviewed release, verify trusted workflow identity/signatures as in
[RELEASING.md](../../RELEASING.md) before extraction. Verify a signed release manifest binding the
source/asset digests, then every checksum. Pin app/backup/database/gateway OCI references by digest.
Verify authenticated provenance and SBOM subjects for each architecture actually installed.

Extract only the verified regular-file package into a new private operator-owned directory. Follow
[Docker](docker-standalone.md) or [native rootless Podman](podman-linux-standalone.md) installation,
including exact engine/store identity, [private credential mappings](standalone-secret-files.md),
authenticated loopback TLS and exposure checks. This procedure does not support macOS.

Before upgrade, preserve the current verified source/package/image digests and make an encrypted
backup. Restore it to a fresh disposable target and verify acknowledged assertions before touching
the installed instance. Use the existing controller upgrade/migration lock and interruption journal.
Do not delete locks, re-enroll engines or initialize replacement databases as an improvised repair.

Rollback uses previous verified packages and image digests. Database downgrade is a separate tested
compatibility decision. If uncertain, stop writes, preserve volumes and restore into a fresh target
using [backup/restore](backup-restore.md) and [migration recovery](migrations.md). Re-run authenticated
TLS/MCP, concurrent model/search and exposure checks through the actual installed path.

## Residual Critical advisories and promotion blockers

Historical accepted r3 scans are not fresh release scans. Their three residual advisory records
were rechecked against vendor sources on 2026-12-01:

- [Debian CVE-2025-7458](https://security-tracker.debian.org/tracker/CVE-2025-7458) still marks
  historical Bookworm SQLite vulnerable. The trigger requires crafted SQL. The service uses
  PostgreSQL, limiting identified exposure without proving every packaged path unreachable.
- [Debian CVE-2023-45853](https://security-tracker.debian.org/tracker/CVE-2023-45853) says the
  historical Bookworm zlib source does not supply the affected MiniZip binary. Confirm package
  provenance and separately bundled MiniZip in each final child before disposition.
- [Debian CVE-2026-6653](https://security-tracker.debian.org/tracker/CVE-2026-6653) still lists
  affected Bookworm/Trixie libxml2 versions. Malformed XML is the trigger; storing XML text is not
  parsing. The complete native dependency call graph is not established by this source audit.

No suppression, VEX clearance or scanner policy change is introduced. Refresh vulnerability data,
assess every residual Critical against each exact final image child, and record package/trigger,
reachability evidence, vendor status, owner decision and recheck condition. Newly fixable findings
must pass the existing gate. These historical IDs are not an exhaustive future release assessment.

Before release readiness: independently review native builds and all child scans/residual decisions;
implement and review promotion preserving these exact OCI bytes; sign the final index and asset
manifest under the expected workflow identity; authenticate source/provenance/subjects; verify both
inventories; reject wrong-key, unsigned, mismatched-subject and modified-asset negatives; rehearse
recovery with both native backup images; and pass existing broad release/dashboard/chart gates.
A consistent unsigned BuildKit statement is not authenticated source evidence. No tag, release,
registry publication or deployment is authorized by rehearsal success.
