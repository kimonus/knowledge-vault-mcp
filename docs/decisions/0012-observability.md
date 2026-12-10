# 0012: Content-free observability aggregates

Status: accepted for this implementation.

Runtime metrics remain in Prometheus; the application does not depend on a monitoring stack.
PostgreSQL holds bounded UTC-hour counters for MCP and authenticated HTTP activity, committed
ingestion outcomes, and selected security signals.
The worker purges those tables independently of assertions, with default 90- and 30-day
retention. Backups have their own retention. Client family comes only from operator-configured
authenticated principal mappings. No principal ID, IP address, query, payload or assertion
content is stored in either table.

Accounting is bounded and best effort so a database fault or excess traffic cannot block normal
operations indefinitely. Counts may be incomplete, including before installation or after a
failure; API responses state that completeness is unknown. A metric records dropped and failed
accounting. Security summaries require the existing admin scope and do not claim tamper
resistance. Existing watchdog notifications can use optional deterministic thresholds.

The authenticated MCP and HTTP interfaces expose the initial presentation. Security classification
and alerting are deliberately limited to the documented signals; the optional dashboard has not
been given broader authority. See the [outstanding work](../reviews/observability-outstanding.md)
for the practical limits and follow-ups. Raw network data and geolocation remain excluded.
