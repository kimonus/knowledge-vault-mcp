# Monitoring without a monitoring stack

## MCP activity and utilization

`get_knowledge_statistics` and `/api/v1/statistics` report lifetime assertion utilization and
quality counts. A retrieval is not evidence that an assertion was used; reported usage is
explicit and coverage depends on clients. Missing observation dates and sources are metadata
indicators, not proof of incorrect knowledge.
`automatic_retrieval_tracking_enabled` states the current setting, while
`never_observed_retrieved_assertions` counts records without a tracked retrieval; it cannot prove
that no retrieval occurred during disabled tracking or accounting failures. Explicit-use reporting
coverage is unknown even when its count is zero.

MCP tool dispatches are counted in UTC hourly PostgreSQL buckets. Configure
`KNOWLEDGE_VAULT_ANALYTICS_CLIENT_FAMILIES` as a JSON object mapping authenticated principal IDs
to one of `chatgpt`, `codex`, `copilot`, `dashboard`, `automation`, `other`, or `unknown`.
Unmapped principals are `unknown`; no client header or user agent is consulted. Shared
credentials cannot distinguish their users. Use separately provisioned principal records to
distinguish devices; this mapping does not change permissions.

Optionally set `KNOWLEDGE_VAULT_ANALYTICS_CLIENT_NAMES` to a JSON object mapping principal IDs
to unique operator-chosen aliases (1–48 ASCII letters, digits, underscores or hyphens). Only
these aliases are stored; omit secrets and personal information. The 24-hour client table and
last activity describe authenticated MCP tool dispatches and ordinary HTTP API calls, not all
authenticated connections. Dedicated read-only inspection requests are excluded.
Unmapped principals are omitted, so active-client counts are a lower bound. Reusing an alias for
a different principal combines its historical activity; shared credentials cannot distinguish
the clients behind them.

The `activity` field reports best-effort MCP tool dispatches and authenticated ordinary HTTP API
requests, including rejected and failed calls.
It breaks down the current and previous 23 UTC hours by family and operation and includes totals
for 24-hour, 7-day, 30-day and 90-day UTC-hour windows. Longer windows may be incomplete because
of retention, deployment time or accounting failure. It excludes anonymous requests, dedicated
inspection traffic, pre-upgrade history, disconnected clients and calls lost when accounting fails.
MCP dispatch totals and HTTP request totals are reported separately. Empty counts do not prove
zero activity. `schema_installed_at` is the migration time: periods before it have no aggregate
instrumentation, while later periods still have unknown completeness. It is not proof that the
application was running continuously. A null value means the summary was unavailable. The default 90-day retention is
configurable with `KNOWLEDGE_VAULT_ANALYTICS_RETENTION_DAYS` (1–365); the worker purges old
buckets in batches of at most 10,000 rows per table per maintenance pass. A backlog can persist
past its configured age while cleanup catches up. Database backups can retain expired aggregates
until the backups themselves expire.
No assertion content, raw query, IP address, or principal identifier is stored in these buckets.
The `knowledge_vault_usage_events_total{outcome="analytics_failure"}` counter signals failed
accounting. To bound load, each process admits at most 100 accounting attempts per second with
at most eight concurrent writes; excess increments `outcome="analytics_dropped"`. The aggregate
usage table is separate from the restricted security counters below.
Each accounting write has a one-second deadline, configurable with
`KNOWLEDGE_VAULT_ANALYTICS_WRITE_TIMEOUT_SECONDS` from 0.05 to 5 seconds. Expiry records an
accounting failure and the application continues; increasing it can reduce dropped events on a
slow database but can add latency to the triggering operation.

The operation breakdown distinguishes initial `search_knowledge` calls from
`search_knowledge_page` continuation calls. The read/write/maintenance groups exclude sensitive
administrative operations and summarize at most the 100 most active operation names. Each tool
dispatch is a call, including an idempotent retry; committed assertion outcomes are deduplicated
separately by batch.
`get_usage_trends(days)` and `GET /api/v1/analytics/trends?days=...` expose at most 90 days of
UTC daily MCP, authenticated HTTP and committed-ingestion buckets. Missing days or null counts are unknown, not
confirmed zero activity; even present buckets can be incomplete when accounting drops events.

Committed ingestion outcomes are aggregated by UTC hour for the activity windows. A short-lived
receipt keyed by the opaque batch ID prevents retries from double-counting; if accounting fails,
a later replay may recover the counts. Receipts and buckets expire with analytics retention, and
old replays cannot recreate expired counts. Stored and duplicate artifact uploads use separate
opaque receipts and the same retention; artifact names, text and content hashes are not included.
A commit may succeed even when accounting is unavailable, so counts remain best effort.
Pre-instrumentation operations are not included.

## Security signals

`get_security_summary` and `GET /api/v1/security/summary` require `knowledge:admin`. Their `days`
parameter accepts 1–30 days and returns counts and bounded UTC daily aggregates. A configured
retention shorter than the requested window, or dropped events, makes that window incomplete.
They expose content-free hourly counts for HTTP 401, 403, 413 and 429 responses seen by the
observability middleware, selected invalid Host and Origin rejections, MCP tool scope denials,
and attempts and successful calls to selected sensitive MCP and HTTP operations. The
`authenticated` count records successful HTTP authentication and MCP token verification calls;
it is not a count of sessions or unique clients. HTTP missing/invalid bearer credentials and
invalid MCP token verifications have separate categories when observable. A single request can
produce multiple signals, so category counts must not be added as independent requests. A
successful sensitive call includes a deletion preview and does not by
itself mean deletion occurred; separate deletion attempt and success counters cover confirmation
calls. These are signals, not evidence of compromise, and do not cover every authentication or
administrative boundary.
`secret_rejection` counts recognized secret-policy rejections in committed flushes only; rejected
items in abandoned or uncommitted batches are not covered. Secret values are never stored in the
aggregate.
They contain no identities, addresses, request text, or knowledge content. The journal is not
tamper-proof. By default the worker retains these aggregates for 30 days; configure
`KNOWLEDGE_VAULT_SECURITY_RETENTION_DAYS` between 1 and 90. Backups have independent retention.
Accounting is bounded and best effort: `knowledge_vault_usage_events_total` outcomes
`security_failure` and `security_dropped` indicate missing events, and completeness is unknown
even when no failures are visible. A security summary failure returns an error, not zero counts.

No IP addresses, forwarding-header-derived locations, geolocation or ASN are collected by these
aggregates. Country and ASN are not currently available. Cloud-hosted clients, VPNs, proxies and
NAT often expose infrastructure egress locations rather than a person's physical location.

Optionally set `KNOWLEDGE_VAULT_WATCHDOG_MCP_CALLS_24H_THRESHOLD` to a positive dispatch count
to alert on high MCP volume; zero disables this check. The watchdog also reports an unavailable
activity summary when the threshold is enabled and uses its existing notification deduplication
and recovery behavior. Treat the alert as a prompt to investigate, not proof of compromise. A
dropped or failed accounting operation can make this best-effort threshold undercount activity.
`KNOWLEDGE_VAULT_WATCHDOG_RETRIEVAL_CALLS_24H_THRESHOLD` and
`KNOWLEDGE_VAULT_WATCHDOG_INGESTION_ITEMS_24H_THRESHOLD` independently alert on MCP retrieval
dispatches and committed assertion outcomes. Both default to zero (disabled). Retrieval includes
page requests; ingestion counts inserted, confirmed, enriched and rejected items once each.
`KNOWLEDGE_VAULT_WATCHDOG_SERVER_ERRORS_24H_THRESHOLD` similarly alerts on recorded HTTP 5xx
and unexpected MCP tool errors. Unauthenticated HTTP errors and dropped accounting are not included.
`KNOWLEDGE_VAULT_WATCHDOG_SECURITY_DENIALS_24H_THRESHOLD` similarly enables a threshold for
the combined recorded HTTP 401, 403 and 429 responses and MCP tool scope denials.
Investigate unexpected denials by checking trusted ingress and authentication configuration,
then rotate affected credentials manually if warranted. The watchdog never revokes credentials.
Set `KNOWLEDGE_VAULT_WATCHDOG_ALERT_DELETIONS=true` to notify when a successful deletion
confirmation appears in the recent aggregate. Alerts persist for the aggregation window and
remain best effort; they do not contain deleted content or identifiers.
`KNOWLEDGE_VAULT_WATCHDOG_SECRET_REJECTIONS_24H_THRESHOLD` optionally alerts on recognized
secret-policy rejections in committed flushes; it is disabled at zero and shares the coverage
limits of the corresponding security signal.

If Prometheus is already available, an operator can add these optional alert expressions to
their existing alert rules. They are not required for normal application operation:

```yaml
groups:
  - name: knowledge-vault-observability
    rules:
      - alert: KnowledgeVaultTelemetryLoss
        expr: sum(increase(knowledge_vault_usage_events_total{outcome=~"analytics_failure|analytics_dropped|security_failure|security_dropped"}[10m])) > 0
        labels:
          severity: warning
        annotations:
          summary: Knowledge Vault telemetry was lost or dropped
      - alert: KnowledgeVaultServerErrors
        expr: sum(increase(knowledge_vault_http_requests_total{status=~"5.."}[10m])) >= 10
        labels:
          severity: warning
        annotations:
          summary: Knowledge Vault returned repeated server errors
```

Tune windows and thresholds for the deployment. These expressions contain no query, assertion,
credential or client identifier. Use the existing watchdog for environments without Prometheus.

HTTP instrumentation exposes `knowledge_vault_http_requests_in_progress`,
`knowledge_vault_http_body_bytes`, and `knowledge_vault_http_interruptions_total`. Body sizes
represent bytes consumed or emitted by the application, not advertised content lengths.
`knowledge_vault_search_requests_total` distinguishes completed first pages from continuation
pages, and `knowledge_vault_search_results` records page sizes. These counters do not measure
search relevance. Histograms support percentile estimates in Prometheus.
`knowledge_vault_database_size_bytes` reports PostgreSQL database size when
`knowledge_vault_database_size_available` is 1; a zero availability flag means the displayed
size may be stale. Statistics include stored artifact bytes and the age of the oldest pending
embedding job; a null job age means no pending job was observed. The corresponding Prometheus
oldest-pending gauge has separate `available` and `present` gauges to distinguish scrape failure
from an empty queue.

For [standalone Docker](docker-standalone.md), authenticated MCP/HTTP statistics expose the same
worker and backup heartbeats. The maintenance worker runs in lexical and full profiles; the
managed backup records success only after repository verification. Run backups from an operator
timer and alert on a nonzero exit or stale heartbeat. Metrics stay unpublished. `docker.py verify`
checks authenticated TLS and automatic restart counts, but does not establish backup freshness
or recovery by itself. The Kubernetes watchdog deployment remains independent.

Core inspection uses existing HTTP/read-rate/search/temporal metrics with fixed route labels
under `/api/v1/read`; identifiers, source URLs, query text and cursor values are not metric labels.
Inspection does not write usage counters or introduce a background duty/heartbeat. A future BFF
will have its own availability boundary; no dashboard is deployed by core inspection support.

Temporal resolution exposes `knowledge_vault_temporal_resolutions_total` with fixed outcomes
resolved/ambiguous/conflict/unknown/overflow. These count lookups, not unique conflicting properties.
Inspect reasons through authenticated resolution and use temporal diagnostics for metadata
coverage. Overflow returns no partial winner. No asynchronous projection or new duty needs a
watchdog heartbeat. See [temporal limits](../temporal-knowledge.md).

Search exports `knowledge_vault_search_candidate_count{source}` histograms for `strict`,
`question`, `vector`, and `overlap` candidates. These fixed labels contain no query or assertion
text. A high `question` count means plain questions needed the conjunctive fallback; it does not
measure relevance. Compare with the redacted quality benchmark before changing ranking.

Knowledge Vault exposes Prometheus metrics, but a single-node personal deployment often has no
Prometheus or Alertmanager. The watchdog covers the failures that matter there: it makes them
visible in the cluster and can notify you.

## What is watched

Background duties record a heartbeat in the database when they succeed:

| Heartbeat | Written by | Reported as a problem when |
|---|---|---|
| `worker` | the worker, after each maintenance pass (every five minutes by default) | older than `watchdog.workerMaxAgeSeconds` (15 minutes) or missing |
| `backup` | a scheduled (not pre-upgrade) backup job, after a snapshot is written, retention is applied, and `restic check` passes | `backup.enabled` and older than `watchdog.backupMaxAgeSeconds` (36 hours) or missing |

A maintenance pass runs every cleanup step even when one of them fails, and records the `worker`
heartbeat only when all of them succeeded. A failing step is logged as `maintenance_step_failed`
with a fixed `operation` name, the pass is attempted again within a minute, and embedding goes on
meanwhile. A stale `worker` heartbeat therefore means a stopped worker or a cleanup that keeps
failing; the log tells which.

Each step, and the heartbeat write itself, is cancelled after 60 seconds and counts as failed with
error type `TimeoutError`; analytics cleanup keeps its own shorter limit. If the database does not
answer the cancellation either, the wait is abandoned 10 seconds later. A step that times out on
every pass is waiting on a lock or has more to delete than it can finish: nothing it did is kept.
Embedding waits while a step runs.

The watchdog also reports embedding jobs in the `dead` state and assertions that await an
embedding rebuild.

Heartbeat ages are returned by `get_knowledge_statistics` and `/api/v1/statistics` under
`operations`, and exported as `knowledge_vault_heartbeat_age_seconds{name}` on the API's
`/metrics`. They contain no assertion content.

## Enable the watchdog

```yaml
watchdog:
  enabled: true
```

A CronJob runs `knowledge-vault-watchdog` every fifteen minutes. A run that finds a problem
fails, so `kubectl -n knowledge-vault get jobs` shows it even with no notification configured:

```bash
kubectl -n knowledge-vault get cronjob,jobs
kubectl -n knowledge-vault logs job/NAME_OF_FAILED_JOB
```

The log line `watchdog_evaluated` lists the problem codes: `worker_stale`, `backup_stale`,
`embedding_jobs_dead`, `embeddings_awaiting_rebuild`.

A container's log is gone once the node restarts or removes the container, while the failed Job
stays. The end of a failed run's log is also kept in the Pod status:

```bash
kubectl -n knowledge-vault get pods -l app.kubernetes.io/component=watchdog \
  -o custom-columns='POD:.metadata.name,MESSAGE:.status.containerStatuses[0].state.terminated.message'
```

A run that has no `watchdog_evaluated` line failed before it checked anything, usually because
the database was unreachable. A run more than two minutes late, such as one missed while the
cluster was down, is skipped rather than started while the node is still booting.

## Notifications

Put the notification URL in a Secret—it usually embeds a token—and reference it:

```bash
read -rs WEBHOOK_URL
kubectl -n knowledge-vault create secret generic knowledge-vault-alerts \
  --from-literal=url="$WEBHOOK_URL"
unset WEBHOOK_URL
```

```yaml
watchdog:
  enabled: true
  webhook:
    existingSecret: knowledge-vault-alerts
    format: json   # or: text
```

- `json` posts `{"title": …, "message": …, "problems": [codes]}`; this suits Home Assistant
  webhooks and generic automation endpoints.
- `text` posts the message as the body with a `Title` header; this suits ntfy topics.

A notification is sent when the set of problems changes, again when everything recovers, and as a
reminder once a day while a problem persists. A delivery that fails is retried on the next run.
Messages state which duty is late and never contain assertion content.

The watchdog's NetworkPolicy allows egress on TCP 443 through `networkPolicy.watchdogEgress`;
adjust it for an in-cluster or plain-HTTP target.

## Responding

- `worker_stale`: check the worker Pod and its logs; a `worker_iteration_failed` event names the
  exception type. The API keeps serving and search falls back to text.
- `backup_stale`: inspect the last backup Job. For a host-path repository, the usual cause is an
  unmounted drive: the Pod then fails to start with a missing-directory event.
- `embedding_jobs_dead`: fix the cause (see [troubleshooting.md](troubleshooting.md)), then
  requeue with `knowledge-vault-reembed`.
- `embeddings_awaiting_rebuild`: the embedding model or inference contract changed, or a replica of
  an older release wrote records. Follow
  [the upgrade steps](embeddings.md#upgrade-to-the-tokenizer-jsonv1-identity).
# Usage telemetry (0.5.0)

knowledge_vault_usage_events_total{outcome="failed"} counts optional accounting failures. Reads
continue with usage.available=false; those zero counters are not authoritative. Inspect database
lock pressure before retrying. Disable normal accounting via config.usageTrackingEnabled if needed.
Worker maintenance purges expired retry/audit records before recording its existing heartbeat.

## Dashboard dependency health

Explorer/Portal show safe degraded-service and rate-limit states with manual retry. Auth
expiry discards private views. No knowledge, search text or credentials enter browser telemetry;
no frontend telemetry service is installed. Browser availability remains separate from core.

The separate [BFF](dashboard.md) has process liveness and authenticated protocol-capability
readiness probes. Disabled/incompatible/unavailable-core readiness is 503/502/504; these statuses
disclose no credentials or payload. Core readiness never depends on the BFF. No new background
duty or heartbeat exists. Use the shipped entrypoint to disable access/URL logs; do not enable
request headers, bodies or query-string logging. The conditional Deployment uses internal
startup/liveness/readiness probes; public ingress routes only `/dashboard`. Monitor dashboard
availability/restart counts independently of core. After browser verification, read safe API/BFF
logs and compare core Pod UIDs/restarts before and after enablement, upgrade, rollback and removal.
Readiness/rollout status alone does not prove authenticated ingress/browser operation.
Uncached readiness dependency checks are limited separately to 60/minute; cache hits keep their
known health result without consuming admission. Exhausted dependency admission returns 429. Dependency
success/failure is cached for five seconds, and only one check can run with a two-second deadline.
A concurrent check returns 503 promptly. These short bounded probes cannot occupy all browser
upstream slots. Liveness remains dependency-free; keep probe paths internal at ingress/tunnel.

### Backup stage diagnostics

Backup logs identify the configuration, scratch, dump, snapshot, retention, verification and
heartbeat stages. A fatal failure reports the stage and exit code; a heartbeat write failure is
reported as a warning without invalidating the verified snapshot. Kubernetes retains a tail of
container logs on failure via `FallbackToLogsOnError`. Inspect these logs only through authorized
operator access; database and repository client diagnostics may contain sensitive details.

### Assertion rejection diagnostics

`knowledge_vault_assertion_rejections_total{stage,reason}` counts preflight, fresh append and fresh commit
rejections separately. Do not sum stages: the same rejection may appear at several stages. `assertions_rejected` warnings contain a server batch ID, indexes, fixed reason codes and
safe schema fields (first 20 per event), never assertion content or validation messages. `tool_rejected` warnings
record MCP-level rejection independently of HTTP status. DEBUG adds application staging summaries and tool completion timings; third-party logging remains
at INFO or stricter to avoid SDK payload dumps. INFO is
the normal production level. HTTP activity analytics count authenticated application HTTP API
operations, not health probes or MCP transport requests. Unknown client family indicates an
unconfigured operator principal mapping, not failed authentication.
