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

Native scanners consume a complete verified OCI **directory**, not the exported tar directly.
The pinned Trivy 0.74 CLI rejects an OCI tar lacking Docker's `manifest.json`; its OCI fallback
expects `index.json` under a directory. `native_oci_layout` streams and hashes all allowlisted
archive members, checks the exact single native platform plus SBOM/provenance subjects and all
referenced config/layer sizes, and publishes the original OCI entrypoint bytes only after success.
Trivy uses that directory and Syft uses `oci-dir:` explicitly. The existing final release index
validator still requires both architectures unless this native-only mode is explicitly selected.

After a successful export, artifact upload runs even if layout, backup recovery or scanning fails.
It retains the original export and whichever bounded reports/receipts exist, plus explicit native
step outcomes. A failed gate stays failed; retained evidence is not a successful release candidate.
Assembly still requires all native jobs to pass. No source/producer authenticity is inferred.

The follow-up integration runs backup recovery on each exact exported native backup child.
`scripts/ci/native_backup_archive.py` reuses the bounded OCI stager, preserves original config bytes,
and decompresses only supported gzip/uncompressed layers while checking every config `rootfs.diff_id`.
It emits a Docker load archive without tags and reports the separate OCI manifest/config identities.
The job verifies the loaded Docker image ID equals the original config digest and runs the existing
read-only-root backup/restore/retention smoke test by that ID. It does not rebuild a convenient tag.
Expanded layer/disk bounds are explicit, incomplete output is never resumed, and cleanup retains
preexisting images and removes only the newly introduced exact image ID.

Assembly binds every native Trivy image-config identity/architecture and both backup recovery
receipts to the inspected OCI graph, preserves all four independent CycloneDX reports, and collects
every residual Critical finding with owner disposition **PENDING**. Fixable HIGH/CRITICAL findings,
missing inventories, mismatched children or incomplete recovery receipts fail closed. Scanner and
SBOM report hashes establish byte identity, not semantic completeness or producer authenticity.
Independent SBOM-to-image binding remains explicitly unverified until actual producer metadata
can be assessed; an architecture-named file is not that proof.
A fresh complete `release-assets` directory gets `SHA256SUMS`, exact-inventory verification, and the
canonical candidate manifest outside that directory. Signing rehearsal includes that manifest.
The original standalone package's checksum inventory remains unchanged; no evidence is appended
after the complete asset set is checksummed.

The offline assembler streams and hashes every blob, refuses unsupported archive paths/links,
combines exactly one native image of each architecture, verifies referenced blob sizes/config
architecture and requires both BuildKit predicates for both children. It preserves attachments and
reports the immutable index digest. Output directories must be new; failed output is never resumed.
Limits include 32 GiB per export and the existing member/metadata bounds.

The credentialed publisher runs **only on tag pushes**. Manual dispatch, even on a tag ref,
cannot enter that job. The [native publication integration](native-release-publisher.md) consumes
the original reviewed multi-platform OCI bytes, explicit signed operator authority, exact-source
context and fail-closed trust/security gates. The implementation is executable; a signed release
still requires the maintainer's tag, actual production execution and independent acceptance.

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
For exact-byte copying, immutable local version conflicts and interrupted-copy recovery without
publication, see [offline promotion rehearsal](offline-release-promotion.md).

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
For reproducible pinned Syft declared-child checks and a consumable, initially PENDING per-finding
assessment structure, see [offline release assessments](release-assessments.md). Structural review
success does not authenticate the owner or clear a production gate.

Before release readiness: independently review native builds and all child scans/residual decisions;
implement and review promotion preserving these exact OCI bytes; sign the final index and asset
manifest under the expected workflow identity; authenticate source/provenance/subjects; verify both
inventories; reject wrong-key, unsigned, mismatched-subject and modified-asset negatives; rehearse
recovery with both native backup images; and pass existing broad release/dashboard/chart gates.
A consistent unsigned BuildKit statement is not authenticated source evidence. No tag, release,
registry publication or deployment is authorized by rehearsal success.
