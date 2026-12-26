from dataclasses import dataclass
from typing import Any

from knowledge_vault.auth.cloudflare import CloudflareAccessAuthenticator
from knowledge_vault.auth.rate_limit import RateLimitGuard
from knowledge_vault.auth.tokens import TokenAuthenticator
from knowledge_vault.config import Settings
from knowledge_vault.embeddings.base import EmbeddingProvider
from knowledge_vault.embeddings.providers import SentenceTransformerProvider
from knowledge_vault.persistence.database import Database
from knowledge_vault.services.administration import AdministrationService
from knowledge_vault.services.analytics import AnalyticsService, client_families, client_names
from knowledge_vault.services.artifacts import ArtifactService
from knowledge_vault.services.ingestion import IngestionService
from knowledge_vault.services.inspection import InspectionService
from knowledge_vault.services.maintenance import MaintenanceService, UsageService
from knowledge_vault.services.operations import OperationsService
from knowledge_vault.services.search import SearchService
from knowledge_vault.services.temporal import TemporalService


@dataclass(slots=True)
class Container:
    settings: Settings
    database: Database
    authenticator: TokenAuthenticator
    cloudflare_authenticator: CloudflareAccessAuthenticator | None
    rate_limits: RateLimitGuard
    ingestion: IngestionService
    search: SearchService
    administration: AdministrationService
    artifacts: ArtifactService
    operations: OperationsService
    embedder: EmbeddingProvider | None
    maintenance: MaintenanceService
    usage: UsageService
    temporal: TemporalService
    inspection: InspectionService
    analytics: AnalyticsService
    tracer: Any | None = None


def build_container(
    settings: Settings, *, embedder: EmbeddingProvider | None = None, tracer: Any | None = None
) -> Container:
    database = Database(settings.database_url)
    authenticator = TokenAuthenticator.from_json(settings.bootstrap_tokens, settings.token_pepper)
    cloudflare_authenticator = None
    if settings.cloudflare_access_enabled:
        cloudflare_authenticator = CloudflareAccessAuthenticator(
            issuer_url=settings.cloudflare_access_issuer_url,
            audience=settings.cloudflare_access_audience,
            allowed_emails=settings.cloudflare_access_email_set,
            scopes=settings.cloudflare_access_scope_set,
        )
    effective_embedder = embedder
    if effective_embedder is None and settings.embeddings_enabled:
        effective_embedder = SentenceTransformerProvider(
            settings.embedding_model,
            settings.embedding_dimensions,
            allow_download=settings.embedding_allow_download,
            manifest_path=settings.embedding_manifest_path,
            manifest_sha256=settings.embedding_manifest_sha256,
        )
    analytics = AnalyticsService(
        database.sessions,
        client_families(settings.analytics_client_families),
        client_names(settings.analytics_client_names),
        write_timeout_seconds=settings.analytics_write_timeout_seconds,
    )
    ingestion = IngestionService(database.sessions, settings, analytics)
    search = SearchService(database.sessions, settings, effective_embedder)
    administration = AdministrationService(
        database.sessions,
        ingestion,
        embedding_identity=settings.embedding_identity,
        usage_tracking_enabled=settings.usage_tracking_enabled,
    )
    operations = OperationsService(database.sessions)
    return Container(
        settings=settings,
        database=database,
        authenticator=authenticator,
        cloudflare_authenticator=cloudflare_authenticator,
        rate_limits=RateLimitGuard(settings),
        ingestion=ingestion,
        search=search,
        administration=administration,
        artifacts=ArtifactService(database.sessions, settings, analytics),
        operations=operations,
        embedder=effective_embedder,
        maintenance=MaintenanceService(database.sessions),
        usage=UsageService(database.sessions),
        temporal=TemporalService(database.sessions),
        inspection=InspectionService(database.read_sessions, settings, effective_embedder),
        analytics=analytics,
        tracer=tracer,
    )
