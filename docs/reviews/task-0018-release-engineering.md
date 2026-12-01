# TASK-0018 release engineering preparation

Base: application squash dd26669c8d85ddb593f7bc673fbfce247295af79. Scope: explicit operator
instruction on 2026-12-01; preparation, local verification and free CI, no publication or release.

Architect/implementer audited the existing release workflow and OCI tooling before implementation.
It already provides signing/provenance, chart packaging, checksums and broad security/recovery
gates. The candidate reuses those mechanisms and adds four native app/backup OCI exports, complete
offline index assembly, standalone source packaging and a safe rehearsal workflow. The credentialed
publisher has a tag-push-only job guard. Native Linux runtime and Kubernetes source are unchanged.

Local verification: 53 focused OCI/package tests passed. Repository Ruff check/format, actionlint,
lock check and Pyright passed. Full unit/property/contract/integration/e2e run used the real disposable
pgvector PostgreSQL path: 977 passed, four expected opt-in skips, one failed version consistency check
because the shared environment contained installed 0.4.1 metadata. The candidate was then installed
without dependencies into a private target directory; all three repository consistency tests passed
with the correct 0.8.1 metadata. No source/test condition was changed to conceal that failure.
Coverage: statements 97.94%, branches 92.86%; the existing coverage checker passed.

The focused suite additionally rejects missing/corrupt blobs, mislabeled config architecture,
missing SBOM, traversal, extra/mutated release assets and duplicate or unsafe checksum entries.
Unsigned fixture graphs establish integrity only. Native export/scanner execution and broader
workflow results are reported separately at exact CI SHAs, never predicted here.

Docker data root /opt/docker had approximately 11 GiB free when inspected; /tmp had about 2.5 GiB.
Four native image exports are delegated to disposable CI runners with explicit capacity checks.
No local image build or model download was performed. No review-built images need local cleanup.

The source allowlist was corrected to include the new release runbook. Local Helm chart packaging
passed, and manual chart packaging was retained in the read-only verification job when the publisher
became tag-only. An offline Cosign 3.1.3 blob-signature rehearsal passed on the packaged chart,
including wrong-key and modified-byte rejection. The tool binary matched upstream release SHA-256
4629c757b7618056f8ddd7e2625ae9fdd94c0372a65049520bc7d9df9efc7f71. No model was downloaded.
The first signing attempt exposed the v3 default bundle-format requirement; the pinned helper now
explicitly selects the supported legacy format, with ambient OIDC and transparency upload disabled.
CI applies this helper to both assembled index bytes and the package checksum manifest. It has not
yet run on real native exports because workflow publication is blocked by credential scope.

Independent model review was started in a separate agent but stopped at the account usage limit
before it could review a stable candidate or reproduce tests. The primary implementing agent
completed implementation and tests. Do not label this final candidate independently reviewed.

Limits/blockers: no multi-platform promotion/signing path has been connected to the existing
amd64 publisher. No authenticated signed release asset manifest or actual native-index signing
rehearsal has been completed. Local throwaway-key cryptographic negatives are verified; trusted
workflow identity and mismatched-subject signing gates remain pending. Existing machinery is retained,
but it does not prove this candidate ready. Complete and independently review those trust gates,
both native backup recovery runs and final per-child Critical dispositions before release
readiness. The runbook gives the exact remaining promotion criteria. Mac acceptance is separate.

No tag/release creation, external registry publication, merge, model download or deployment occurred.
Next: review the exact candidate and immutable CI evidence, resolve preparation gaps, then rehearse
the complete release path under the existing no-publication boundary.
