from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter(
    "knowledge_vault_http_requests_total", "HTTP requests", ("method", "route", "status")
)
HTTP_LATENCY = Histogram(
    "knowledge_vault_http_request_duration_seconds", "HTTP latency", ("method", "route")
)
HTTP_IN_PROGRESS = Gauge("knowledge_vault_http_requests_in_progress", "HTTP requests in progress")
HTTP_BODY_BYTES = Histogram(
    "knowledge_vault_http_body_bytes",
    "Observed HTTP body bytes",
    ("direction",),
    buckets=(0, 100, 1000, 10000, 100000, 1000000, 10000000, float("inf")),
)
HTTP_INTERRUPTS = Counter(
    "knowledge_vault_http_interruptions_total", "Interrupted HTTP requests", ("reason",)
)
TOOL_CALLS = Counter("knowledge_vault_mcp_tool_calls_total", "MCP tool calls", ("tool", "outcome"))
BATCH_TRANSITIONS = Counter(
    "knowledge_vault_batch_transitions_total", "Batch state transitions", ("state",)
)
ASSERTION_OUTCOMES = Counter(
    "knowledge_vault_assertion_outcomes_total", "Assertion ingestion outcomes", ("outcome",)
)
ASSERTION_REJECTIONS = Counter(
    "knowledge_vault_assertion_rejections_total",
    "Assertion rejections by stage and bounded reason; committed and appended are separate",
    ("stage", "reason"),
)
ARTIFACT_OUTCOMES = Counter(
    "knowledge_vault_artifact_outcomes_total", "Artifact upload outcomes", ("outcome",)
)
SEARCH_LATENCY = Histogram(
    "knowledge_vault_search_duration_seconds", "Knowledge search latency", ("mode",)
)
SEARCH_REQUESTS = Counter(
    "knowledge_vault_search_requests_total",
    "Completed searches and page requests",
    ("request", "mode", "degraded", "empty"),
)
SEARCH_RESULTS = Histogram(
    "knowledge_vault_search_results",
    "Returned results per search page",
    buckets=(0, 1, 2, 5, 10, 20, 50, 100, float("inf")),
)
SEARCH_CANDIDATES = Histogram(
    "knowledge_vault_search_candidate_count",
    "Search candidates by fixed retrieval stage; no query or assertion labels",
    ("source",),
    buckets=(0, 1, 2, 5, 10, 20, 50, 100, 250, float("inf")),
)
EMBEDDING_QUEUE = Gauge(
    "knowledge_vault_embedding_queue_depth", "Embedding jobs by state", ("state",)
)
EMBEDDING_OLDEST_PENDING = Gauge(
    "knowledge_vault_embedding_oldest_pending_seconds", "Age of oldest pending embedding job"
)
EMBEDDING_OLDEST_PENDING_AVAILABLE = Gauge(
    "knowledge_vault_embedding_oldest_pending_available",
    "Whether the latest oldest-pending embedding age scrape succeeded",
)
EMBEDDING_OLDEST_PENDING_PRESENT = Gauge(
    "knowledge_vault_embedding_oldest_pending_present", "Whether a pending embedding job exists"
)
EMBEDDING_OUTCOMES = Counter(
    "knowledge_vault_embedding_jobs_total", "Embedding job outcomes", ("outcome",)
)
HEARTBEAT_AGE = Gauge(
    "knowledge_vault_heartbeat_age_seconds",
    "Seconds since a background duty last succeeded",
    ("name",),
)
DB_POOL = Gauge(
    "knowledge_vault_database_pool_connections", "Database pool connections", ("state",)
)
DB_SIZE = Gauge("knowledge_vault_database_size_bytes", "Size of the current PostgreSQL database")
DB_SIZE_AVAILABLE = Gauge(
    "knowledge_vault_database_size_available", "Whether the latest database size scrape succeeded"
)
USAGE_EVENTS = Counter("knowledge_vault_usage_events", "Usage accounting failures", ["outcome"])
TEMPORAL_RESOLUTIONS = Counter(
    "knowledge_vault_temporal_resolutions_total", "Temporal resolution outcomes", ["outcome"]
)
