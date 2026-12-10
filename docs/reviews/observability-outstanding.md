# Observability implementation: outstanding work

The authenticated MCP and HTTP interfaces provide the initial presentation. The following
limitations remain after this implementation:

- **P1 — Security coverage:** the aggregate journal captures selected authentication, rejection,
  secret-policy and administrative signals, but not every protocol error, unknown MCP tool,
  credential lifecycle event or immediate backup-check failure. Missing signals limit incident
  detection. Add fixed classifications at the relevant adapter and backup boundaries without
  retaining payloads; the current counters remain best effort rather than a complete audit.
- **P1 — Dashboard presentation:** the existing dashboard credential is restricted to the
  inspection API, so this change exposes statistics through authenticated MCP and HTTP instead of
  silently expanding that credential. Add an explicitly configured read-only presentation with
  separate administrator authorization for security details.
- **P2 — Attribution and history:** configured aliases expose MCP and authenticated HTTP activity
  and lower-bound active-client counts. Dedicated inspection clients remain excluded and pageable
  hourly buckets are absent. An opt-in inspection-safe design and bounded hourly pagination would
  improve analysis; daily trends are available for up to 90 days.
- **P2 — Outcome detail:** assertion and artifact outcomes use retry-safe receipts, but the
  aggregates do not isolate every correction from other supersessions. Add a content-free
  correction outcome if operators need a separate trend.

Further enhancements after the required work include richer quality breakdowns, precise
time-window unique retrievals where storage cost is justified, and optional ingress-provided
country or ASN signals. These add analytical detail and are deferred to avoid collecting private
network information or introducing unbounded per-request history.

On 2026-12-10 the existing synthetic `scripts/ci/benchmark_usage.py` ran against disposable
PostgreSQL with 2,000 assertions, 200 reads per mode and concurrency 10. Its p95 was 81.79 ms
with per-assertion usage accounting disabled and 112.61 ms enabled, a 30.82 ms difference.
This measures the existing retrieval accounting path on this host; it does not measure the new
MCP dispatch, security or ingestion aggregates, and is not a production performance guarantee.

A separate local synthetic run of `scripts/ci/benchmark_observability.py` measured 50 sequential
MCP-accounting hooks with no configured client alias. All 50 writes were recorded. The no-op
baseline had p50 0.003 ms and p95 0.005 ms; the database hook had p50 2.274 ms and p95 3.152 ms.
This isolates one hook on a disposable local database; it excludes authentication, a named-client
write, request processing, concurrency, network latency and production load.
