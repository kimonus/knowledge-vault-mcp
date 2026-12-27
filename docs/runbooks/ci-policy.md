# CI verification, routing and incident handling

Issue #169. The protected check contexts remain `quality`, `supply-chain`,
`kubernetes` and `inspector`. Active main ruleset 29364098 requires these
GitHub Actions checks with strict up-to-date branches. No bypass or protection
change is needed.

## Decision table

| Change or event | Verification before merge or delivery |
| --- | --- |
| Documentation under docs/ and CHANGELOG.md only | Core tests, dashboard Python/browser contracts, Inspector, Kubernetes and static security |
| Explicit app-only leaves in ci_policy.py | Above plus app image build, Trivy and SBOM |
| Backup script/test only | Above baseline plus backup image build, restore and scan |
| Dashboard/web only | Baseline plus app/dashboard images, independent dashboard regression, signing/SBOM, disposable Minikube TLS/network-policy rehearsal |
| Shared API/auth/schema, charts, locks, workflow changes, other paths | Full routine suite plus Apple native helper on public repositories |
| Release-sensitive paths | Full suite with original OCI native release rehearsal replacing duplicate source-built native Docker/Podman tests |
| Empty/unavailable/invalid PR diff | All checks; fail closed |
| Push to main | All routine platform, security and integration checks; then verified image/chart delivery |
| Weekly schedule (Monday 03:23 UTC), normal manual dispatch | Full routine suite and Apple helper, no delivery |
| Explicit image/OCI-only dispatch | Selected opt-in rehearsal; no delivery |
| Formal release rehearsal and publication | Exact OCI candidate runtime evidence, original signed evidence/trust checks and explicit release authorization |

Routes are a union, never a broad exclusion for src/ or tests/. The planner
uses the tested merge candidate and its validated base SHA, detects deletions
and both sides of renames, and exports explicit booleans. A documentation
change cannot mask a code change. The static preflight gates expensive jobs.
The aggregate supply-chain gate always runs for ordinary CI and verifies
every direct child's expected success or explicitly permitted skip.
Missing, failed, cancelled, unexpected skipped or malformed results fail.
Core quality, Kubernetes and Inspector still have their independent required
checks. Delivery depends on every required check and dashboard contracts.

## Workflow inventory and failure ownership

| Workflow | Role, trigger and failure response |
| --- | --- |
| ci.yml | Required core CI, conditional security/platform jobs, weekly drift, explicit manual rehearsal, main-only verified delivery. Failure blocks merge or publication. |
| standalone-docker.yml | Native Docker amd64/arm64 lifecycle; reusable conditional check and manual diagnostics. Required when selected. |
| standalone-podman.yml | Native Podman amd64/arm64 lifecycle; same policy on public runners. |
| standalone-compose-e2e.yml | Synthetic Compose lifecycle; reusable routine platform check and manual diagnostics. |
| standalone-backup-draft.yml | Backup command/retention rehearsal; reusable routine platform check. |
| standalone-restore-rehearsal.yml | Restore rehearsal; reusable routine platform check. |
| standalone-app-recovery.yml | App crash/recovery rehearsal; reusable routine platform check. |
| standalone-network-isolation.yml | Network isolation; reusable routine platform check. |
| standalone-offline-runtime.yml | Offline synthetic embedding runtime; reusable routine platform check. |
| standalone-private-secrets.yml | Private secret files and isolation; reusable routine platform check. |
| apple-helper-native.yml | Apple handoff native helper; selected changes, weekly/manual diagnostics; public only. |
| standalone-arm64-real-model.yml | Existing explicitly authorized one-time native real-model experiment. Not routine CI; preserve all authorization guards. |
| standalone-podman-real-model.yml | Existing explicitly authorized one-time Podman real-model experiment. Not routine CI; preserve all authorization guards. |
| release-rehearsal.yml | Manual or selected release-sensitive PR. Original native OCI matrix plus both exact-candidate runtime matrices and assembly. No publication. |
| release.yml | Explicitly authorized formal tag publication; authenticated producer and receipts, exact digest scans/signatures/SBOM/provenance. Failure blocks release. |
| ci-failure-report.yml | Default-branch workflow_run metadata only. Failed main or scheduled CI creates/updates a deduplicated actionable issue. Superseded cancellations ignored. |

Independent manual diagnostics and explicitly authorized experiments are
owned by the dispatcher: investigate failure, preserve evidence and rerun
only when permitted. They are not substitutes for required CI. Selected
platform jobs are no longer nine unconditional parallel PR workflows.
Private repositories retain native Docker amd64; public-only jobs are
explicitly skipped, not treated as platform support evidence. Native
formal publication requires both Docker receipts and four Podman shard receipts. Main incident issues
are maintainer-owned: diagnose, fix or revert, confirm full green main CI and
verified delivery, then close. No automatic live deployment or rollback.

## Artifact and cache trust

On full platform routes, one disposable amd64 app build and one backup build
produce run-local archives for the seven Compose/backup/recovery jobs and
supply-core/supply-backup. Import verifies the archive checksum, exact Git
source and image config ID; selected consumers refuse a missing archive rather
than rebuilding. Isolated app/dashboard/backup routes keep their direct build.
Native engine builds and original release OCI candidates remain independent. Buildx is pinned. GHA cache scopes separate
app, backup and dashboard; main push writes trusted image-layer caches,
PRs only read. Trivy database cache uses a UTC-day key and normal refresh
(no stale-database override); Playwright uses the frontend lock hash.
Cache hits never bypass current scans, tests, signing or provenance.
Main delivery retains exact published-digest security verification.
Separate SBOM artifacts are named sbom-core, sbom-backup and sbom-dashboard.

Podman lifecycle/offline and upgrade/recovery scenarios run on separate hosted
runners for each architecture; the upgrade test retains its ordered boundaries.
Both shards must pass and emit exact receipts. Pytest reports per-test timings.
Static preflight exercises archive corruption, wrong source/image identity and
real Git diff routes (including a rename out of an app-only path).
PR native matrices fail fast on failure, while main/manual runs retain all
architecture diagnostics. This trades an extra native runner setup per arch for
shorter wall time; source-built Podman runs repeat their native build per shard.
Formal standalone rehearsal loads the original exported OCI children into
each native engine. It does not rebuild those children. Required JUnit
tests must pass, with only the explicitly historical reproduction allowed
to skip. Backup restore and retention must pass. Receipts bind source SHA,
run/attempt, engine, architecture and exact config/child digests.
Publication authenticates the original ZIP digests and receipts, then
rechecks them before publication effects. The normal main delivery is a
Kubernetes delivery, not proof of an authorized formal native release.

## Baseline and acceptance measurements

Observed on PR #171, using GitHub Actions job timestamps:

| Previous workflow/job group | Elapsed job duration / summed runner-minutes |
| --- | --- |
| CI (run 49155907794) | supply-chain 11:08; all six jobs 19.93 runner-min |
| Standalone Docker (49155907920) | amd64 9:03, arm64 9:30; 18.55 runner-min |
| Standalone Podman (49155907835) | amd64 21:08, arm64 17:45; 38.88 runner-min |
| Seven smaller standalone workflows | 13.67 runner-min |
| Total | 91.03 runner-min, excluding queue and billing multipliers |

The seven runs were 49155907796, 49155907832, 49155907808, 49155907777,
49155907867, 49155907782 and 49155907843. Historical PR #153 supply-chain
was 12:13 (Minikube 369 seconds plus 29 seconds cleanup; builds 160 seconds).

For comparable runs, retrieve all job timestamps, including paginated
results, and compute wall-clock and runner time separately:

```bash
for run in "$@"; do
  gh api --paginate "repos/kimonus/knowledge-vault-mcp/actions/runs/$run/jobs?per_page=100" \
    --jq '.jobs[] | select(.started_at != null and .completed_at != null and .conclusion != "skipped") | {name,started_at,completed_at,conclusion}'
done | jq -s 'map(. + {seconds: ((.completed_at|fromdateiso8601)-(.started_at|fromdateiso8601))}) | {jobs:.,runner_minutes: (map(.seconds)|add/60),execution_span_minutes: ((map(.completed_at|fromdateiso8601)|max)-(map(.started_at|fromdateiso8601)|min))/60}'
```

PR #172 run 49160763391: 25:15 wall time and 93.80 runner-minutes (failed
Syft checks, so not a successful full-run comparison). Podman amd64 spent
1087 seconds in pytest alone, out of 1213 seconds total. The new shard and
shared-image design must be benchmarked against this result.

Record cold and warm caches, selected route, queue delay (run created_at
versus first started_at), exact source and run URLs. Compare doc-only,
app-only, backup-only, dashboard-only and shared/release-sensitive changes.
Check a main run for verified delivery and a failed selected child for
blocked publication. The 2–4 minute ordinary and 5–8 minute full-path
targets are not measured results. Full platform validation is constrained
by native Podman (21 minutes in the baseline); requiring that evidence
before merge or delivery intentionally lengthens that path. Formal native
rehearsal also transfers original images. Do not trade away these checks
to achieve a time target. Reassess routing/cache overhead from actual runs.
Keep issue #169 open until measured results and post-merge gates are verified.

### Main delivery completion regression

PR #172 merged at 447e3c74. Main run 49166394430 completed its 25
verification jobs successfully in 15:38 (106.85 runner-minutes), but
unexpectedly skipped delivery and delivery-bundle. An overall successful
workflow is therefore not sufficient evidence of publication. Explicit direct
dependency success conditions replace the implicit transitive success check;
main-only delivery-verified fails if delivery or bundle is not successful.
All original digest checks and publication authorization remain unchanged.

## Kubernetes schema snapshot

CI, release verification and the delivery bundle validate rendered manifests only through
`scripts/ci/kubeconform.sh`. It reads the schemas committed in `scripts/ci/schemas/kubernetes/`,
checks them against `SHA256SUMS` and runs `kubeconform -strict` without any remote schema location,
so validation needs no network. Installing Helm and kubeconform still downloads pinned,
checksum-verified archives.

A changed, missing or extra file in the snapshot fails the run. A resource kind that has no schema
fails as well: add it to the snapshot instead of passing `-ignore-missing-schemas`, which the
wrapper rejects. The only skip is Traefik's `IngressRoute` custom resource in the Traefik example.

The checksums detect corruption and make every change visible; they do not authenticate a change
made together with its manifest. Review any diff under `scripts/ci/schemas/`.

### Updating the schemas

Update when a chart renders a new resource kind, when the validated Kubernetes version changes, or
to take an upstream schema fix.

1. Edit `scripts/ci/schemas/kubernetes/source.conf`: `KUBERNETES_VERSION`, the full
   `UPSTREAM_COMMIT` SHA from `yannh/kubernetes-json-schema`, and `SCHEMAS` (file names without
   `.json`, such as `deployment-apps-v1`).
2. Run `sh scripts/ci/update_kubernetes_schemas.sh`. It downloads from that commit only and
   regenerates `SHA256SUMS`.
3. Review `git diff scripts/ci/schemas`. Without a `source.conf` change the diff must be empty.
4. Run `sh scripts/ci/test_kubeconform.sh` with kubeconform on `PATH`, render the chart and
   validate it with the wrapper, then open a pull request.

The test fixtures use `ConfigMap`, `Service` and, as the deliberately absent kind, `Secret`. If
`Secret` is ever added to the snapshot, pick another absent kind in `test_kubeconform.sh`.
