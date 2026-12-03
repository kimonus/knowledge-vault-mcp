# Offline native inventory and residual assessment contracts

`scripts.ci.release_assessment` consumes an externally pinned canonical candidate manifest and
the original four native Trivy/CycloneDX reports from its asset inventory. It rechecks exact
source, report size/hash, Trivy config/architecture and the existing zero-fixable-HIGH/CRITICAL
policy. This metadata-only procedure does not reverify the full OCI graph; retain the separate
full candidate verification and independently reviewed execution evidence.

```sh
python3 -m scripts.ci.release_assessment inspect release-candidate.manifest.json release-assets \
  --source FULL_SOURCE_SHA --expected-digest sha256:EXPECTED_MANIFEST_HASH
python3 -m scripts.ci.release_assessment template release-candidate.manifest.json release-assets \
  --source FULL_SOURCE_SHA --expected-digest sha256:EXPECTED_MANIFEST_HASH > pending-assessments.json
python3 -m scripts.ci.release_assessment verify release-candidate.manifest.json release-assets \
  --source FULL_SOURCE_SHA --expected-digest sha256:EXPECTED_MANIFEST_HASH \
  --assessment reviewed-assessments.json
```

Use the digest/source from independently retained evidence. Outputs are printed; choose a fresh
private output location when retaining them. No network request, registry access or workflow
publication occurs. Input files are bounded regular files; duplicate JSON keys are rejected.

For pinned Syft 1.51.1, the declared root component must be a container with its version equal
to the exact runnable child manifest digest. The tool metadata must identify the pinned Anchore
Syft producer, and a bounded nonempty component inventory must exist. Config digests, other
architecture subjects, substituted reports and unknown producers are refused. This verifies
**declared subject metadata**, which anyone able to replace the report and its pinned inventory
could forge. Producer authenticity and semantic completeness remain false. A nonempty component
count cannot prove complete package coverage or that Syft actually ran.

The template creates one PENDING row for every residual Critical finding, bound to exact source,
child/config, platform, complete raw scan digest, result location and vulnerability/package/
installed-version/status fields. No owner decision is invented. Verification rejects missing,
duplicate, wildcard, cross-wired or stale rows and refuses the uncompleted template. A changed
report, candidate or source requires fresh bindings; do not transplant an earlier disposition.

Each completed review must name its owner identity, explicit `accept-residual-risk` or
`not-affected` decision, per-finding reason, vendor status/HTTPS reference, reachability evidence
and recheck condition. Every reachability evidence entry names an HTTPS URL, SHA-256 digest and
explanation; this offline validator does not fetch it or assess its truth. `reviewed_on` and
`expires_on` are exact ISO dates. Review cannot be in the future, expiry must be after the current
UTC day, and validity cannot exceed 30 days. Reassess sooner on the stated condition or any
image, package, scanner or vendor change. This contract does not suppress scanner findings,
produce VEX or modify vulnerability policy.

A valid result means only `assessment_structure_complete: true`. It always reports
`owner_approval_authenticated: false`, `source_authenticated: false` and
`production_gate_cleared: false`. Self-declared owner JSON cannot approve risk or authorize a
release. Independent owner authentication/authorization, evidence appraisal, trusted source/
workflow/tag/signatures, native recovery and existing release gates remain separate requirements.
No production publisher consumes these documents in this preparation.
