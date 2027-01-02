# Changelog

An offline synthetic-only prospective evaluation prototype is available in
`docs/runbooks/prospective-synthetic.md`; it does not connect to or modify the vault.

All notable changes follow Keep a Changelog. This project uses semantic versioning after its first
stable release.

## [Unreleased]

**Action required on upgrade when embeddings are enabled: rebuild all embeddings.** See
[the embedding runbook](docs/runbooks/embeddings.md#upgrade-to-the-tokenizer-jsonv1-identity).
Until then semantic search returns nothing for existing assertions and reports
`embedding_degraded`.

**Action required before each production upgrade:** take a
[pre-upgrade recovery point](docs/runbooks/backup-restore.md#pre-upgrade-recovery-point).

### Changed

- Commit results report each item's stored `status` and, for a superseded record, `successor_id`.
  Saving a superseded fact again still leaves it superseded, but the result now says so, and
  matches that are superseded, uncertain or disputed are listed in `readback_ids` (#233).
  Reconnect clients to refresh tool descriptions and update installed copies of the flush skill.

### Fixed

- Standalone deployments can keep a newer schema when rolling back (#241): the schema guard,
  `knowledge-vault-migrate` and the controller now honour the compatibility record. The
  controller's `upgrade` asks the candidate image before it stops anything and refuses one that
  cannot run on the database. Builds made before this change still require their exact head: to go
  back to one, follow
  [the standalone steps](docs/runbooks/migrations.md#standalone-going-back-from-0010-to-a-build-without-the-record).
- `check_knowledge_candidates` no longer slows down from the eleventh candidate of a call when it
  matches by words, during an embedding rebuild or with embeddings disabled. A long candidate could
  take tens of seconds (#257).
- The word-prefix fallback for non-ASCII questions no longer skips three particular words taken
  from the project's own evaluation questions (#235). Questions that relied on that, such as ones
  asking which "function" of a thing is preferred, now get no prefix matches and depend on
  semantic search.
- Semantic search no longer reads every record to learn whether any awaits an embedding rebuild.
  Migration `0010_embedding_model_index` adds an index; writes wait while it is built.
- A worker maintenance step that hangs, for example on a database lock, is cancelled after 60
  seconds and counts as failed, so it no longer stops the other steps and embedding.
- Secret detection also covers prefixed variable names such as `DB_PASSWORD` and `MY_API_KEY`, and
  phrases such as "password for the database: ..." in English, Russian and Polish. Text or an
  artifact that assigns a value to such a name is now refused, including some code. References and
  placeholders such as `${VAR}` or `<value>`, on/off words and pagination tokens are allowed.
  Records already stored stay readable; only new writes are screened.
- Dashboard request budgets are counted separately for signed-in and other callers.
- A maintenance step that kept failing stopped all embedding, because each iteration retried it
  first. Embedding now continues, the other steps still run, and failed maintenance is retried at
  most once a minute. A failed usage or security counter purge now also withholds the `worker`
  heartbeat (#237).
- Rolling the application back across a migration no longer hangs for builds that contain
  `knowledge-vault-schema`: a compatible older image starts, an incompatible one fails at once
  (#234). Migration `0009_schema_compatibility` records which applications may run.
  **On upgrade:** `scripts/helm_upgrade_check.py` will report the changed init container and
  migration Job commands; review and accept them. Builds without the command still cannot run on
  the newer schema: see [the rollback runbook](docs/runbooks/migrations.md#rollback).

### Added

- `scripts/helm_upgrade_check.py` refuses an upgrade whose rendered objects or hooks differ from
  the release in anything but the verified images, so a stale values file cannot silently revert
  configuration. The chart schema now rejects unknown keys under `auth` and `database`.
  The check also refuses (exit 2) manifests that use the `!` tag, a `<<` merge key, a `!!binary` key
  or mapping keys that may become the same key.
- `BACKUP_CLASS=pre-upgrade` writes an encrypted snapshot that ordinary retention, including that
  of earlier images, does not remove; scheduled backups of the same database release it after a
  fixed 72 hours. Fixes same-day retention displacing the pre-upgrade snapshot. Each installation
  needs its own restic repository.

### Changed

- Route CI checks by candidate changes, parallelize image/backup validation, and require
  applicable standalone compatibility before merge or verified main delivery.
- Cache trusted build layers and scanner/browser downloads without bypassing fresh security checks.
- Raise default per-principal read and write rate limits to 300 and 120 calls per minute;
  explicit environment overrides and the admin limit remain unchanged.

### Fixed

- A query that names a distinctive technical identifier (`Pump-B7`, `MAX_RETRIES`, or text in
  backticks) can now return the records that spell it, although its other words are not in them.
  This applies only when no words match and there are no quotes or operators, to identifiers in at
  most five records. At most five such records are added after the first five results, labelled
  `partial`; they may not answer the query. No migration or reindex. Cursors of queries that name
  an identifier do not carry across this change; restart from the first page.
- Backup Jobs no longer lose their first attempt where a network policy admits a new Pod only after it
  has started: the script waits about 30 seconds for the database to accept connections and logs why
  it gave up, as a fixed reason; client messages, which can quote the connection string, are not
  copied into the log.
- Client ingestion guidance now states generally that each assertion keeps its source's language,
  technical literals, actor, modality and negation, and an explicit decision with its reason.
  Guidance only; validation and stored data are unchanged. Reconnect clients after upgrade.

- Search no longer ranks a differently-cased technical identifier above the exact one: among
  ranked candidates an exact record never ranks below a conflicting one, and a record with only
  another casing is labelled `partial`. This does not guarantee that every exact record is found. No migration or reindex. Cursors of queries that name such an identifier are refused
  across this change; restart from the first page.

### Added

- Add optional MCP assertion preflight, safe rejection reasons and per-stage ingestion metrics.
- Explain provenance and verification prerequisites in client-visible instructions and schemas.
- Search results say what stored words support: page `support` and per-result `match`; the
  compatibility `search` tool marks unverified candidates in the title.
- Opt-in content-free `search_diagnostics` logging (`config.searchDiagnostics`).

### Fixed

- Clarify that lexical search support describes candidate selection, not factual verification
  or absence of knowledge (#211).
- Bound embedding inference OpenMP defaults to readable container CPU quotas,
  preserving explicit operator overrides (#206).

- Tokenize with the model's `tokenizer.json`. For snapshots of the default multilingual model
  whose `tokenizer_config.json` names no tokenizer class (upstream revisions before `e8f8c211`),
  the library loader replaced the Unigram tokenizer with a WordPiece one that mapped much
  non-English text to the unknown token. A model whose loaded tokenizer algorithm differs from its `tokenizer.json` and is
  not a validated snapshot, or that has neither `tokenizer.json` nor `vocab.txt`, is now refused.
- Store vectors and jobs under `<model>#tokenizer-json-v1` instead of the model name, so vectors
  of the previous inference path are never compared with corrected ones. During a rebuild search
  reports `embedding_degraded`, candidate checking also matches unrebuilt records by words, and
  statistics (`embeddings_awaiting_rebuild`) and the watchdog report the remaining records.
- Separate ingestion identity from the historical normalized content fingerprint; preserve
  original technical wording, scopes, omission semantics and safer repeat metadata handling.
  Migration 0008 requires stopped writers and drained/aborted staging; previous writer versions
  are not safe on the expanded schema. See the ingestion integrity rollout runbook.
- Invalidate stale maintenance revisions when ingestion enriches sources or links evidence;
  preserve ignored-field diagnostics and require readback on temporal evidence replay.

- Short keyword queries that matched nothing may match word beginnings (#183), and `-word`
  exclusions now apply to semantic ranking too, not only to text ranking.
- Accept GHCR's singular blob upload route while retaining repository and host checks.
- Report backup execution stages and failure exit codes; retain failure diagnostics in Kubernetes.

### Security

- Upgrade Debian shadow packages in the application, backup, Dashboard, and Apple handoff images
  for CVE-2026-150246. Upgrade the backup image's pinned `golang.org/x/net` for CVE-2026-97044
  and CVE-2026-97047. Follow the existing release procedure to replace the affected images.

## [0.9.4] - 2026-12-12

### Added

- Add content-free hourly MCP activity aggregates, client-family configuration, retention,
  lifetime utilization and quality statistics, and additional bounded runtime metrics. Upgrade
  requires the `0007_usage_analytics` database migration before starting updated services.
- Add restricted, best-effort aggregate security signals and an optional watchdog volume threshold.
- Accept caller-supplied request IDs only when they are UUIDs; other values are replaced to avoid
  copying arbitrary request data into logs.

### Security

- Update the pinned restic compression dependency to address CVE-2026-116591.
- Upgrade glibc in the application, backup, Apple helper and Dashboard images for
  CVE-2026-136270. Operators upgrading should replace the images they use according to the
  existing release procedure.
- Upgrade util-linux packages in the Dashboard image for CVE-2026-53613.

- Refresh the application and Apple credential-handoff helper to a pinned Debian Trixie Python
  base and pinned security updates. The backup image uses the PostgreSQL 17 client on Trixie
  without the server or libxml2. Operators upgrading must replace all three images and run the
  normal offline-model and backup recovery checks before using the new images.

### Release preparation

- Preserve offline verifier network isolation on standard GitHub runners and install
  the pinned verifier at its required path.
- Use GitHub's branch protection summary and exact-current-commit checks for release
  validation without a separately provisioned administrative read token.
- Rescan each original native image independently before publication, preserving the
  architecture-to-image identity check.
- Integrate authorized native multi-platform app/backup publication with authenticated exact-main
  source context, original artifact ZIP verification, offline consumer trust, individual signed
  residual decisions, scoped HTTPS registry copying/readback and immutable draft asset recovery.
  Publication now requires separately provisioned operator trust/grant material and a fresh exact-main
  rehearsal; no release or residual risk acceptance is performed by implementation or local tests.
  Source distributions include the standalone verification modules and available Apple guides.

- Add a local-only exact-byte candidate promotion rehearsal with private content-addressed storage,
  immutable version conflict refusal and durable interrupted-copy recovery. Production publishing
  and trust gates are unchanged; no upgrade action is required.
- Add offline pinned Syft declared-child metadata checks and exact-image/scan-bound residual
  Critical assessment templates and structural validation. Owner approval, inventory completeness
  and production trust remain independently required; no upgrade action is needed.
- Prepare an offline exact-subject publisher and signed-tag verification policy. Authenticated
  rehearsal-context production and real cryptographic acceptance remain pending; missing evidence
  refuses. No publishing permission, signing identity or upgrade action changes.

- Integrate exact exported-child native backup recovery, per-child scan/recovery receipt binding,
  residual Critical inventories and complete canonical release asset checksums into publication-free
  rehearsal. Native execution and producer authentication still require independently reviewed CI
  evidence; no release, upgrade or deployment action is performed by this preparation.

- Add optional offline candidate inventories and operator statement verification, with pinned
  rehearsal producers. Production release trust is unchanged; no upgrade action is required.
- Add native amd64/arm64 app/backup OCI candidate assembly, bounded byte/subject checks,
  deterministic standalone source packaging and a read-only publication-free rehearsal.
  Manual release dispatch skips the credentialed publisher. Multi-platform promotion and
  release readiness await independent review; no upgrade action yet.

### Portability preparation

- Add a separate fenced Docker Desktop service/TLS/full-model adapter, durable credential generations,
  shared native migration/forward recovery, encrypted fresh restore/retention, restartable owned
  resource cleanup and private host-control cleanup. Add one physical execution runner for both
  Apple engines with real TLS/MCP, model/security/network, interruption/recovery and cleanup probes.
  No physical Mac execution or support acceptance is claimed; execution still requires separately
  authorized personal hardware and already provisioned pinned images/model weights.

- Extend experimental Machine orchestration with private existing-password repository staging and
  fenced native backup/upgrade dispatch. Paths stay allocation-owned; no remote repository,
  credential creation or Mac runtime acceptance is implied. No installed-instance upgrade action.

- Add guarded named-Machine source staging/native lifecycle dispatch with durable lost-ack receipts,
  and non-root Desktop credential-volume handoff/reconciliation/cleanup. The helper image is
  separately prepared; native image/security/copy-up and physical Mac gates remain unverified.

- Add separate experimental Apple Silicon Docker Desktop/Podman Machine identity preflight,
  private transfer/mount/cleanup contracts and a physical acceptance evidence harness.
  Native Linux guards are unchanged. Mac runtime acceptance and host orchestration remain
  pending; do not use this preparation as a supported Mac installation path.

### Security

- Update the frontend development dependency cross-spawn to 7.1.2 for CVE-2026-137199,
  preserving the existing npm audit gate and runtime dependency pins.
- Pin the Debian zlib fix for CVE-2026-85091 in application, backup and Dashboard images,
  retaining the zero-fixable-HIGH/CRITICAL image gate. Rebuild images to pick up the fix.
- Pin patched Debian PAM and Zstandard packages in application, backup and Dashboard images for
  CVE-2025-6020 and CVE-2026-124851. Rebuild the images to pick up the fixes; no live deployment
  is changed.

### Added

- One explicitly authorized pinned real-model verification per native Linux rootless Podman
  architecture (amd64/arm64), reusing the accepted trusted manifest and lifecycle/security gates.
  Synthetic platform acceptance is recorded; full Podman acceptance awaits independent review.
- Explicit native Linux rootless Podman lifecycle backend and native amd64/arm64 CI candidate,
  preserving the managed Docker lifecycle and security contracts. Podman platform acceptance
  requires actual native execution evidence and independent review.
- One explicitly authorized native Linux ARM64 real-model CI verification, with pinned revision,
  trusted file checksums and offline inference before managed lifecycle and recovery checks.
- Native amd64/arm64 managed Docker lifecycle CI on standard public GitHub runners, with
  architecture/dependency evidence, synthetic offline model, backup/restore/retention and
  bounded fixture cleanup. This does not declare arm64 platform acceptance or publish images.
- Local standalone Docker lifecycle with loopback TLS, private per-service credential volumes,
  scoped MCP/API authentication, durable PostgreSQL/pgvector storage, explicit serialized
  migration, schema compatibility checks, restart and forced container recreation.
- Lexical maintenance worker and offline local embedding profile with schema-guarded rebuilds.
  Downloads stay disabled; models must be provisioned before startup.
- Encrypted restic backup with full-data verification and a success heartbeat; recovery creates
  a new isolated instance with new credentials and TLS, without overwriting a database.
- Backup-before-upgrade workflow, stopped writers on upgrade failure, and token rotation with
  overlap followed by retirement. See the [Docker runbook](docs/runbooks/docker-standalone.md).
- Shared bounded secret-file settings for application and Alembic, retaining direct/file conflict
  rejection and secret-safe diagnostics.
- Docker lifecycle/recovery/security CI with synthetic offline weights, plus optional runtime
  testing using an operator-provisioned real model. Existing Kubernetes behavior stays independent.
- Podman image smoke, macOS preflight and a synthetic UID mapping probe are retained for later
  verification. Podman/macOS support is not claimed. Multi-platform OCI rehearsal remains
  nonpublishing and does not establish signature trust or deployment support.

### Fixed

- Measure operational heartbeat age at query time so a concurrent worker heartbeat cannot
  appear to be in the future merely because a statistics transaction began earlier.
- R-019: persist successful migration before gateway exposure and recover forward on the candidate
  database after that boundary. Preserve acknowledged writes across interrupted verification;
  refuse unsafe snapshot-rollback advice for ambiguous legacy interrupted upgrades.
- Correct the Unicode property test to the persisted NFKC-then-casefold contract. Preserve
  existing normalization and content hashes; add fixed Unicode vectors and PostgreSQL legacy-row
  deduplication/replay verification. No data migration is required (ADR 0011).
- TASK-0018: quiesce writers before the verified upgrade backup; persist crash-safe lifecycle
  phases and immutable credential generation selection; lock before configuration reads;
  bind offline embeddings to their verified manifest; coalesce concurrent schema checks;
  require a fresh successful worker heartbeat for lifecycle acceptance.
- With embeddings disabled, the worker continues cleanup and its heartbeat without claiming queued
  embedding jobs. Roll out the worker after changing the setting; pending jobs resume with an
  embeddings-enabled worker.
- Backup smoke cleanup selects only the exact container ID returned by successful creation,
  protecting unrelated containers if a test name collides.

### Upgrade notes

- Standalone clients resolve `credential-path` after rotation; the current token is in the selected
  immutable generation. Interrupted operations require `recover` or a fresh-target restore as
  directed by `status`. Older full-profile revision aliases require a manifest-bound fresh restore
  and reembed; Kubernetes defaults and persistence schema remain compatible.
- No schema migration or action is required for existing Kubernetes clients. Standalone mode is
  opt-in and uses images built from this implementation; older released images lack its entrypoints
  and configuration. Keep instance state and restic recovery credentials private and independently
  recoverable. Do not adopt an existing database volume. Local source-build image IDs are supported;
  publishing or installing a signed multi-platform release remains a separate operation.

## [0.8.1] - 2026-11-21

### Fixed

- Preserve exhaustive Dashboard browsing of compressed Unicode assertions on PostgreSQL 17.8.
  Materialize retained text inside the database before taking its 400-character excerpt,
  avoiding upstream TOAST substring regression #19406 without changing stored knowledge,
  pagination, response bounds or database schema. Upgrade the core image before enabling
  Dashboard; no database restart, credential change or frontend update is required.

## [0.8.0] - 2026-11-21

Dashboard remains disabled on upgrade. Existing HTTP/MCP clients need no credential changes.
Dashboard enablement requires a compatible core, separately provisioned exact-read inspection
identity and browser credentials, a dedicated private TLS hostname, verified signed image digests
and enforced NetworkPolicies. Upgrade core with Dashboard disabled before a BFF-only rollout;
see `docs/runbooks/dashboard.md`. Dashboard adds no database migration or persistent storage.

### Security

- Address independent PR3 review: clear private views immediately when logout begins, abort
  stale reads and bound the isolated logout exchange. Keep Sign out visible on narrow detail
  screens and respect smaller advertised core page limits across Explorer, Portal and history.
  Keep the initial applied Explorer view stable so draft edits do not amplify inspection reads.
  No deployment or existing core-client action is required.

- Address independent Dashboard PR2 review: bound anonymous readiness admission and dependency
  work with a separate probe budget, cached results, single-check admission and a short deadline.
  Clarify that Access edge expiry responses precede origin JSON handling and add PR3/PR4 client
  and real-browser verification requirements. No deployment or live credential changes.

- Add an isolated, disabled-by-default Dashboard BFF with exact-read inspection adapter,
  separate browser HMAC credentials, absolute 30-minute signed sessions, per-request revocation,
  optional origin-validated Access identity, Host/Origin/CSRF/CSP controls and bounded HTTP.
  No credentials or cloud changes are provisioned by an upgrade. No upgrade action is required
  for existing core clients. See `docs/runbooks/dashboard.md` before optional enablement.
- Bound shared Access JWKS downloads to 128 KB and an absolute timeout; disable environment
  proxy inheritance. Core and dashboard use the same pure auth source, bundled independently.

- Rebuild the backup helper with digest-pinned Go 1.26.11 to remove CVE-2026-97054 from the restic
  binary. The existing supply-chain gate detected the older toolchain while validating inspection
  PR1. No live image or deployment is changed by this source update.

### Added

- Optional Dashboard Helm workload, ClusterIP Service, separate ConfigMap/Secret references,
  TLS-only opt-in ingress and explicit least-privilege NetworkPolicies. The default remains
  disabled and renders no Dashboard resources; dashboard-only updates do not change core Pod
  templates. Add independent signed image/SBOM release integration and installation, upgrade,
  rollback, removal and real Access-session verification procedures. Existing deployments
  require no action. Enablement, credentials and public routing require operator approval.

- Optional React/TypeScript Knowledge Explorer and deterministic Knowledge Portal, with all-status
  exhaustive browsing, filters, complete paged provenance/artifacts/relationships, temporal
  resolution and raw evidence. All stored content renders inertly through the same-origin BFF.
  Add private/Access browser flows, accessible responsive navigation, locked frontend contracts,
  component/browser security coverage and an independent non-root dashboard image. The image is
  disabled by default; no existing core client credential action or automatic enablement.
  Conditional Helm deployment and signed image/SBOM publication ship with this release.

- Core protocol-1 inspection API at `/api/v1/read`: exhaustive all-status/strict lexical browsing,
  deterministic catalogs, paged provenance/artifact/relationship/temporal inspection and bounded
  ranked reads. Dedicated exact-read inspection principals are optional and unconfigured by
  default; ordinary HTTP/MCP contracts remain unchanged. See `docs/http-inspection.md` before
  provisioning a principal: it is refused on every ordinary HTTP/MCP route, including usage reads.
  Inspection uses read-only transactions and does not write usage metadata. No dashboard, browser
  authentication, Helm workload, extra database/model or public exposure is enabled.

## [0.7.0] - 2026-11-06

### Security

- Upgrade apt and libapt-pkg in both images to address CVE-2026-109518. Rebuild both images to
  pick up the fix.
- Update the backup image's golang.org/x/net to v0.62.0 for CVE-2026-78661.

### Fixed

- The disposable M1 lab waits for PostgreSQL to become PID 1 before accepting `pg_isready`.
  The image's temporary initialization server could otherwise appear ready and remove its
  socket just before migrations. Interrupted attempts must remain in evaluation evidence;
  retry them in fresh resources without reusing incomplete receipts. No production change.

### Added

- The M1 lab, pilot and synthetic feasibility tools below are experimental evaluation tooling;
  they do not enable a hosted client study or establish production retrieval quality.

- Bounded, blinded lexical M1 pilot preparation using six existing development cases, a seeded
  execution order, private artifacts and explicit missing evidence; no assistant is simulated.

- Auditable M1 `solo_operator` scoring with one evaluator, explicit human/model/deterministic
  provenance, optional manual review, trace-bound client receipts and missing-judgment reporting.
  Readable source/truth cards and exported audit/judgment/receipt JSON Schemas support operator
  review without hand-reading the corpus. Duplicate truth-audit artifacts cannot count twice.

- Separate offline semantic mode for the isolated M1 client lab. It requires an independent
  full-revision model snapshot and SHA-256 manifest, verifies dimensions, complete indexing,
  and vector-only retrieval, and records model and memory provenance. The existing disabled
  smoke remains available; a real-model run awaits an independently acquired snapshot.
- Synthetic-only isolated retrieval feasibility prototype with a read-scoped MCP client, bounded
  gateway, local mock client and owner-checked workspace. It does not enable a hosted client study.
- Isolated M1 client evaluation lab runbook and bounded, network-disabled PostgreSQL/MCP harness
  for synthetic infrastructure checks. Lexical-only client evaluation needs no embedding cache;
  semantic evaluation needs an independent snapshot. Both require a separately configured
  assistant client; independent human reviewers are required only by the optional research mode.
- Admin-only, idempotent attachment of reviewed source-backed temporal evidence to an existing
  assertion UUID without changing its row, source rows, embeddings or supersession links.
- Bounded historical resolution for a superseded legacy assertion only when reviewed evidence
  identifies an implemented transition and its explicit successor. Unknown and correction cases
  remain excluded; no existing evidence is automatically reclassified.
- Review follow-up: attachment and flush share evidence-key locks; new attachments protect the
  target and successor against concurrent edits, while exact retries retain their original receipt.
- Reviewed attachment validates context and artifact provenance references on first insert;
  identical retries remain valid after referenced metadata changes.

### Changed

- Refresh locked Python dependencies and the application build's pinned uv image.

- When strict and subject-question lexical search are empty, a plain non-ASCII question with
  one remaining subject can use a five-character prefix to discover inflected word forms.
  Prefix collisions can return unrelated candidates; search remains discovery, not an answer
  or temporal resolution. Restart pagination after upgrading because rankings can change.

- Personal M1 acceptance now defaults to `solo_operator`; the strict two-human protocol remains
  available as `independent_review`. Judgment reports use schema v3 and name evaluation and
  retrieval modes, with separate metrics by judgment kind. Existing dual-reviewer CLI users must
  pass `--evaluation-mode independent_review`; legacy Python callers keep their strict default.
  No migration, production configuration or corpus/packet change is needed. Complete evidence
  does not automatically pass the M1 quality gate; real client results must be collected/scored
  and an operator acceptance decision recorded.

- M1 client evaluation now records explicit `lexical_only` versus `hybrid` retrieval provenance;
  disabled runs do not misleadingly report an embedding model. The operator protocol supports
  independent no-model client studies without presenting them as semantic quality evidence.
- M1 client scoring distinguishes unresolved conflict explanations from definitive answers and
  validates planned case/run pairs when the operator supplies the generated packet manifest with
  `--packets`. Reports retain partial and legacy scores but mark unchecked or missing runs; an
  independent study must include the manifest and two actual reviewers before quality claims.
- **Operator action required for legacy enrichment:** inspect source material and the target's
  content hash and successor link; use the admin attachment endpoint only for reviewed facts.
  Existing flush clients continue unchanged. No new migration is required beyond temporal schema
  revision 0006. Application rollback retains attached evidence in the additive table.

### Fixed

- MCP clients receive a minimal valid assertion example and explicit metadata dependencies in
  initialization/tool schemas: provenance locators, kind/state matching, active conflicting
  reports, historical roles, ASCII identities and UUID usage events. This addresses actual M1
  ingestion losses without relaxing server validation or changing source truth. After upgrade,
  reconnect clients to refresh instructions/tool schemas; no database/configuration change.

- M1 audit validation rejects source/truth-card digests used as a completed-review artifact
  digest. Importers must explicitly verify and seal the actual review artifact; semantic
  decisions and original provenance remain distinct from receipt normalization.

- M1 conflict gold text now attributes each location to an unverified report, preserving both
  competing records and the expected conflict outcome. Regenerate manifests for the second
  corpus digest revision and re-audit the changed card; old approvals cannot be hash-rewritten.

- Synthetic M1 sources now explicitly support gold observation timestamps and multilingual
  preference attribution; fixture identity aliases are documented separately from source facts.
  Case IDs and gold payloads are preserved. **Evaluation operator action:** regenerate packets
  and truth-audit templates for the corrected corpus digest; historical client evaluations
  cannot be reused as corrected-corpus acceptance evidence. No production migration is needed.

- Feasibility Python launches use the relocated read-only runtime's own library directory;
  the server scopes this loader path to Python so PostgreSQL keeps the image's library search.
- M1 lab MCP probes ignore inherited proxies and other HTTP environment settings. An owned,
  detached watcher cleans up a disposable run even when a PTY wrapper stops before Python's
  signal handler; crash recovery remains owner checked and idempotent.
- M1 lab container creation now runs inside the detached launcher, which waits for the Docker
  command to finish before cleanup. Manual recovery refuses an unresolved launch unless the
  operator confirms the daemon has settled.
- M1 lab manual cleanup now checks a durable lifecycle record even when its socket directory is
  gone. Uncertain Docker outcomes still require operator confirmation; missing records fail closed.
- M1 lab readiness probes now have bounded Docker CLI timeouts. Smoke runs retain private recovery
  metadata before Docker starts, and direct watcher invocations must validate and claim the run.
- Release checksums use artifact filenames, so downloaded assets can be verified directly with
  `sha256sum -c SHA256SUMS` outside the CI runner.

## [0.6.0] - 2026-10-31

### Fixed

- CI waits until the configured PostgreSQL database accepts a real query before running backup,
  restore, migration, or Inspector checks; server-level readiness no longer races database
  creation during container initialization.
- The watchdog CronJob skips a run more than two minutes late (`startingDeadlineSeconds: 120`).
  After a node restart the run missed during the downtime started seconds after the cluster,
  before DNS and Services were ready, and failed without checking anything.
- A failed watchdog run keeps the end of its log in the Pod status
  (`terminationMessagePolicy: FallbackToLogsOnError`), so its cause stays readable after the
  container and its log are removed.

### Added

- Blinded synthetic client evaluation packets and repeated-run judgment scoring, with no client
  connection or private source export. Evaluation runs require a fresh disposable vault and
  independent reviewers.
- Client-local source coverage accounting in flush guidance and independently judged source
  processing metrics. No transcript, ledger or source receipt is stored by the server.
- Content-free fixed-label search candidate histograms for strict text, conjunctive question
  fallback, vectors, and overlap.
- A source-first synthetic quality harness with 63 scenario packs, disposable PostgreSQL
  retrieval/temporal scoring, 200 distractor support, and optional two-reviewer extraction and
  answer judgment aggregation. It does not read production knowledge or download models.
- Immutable temporal source evidence, exact subject/property/scope identities and deterministic
  current/historical resolution independent of conversation import order. Explicit conflicts,
  uncertainty, timestamp precision, corrections, provenance, receipt-time filtering and history.
- Idempotent source reimports, temporal metadata diagnostics, authenticated MCP/HTTP resolution,
  and additive per-item evidence receipts. Generic text/vector search keeps its existing contract.
- Exact sequential/concurrent retries for one-call corrections, guarded by keyed request digests
  after staging purge. Old correction receipts can be retrieved with commit by their batch ID.

### Changed

- Plain questions with no strict text hit receive a bounded conjunctive subject-term fallback;
  exact syntax and successful strict searches keep their existing behavior. No schema or MCP
  response change. Search ranking and cursors can shift after rollout; restart pagination.
- **Operator action required:** restore-test a backup before migration 0006, run the Helm migration
  job and refresh client schemas/flush skill. Legacy records remain unchanged and unclassified;
  gradually enrich reviewed evidence. Use corrects_key to correct structured evidence rather than
  legacy supersedes_id. Roll back application images on the expanded schema; schema downgrade
  discards temporal evidence. See docs/temporal-knowledge.md for conservative resolution limits.

## [0.5.0] - 2026-10-29

### Security

- Require msgpack 1.2.3 or later for CVE-2026-114613, found by the release dependency audit.

### Added

- Independent evidence, temporal and workflow metadata, verification/review dates, named contexts,
  facet keys and non-web provenance. Existing assertions retain unknown evidence and unchanged text.
- Previewable, revision-checked and idempotent metadata correction, including lowering confidence,
  repairing dates and updating existing URL source metadata without changing a claim's meaning.
- Ordered procedure parts, prerequisites, supporting/equivalent assertions and explicit question
  resolution; bounded related-record inspection, topic aliases and advisory curation/review queues.
- Separate aggregate retrieval/fetch/use counters. Maintenance reads and candidate checks are
  excluded; actual use requires an explicit writer report. No popularity-driven ranking/deletion.

### Changed

- **Operator action required:** restore-test a backup before migration 0005; upgrade with the Helm
  migration job, then reconnect clients/update the flush skill. New metadata is additive and
  unknown values are not invented. Prefer application rollback on the expanded schema; downgrading
  0005 discards its metadata, links and counters.
- Retrieval can maintain incidental usage telemetry; disable with config.usageTrackingEnabled.
  Failed accounting does not fail retrieval and is flagged in usage.available and a metric.
- Confirmed forgetting cascades new assertion metadata/audit/usage/links, removes contexts left
  unreferenced by the deleted records, and reopens questions whose last retained answer was deleted.

## [0.4.2] - 2026-10-26

### Security

- Update certifi, filelock, Mako, opentelemetry-api, setuptools and virtualenv to patched versions and
  enforce minimum safe versions when resolving dependencies. Refresh the pinned Python 3.12 and
  PostgreSQL 17 images for the Perl and PCRE2 fixes, and explicitly upgrade OpenSSL in both
  images because the refreshed bases still predate that fix.
- Update the pinned uv and Go build images and the artifact upload action; use the same uv
  version in CI, release verification and container builds.
- Update restic's pinned Go modules, including x/net and klauspost/compress, to fix the
  additional vulnerabilities found in the backup image.
- Install the embedding dependencies in CI and release verification so the dependency audit
  checks the complete application runtime, including setuptools.
- **Operator action required.** Rebuild and redeploy the application and backup images to pick
  up the dependency and OS fixes; existing Pods keep their installed versions until replaced.

## [0.4.1] - 2026-10-05

### Changed

- The fixed flush rules, the `begin_knowledge_flush` description and the flush skill tell a
  client never to store its own system, developer, agent or tool instructions as the user's
  facts or preferences. Under 0.4.0 a client stored six rules from its own rule file as
  preferences, because the extraction guidance covers "all available context".
- An addition to a stored assertion is submitted only when it is meaningful by itself; a
  rewording or an incidental circumstance counts as already stored. A client had stored "the
  upgrade occurred in the morning" next to a 0.96-similar record of the same upgrade.
- **Operator action required.** Roll the API out and reconnect clients so that they receive the
  new rules.

## [0.4.0] - 2026-10-05

### Added

- `check_knowledge_candidates` (HTTP: `POST /api/v1/candidates/check`): a read-only call that
  takes up to 50 planned assertion texts and returns, for each, the closest stored assertions
  with ID, an excerpt, kind, status and similarity, and marks a text that is already stored
  exactly. An unusable or secret-shaped candidate gets its own error. Without embeddings it
  falls back to shared words. The server compares and never merges.

### Changed

- The instructions, the `begin_knowledge_flush` description and the flush skill reconcile a flush
  with `check_knowledge_candidates` instead of one keyword search per subject. Under 0.3.1 a
  client searched for `knowledge-vault` with a limit of 10 in a vault of about 1,800 assertions,
  did not see the stored fact, and inserted it again in other words.
- **Operator action required.** Roll the API out and reconnect clients so that they receive the
  new tool and instructions. The check embeds every candidate in the API process, so its cost
  grows with the number of candidates in a call.

## [0.3.1] - 2026-10-05

### Changed

- The commit result names the records worth reading back. `commit_knowledge_flush` and
  `correct_knowledge` return `readback_ids`: the IDs of items that kept stored values instead of
  submitted ones or that created a possible conflict. It is empty for a flush that only inserted
  records. The instructions and the `commit_knowledge_flush`, `correct_knowledge` and
  `get_knowledge` descriptions now say to read back those IDs only. A client that took all its
  guidance from the server was observed to read every inserted record back under 0.3.0, because
  the rule left the choice to its judgment.
- **Operator action required.** Roll the API out and reconnect clients so that they receive the
  new descriptions.

## [0.3.0] - 2026-10-05

### Security

- **Operator action required when Cloudflare Access is enabled.** `cloudflareAccess.privateHosts`
  (`KNOWLEDGE_VAULT_CLOUDFLARE_ACCESS_PRIVATE_HOSTS`) is now required. With an empty list the
  origin accepted device bearer tokens for every hostname that was not published, so a caller who
  could reach the origin directly with a stolen token and an arbitrary `Host` header bypassed the
  Access identity policy. The chart refuses to render and the service refuses to start without
  the list, and `.invalid` placeholder names are rejected. Set it to the LAN/WireGuard hostname
  before upgrading.
- Hostnames are compared after Unicode compatibility folding, and the ideographic, fullwidth and
  halfwidth full stops count as label separators, so an equivalent spelling of a hostname cannot
  select a different authentication rule.

### Changed

- **Flushes are incremental.** The delivered instructions, the tool descriptions and the flush
  skill now tell a client to search the vault once per subject before `begin_knowledge_flush` and
  to submit only what is new, changed or refined. The server merges only identical normalized
  text, so a repeated flush of a re-worded conversation used to insert every assertion again.
  A client may now supersede an assertion that it read in the session and that the conversation
  explicitly changes; before, a supersession needed an ID already known to the conversation.
- Clients no longer read every committed record back. They read only items whose outcome was not
  the planned one, that report ignored fields, or that created a possible conflict.
- **Operator action required.** Roll the API out and reconnect clients so that they receive the
  new instructions; update a locally installed flush skill and any copied fallback agent rules
  from `docs/runbooks/client-setup.md`.

### Added

- `commit_knowledge_flush`, `correct_knowledge` and the matching HTTP routes return `items`: for
  each accepted item its index, assertion ID, outcome, the assertion it superseded, the possible
  conflicts it created, and the submitted fields that an exact-content match did not apply. The
  entries hold no assertion text. No migration is needed.

### Fixed

- Both images upgrade `libpcre2-8-0` to `10.42-1+deb12u2`, which fixes CVE-2026-103111 (an
  out-of-bounds write on a crafted regular expression). No published digest of the pinned Python
  or PostgreSQL base image contains the fix yet, so the Dockerfiles install the pinned package;
  the step is to be removed when the base digests are next moved. Images released as 0.2.0 and
  earlier carry the vulnerable package.
- Two `begin` calls that arrived together with the same idempotency key could both try to create
  the batch (or artifact upload), and one failed with an internal error instead of returning the
  other's record. The loser now returns the existing record. The test for this had been passing
  by timing and now forces the race.

## [0.2.0] - 2026-10-03

### Added

- **Text artifacts.** A file that is itself part of the knowledge—CSV, code, Markdown, JSON—can
  be stored whole and linked to the assertions that describe it: `begin_knowledge_artifact`,
  `append_knowledge_artifact`, `commit_knowledge_artifact`, `get_knowledge_artifact`, the
  `artifact_ids` field on assertions, and the matching `/api/v1/artifacts` routes. Uploads are
  chunked and idempotent, identical content is stored once, a secret-shaped value discards the
  whole artifact, and an artifact is deleted when no assertion references it, including through
  `forget_knowledge`. Binary files are refused. Assertion responses gain an `artifacts` list,
  the forget preview and result gain `artifact_count` and `deleted_artifact_count`, and
  statistics gain `artifacts_total`.
- **Operator action required.** The upgrade adds revision `0004_text_artifacts`; the chart's
  migration Job applies it. Artifact text is stored in PostgreSQL and is covered by the existing
  backup. Reconnect clients so that they receive the new tools and guidance.

## [0.1.1] - 2026-10-03

### Fixed

- **Upgrade recommended for every deployment with embeddings enabled.** Searches that arrived
  together before the embedding model was loaded each loaded their own copy—more than a gigabyte
  apiece—and the API was killed for memory; clients saw the tool fail. The model is now loaded
  once per process however many requests are waiting, and encoding runs one call at a time.
- The release workflow published a `latest` image tag with 0.1.0 although the release policy
  says it publishes none: the metadata action adds it to semver releases by default. It is now
  disabled, and a test keeps it disabled. The `latest` tag on the 0.1.0 images stays where it is
  and must not be used; pin the digest.

## [0.1.0] - 2026-10-02

### Added (operational consistency)

- Heartbeats for the worker and the backup job, reported by `get_knowledge_statistics` and as a
  metric, and an optional watchdog CronJob that fails—and can notify a webhook—when the worker
  stops, backups stop, or embedding jobs die (revision `0003_operational_heartbeats`).
- Chart values for an existing PostgreSQL claim, backups to a host directory under a chosen user,
  `extraEnv`, and `extraObjects`, with a complete Traefik and host-path example, so that a
  deployment needs no hand-written manifests beside the chart.
- A manual rehearsal mode for the release workflow that publishes nothing.

### Fixed (operational consistency)

- The chart rendered integer settings of one million or more in exponent form, so the default
  `config.maxRequestBytes` reached the service as `2e+06` and the API and worker refused to
  start. Integer settings are now rendered as integers, and CI rejects exponent-form values in
  every rendered manifest.

- The chart's default API memory limit (1 GiB) was below what the embedding model needs once the
  API loads it for the first search (about 1.3 GiB). The default is now 2 GiB with a 512 MiB
  request, and the embeddings runbook states the measured requirement.

### Changed (operational consistency)

- The HTTP API and the MCP tools return the same response models. HTTP responses for assertions
  and searches now carry `untrusted_data`, append and abort responses include the batch ID, and
  the OpenAPI document describes responses.
- The service version is read from the installed package.

### Changed

- MCP initialization now delivers exhaustive extraction guidance with fixed trigger, safety,
  idempotency and readback rules. The client workflow verifies every distinct committed assertion
  ID and reports rejections, discrepancies and unavailable context without promising lossless chat
  preservation. Tool schemas and persistence contracts are unchanged.
- Added `config.ingestionPolicyVersion` and optional `config.ingestionPolicy` Helm values, mapped
  to `KNOWLEDGE_VAULT_INGESTION_POLICY_VERSION` and `KNOWLEDGE_VAULT_INGESTION_POLICY`. The packaged
  policy is used when no override is supplied; overrides are bounded and reject secret shapes.
- **Operator action required.** Deploy the updated application image, upgrade using the complete
  operator values file, reconnect clients and refresh the ChatGPT plugin connection. ConfigMap
  edits alone do not refresh running Pods or existing client sessions. See the Minikube policy
  configuration runbook.

Remediation of the [2026-10-01 independent review](docs/reviews/2026-10-01-independent-solution-review.md);
finding IDs in parentheses.

- **Operator action required.** With Cloudflare Access enabled the chart now requires
  `cloudflareAccess.publicHosts`, and the service refuses to start unless a real published
  hostname is configured. `cloudflareAccess.privateHosts` optionally restricts device bearer
  tokens to the listed private hostnames (KV-003).
- **Operator action required.** `ingress.className` no longer defaults to `nginx` and must be set
  when the ingress is enabled; unknown keys in chart values are rejected by the schema (KV-020).
- **Operator action required.** Embedding weights are loaded from local files only. Mount a
  populated cache through `modelCache.existingClaim`, or set
  `KNOWLEDGE_VAULT_EMBEDDING_ALLOW_DOWNLOAD=true` on a development machine (KV-011).
- `append_knowledge` rejects invalid or secret-shaped items individually over MCP instead of
  failing the whole part, and advertises its item bound (KV-004).
- MCP tool errors carry a stable `code: message`; HTTP returns 4xx problem details for malformed
  requests and 413 for oversized streamed bodies (KV-005).
- Corrections whose wording already exists supersede the named assertion and revive the existing
  one; `superseded` counts reflect what changed; re-affirming an uncertain or disputed assertion
  as current updates its status; superseding an assertion resolves its open conflicts (KV-008,
  KV-024).
- Retrieval returns provenance `sources`; `get_knowledge` and `search_knowledge` label results as
  untrusted data (KV-012).
- Timestamps without a UTC offset are interpreted as UTC.
- A worker embeds only jobs for its configured model and search ignores vectors produced by
  another model; `knowledge-vault-reembed` can be rerun and requeues dead jobs (KV-010).
- NetworkPolicies are rendered per component, so the bundled PostgreSQL is reachable from the
  application Pods on clusters that enforce them, and from nothing else (KV-014).
- API and worker init containers wait for the newest revision in their image rather than a
  hard-coded revision name (KV-013).
- **Operator action required.** The chart's default images are now the published
  `ghcr.io/kimonus/knowledge-vault-mcp` images (`values-minikube.yaml` selects the local build),
  and the chart ingress routes only `/mcp`, `/api/v1`, and `/.well-known` (KV-018, KV-020).
- OAuth protected-resource metadata is advertised only for published hostnames; the private
  endpoint answers with a plain `Bearer` challenge (KV-021).
- Possible conflicts are detected whether or not the assertions share a topic (KV-024).
- `generate_token.py` no longer accepts the pepper as a command-line argument (KV-024).
- The release workflow scans the pushed image digests and no longer publishes a `latest` tag
  (KV-023).
- Request metrics use a fixed set of route labels; uvicorn access logging is disabled in favour of
  the structured request log (KV-018).

### Added

- Database CHECK constraints for every enumerated column (revision
  `0002_enumerated_value_checks`); revision `0001_initial` now spells out its DDL (KV-013).
- Expiry of abandoned flush batches, purging of staging metadata and confirmation tokens, and
  expiry enforcement at commit (KV-009).
- Embedding claim leases, per-item fallback when a batch cannot be embedded, a worker metrics
  port with a liveness probe, and model-load back-off with a `degraded` readiness state (KV-010,
  KV-011, KV-018).
- Rate limits on MCP tools, `Retry-After` on HTTP 429, and throttled signing-key refresh (KV-015).
- `Origin` validation on the MCP endpoint (KV-019).
- Tool-call, search-latency, and connection-pool metrics (KV-018).
- Optional, content-free request spans behind `KNOWLEDGE_VAULT_OTEL_ENABLED` (KV-018).
- A test that the pgvector image pin and the project version agree in every file (KV-023).
- Regression tests through the real HTTP and MCP transport stack, concurrency tests, and a backup
  smoke test that runs read-only and asserts retention.

### Fixed

- The backup job failed under its read-only root filesystem because restic had no writable cache
  directory (KV-001).
- Backup retention never pruned because every snapshot formed its own group (KV-002).
- Assertion text and statement parameters could reach logs through database error messages and
  unstructured tracebacks (KV-006).
- Secret detection missed connection strings, cookies, several common token formats, this
  service's own device tokens, Unicode-obfuscated values, and every field other than `content`
  (KV-007).
- Host-header variants (trailing dot, repeated or missing header) let a device bearer token skip
  the assertion requirement for the published hostname at the origin (KV-003).
- Jobs claimed by a killed worker were never retried (KV-010).
- Documented token bootstrap commands and the MCP tool example did not work as written; a single
  generated token record is now accepted as the bootstrap value (KV-016).
- Setting `nodeSelector`, `tolerations`, or `affinity` produced invalid manifests (KV-020).
- A repeated source URL within one assertion made the commit fail; commit no longer retries
  constraint violations that cannot succeed.
- Concurrent first commits of identical new content failed with a database error instead of
  confirming the same assertion (KV-024).

### Removed

- Unused runtime dependencies `orjson` and `python-json-logger`.

### Added (initial implementation)

- Initial MCP and HTTP service with authenticated resumable assertion ingestion.
- PostgreSQL/pgvector persistence, full-text/vector hybrid retrieval, and embedding worker.
- Correction, conflict review, statistics, and preview/confirmation hard deletion.
- Structured redacted observability, health checks, rate/size limits, containers, Helm chart,
  backup job, operational documentation, tests, and Codex plugin skill.
- Digest-required Cloudflared Helm deployment for the hosted-client endpoint and an end-to-end
  backup and restore smoke test in CI.
- Community health files, structured issue and pull-request templates, support and release
  policies, and a signed tag-driven GHCR release workflow with SBOM and provenance attestations.
- Documentation clarifying that Cloudflare + LAN/WireGuard is the maintained homelab reference
  profile rather than a universal MCP connectivity requirement.

### Security

- Pepper-HMAC bearer token storage, per-tool scopes, secret-shaped input rejection, non-root
  read-only containers, fail-closed chart configuration, and private connectivity modes.
- Raised the minimum PyJWT version and refreshed locked transitive dependencies and container base
  images in response to fixed upstream vulnerabilities.
- Patched restic's Go dependency graph and fixed backup snapshots to restore to a stable path.
