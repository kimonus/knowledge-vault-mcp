# TASK-0018 native release evidence integration candidate

Base: independently reviewed preparation 3a353079706582a304c474da48155a7125412922.
Candidate branch: feat/task0018-release-integration. This is source preparation and local
verification, not release readiness, native execution acceptance or publication authority.

## Working integration

The native backup jobs import the exact exported child through a bounded OCI-to-Docker archive
bridge. Incoming OCI paths/blob hashes, the native backup config/entrypoint/user, every compressed
layer size, expanded bounds and ordered uncompressed `rootfs.diff_ids` are verified before output.
The original config bytes are copied, not rebuilt. The Docker job checks the loaded image ID equals
that exact OCI config digest, then invokes the existing backup/restore/heartbeat/retention smoke
script by the verified image ID. It records OCI child/config identity in the recovery receipt.
Cleanup retains preexisting images, removes only the newly introduced image ID, and the existing
recovery script retains its ownership-by-container-ID guard.

Assembly verifies all four Trivy scan identities/architectures against the inspected child config,
keeps the existing zero-fixable-HIGH/CRITICAL gate, requires nonempty independent CycloneDX reports,
and checks both backup recovery receipts against exact child/config identity. All residual Critical
findings remain visible with owner disposition PENDING. No VEX, suppression or blanket advisory
clearance is created. Independent SBOM-to-image binding and semantic completeness remain unverified
and explicitly false in evidence; filename pairing or a nonempty component list is not proof.

The original standalone package stays unchanged. A new complete release-assets directory contains
its source package/metadata, all native reports, recovery receipts and normalized evidence. Exact
checksums are generated only after the final inventory, then checked by the existing verifier.
The existing canonical release manifest is generated/verified outside that asset directory and
included in the existing offline throwaway-key signing rehearsal. Producer/source/native trust
flags remain false; report consistency is not authenticated source provenance.

## Verification

Local focused release/OCI/multiarch/installer/integration suite: 130 passed in 3.11 seconds.
Whole-tree Ruff lint and format passed (370 Python files). Actionlint and source diff whitespace
checks passed. Tests include both architectures, exact config/layer bytes, multilayer ordering,
per-layer and aggregate decompression limits, unsupported/corrupt/incorrect image refusal, scanner
image/architecture mismatch, fixable severity rejection, empty SBOM refusal, bad recovery receipts,
complete final checksums and workflow exact-child/policy ordering.

No native Docker import, backup runtime, artifact producer or scanner execution has been performed
for this candidate locally. Those gates must run in standard free native CI; the host shares its
Docker daemon with the live cluster, so this source/unit phase created no local containers/images.
The Trivy schema checks are deliberately strict: actual native producer output must confirm
Metadata.ImageID and Metadata.ImageConfig.{os,architecture}; missing/mismatched values fail closed.
Actual OCI gzip/config/Docker-load compatibility remains a native CI gate, not inferred from mocks.

## Observed scanner-input failure correction

The first PR143 rehearsal at reviewed source 3a353079706582a304c474da48155a7125412922 built
all four native exports, then failed scanning. Pinned Trivy 0.74 treated an OCI tar as a Docker tar
(missing manifest.json), then tried an OCI-directory fallback at ARCHIVE/index.json. The correction
materializes the complete native OCI layout through the existing bounded streaming/hash/path checks,
checks exactly the expected native platform and attestation subjects, verifies all referenced config
and layer sizes, and retains exact original index/envelope bytes. Scanner entrypoints are written
only after full graph validation. The default release-index two-platform requirement is unchanged;
single-platform validation is an explicit native-only opt-in. The workflow passes the directory to
Trivy and uses Syft's explicit oci-dir source.

After successful export, available archives/reports/receipts now upload under always(), including
fixed step outcomes, even when a later gate fails. No gate is ignored or converted into success,
and final assembly still requires all native jobs to pass. Retention remains one day.

A local synthetic real-tar OCI fixture passed pinned Trivy directory input in license-only offline
mode and Syft oci-dir. Observed Trivy ImageID matched the exact config digest, and ImageConfig
reported architecture=amd64/os=linux; Syft emitted three synthetic components. This proves CLI input
compatibility and the observed metadata field shape only. It is not a native build, vulnerability
scan acceptance, real producer/source proof or substitute for the corrected native CI run. The
workflow retains its default scans and existing zero-fixable-HIGH/CRITICAL gate.

The scanner correction's targeted regression suite passed 116 tests before the final missing-
attestation-config negative was added. Whole-tree Ruff lint/format (373 files), Actionlint and diff
checks passed. Final combined validation is reported by the parent/reviewer at the frozen source.

## Boundaries and remaining integration

The credentialed tag publisher and all token permissions are unchanged. Rehearsal remains read-only,
requires public-repository native GitHub-hosted runners, and contains no registry login/publication,
release command, signing-service request or OIDC permission. Application source, charts, native
Linux runtime controllers, model behavior and production settings are unchanged.

Source-provenance schema/authentication awaits actual producer evidence. Maintainer tag signature
verification, source/main linkage, keyless workflow trust, authenticated statement semantics and
exact-byte multi-platform promotion/partial-conflict recovery are not implemented by this candidate.
They must not be inferred from local hashes, a separately declared source SHA or an existing remote
tag. No actual registry rehearsal/publication is authorized. The current amd64 publisher remains
disconnected until the complete producer/trust/promotion gates are independently reviewed.

No model/tool download, physical Mac/corporate access, paid infrastructure, commit/push, merge,
tag/release, registry publication, production data access or deployment was performed by this
implementation agent. Parent coordinates source review, commit, free CI and immutable evidence.

Next: independent reviewer assesses the live candidate; parent freezes its exact source and runs
authorized free native CI, then uses actual producer evidence to continue trust/promotion integration.
