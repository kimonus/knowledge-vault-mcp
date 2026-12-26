import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from knowledge_vault.domain.enums import ArtifactState, AssertionStatus
from knowledge_vault.domain.models import AssertionInput, CommitResult
from knowledge_vault.persistence.embedding_space import awaiting_rebuild
from knowledge_vault.persistence.tables import (
    ArtifactRow,
    AssertionArtifactRow,
    AssertionLinkRow,
    AssertionRow,
    AssertionUsageRow,
    ConfirmationTokenRow,
    ConflictRow,
    DeletionAuditRow,
    EmbeddingJobRow,
    HeartbeatRow,
    KnowledgeContextRow,
    SourceRow,
    TemporalEvidenceRow,
    TemporalRetirementRow,
    TopicAliasRow,
)
from knowledge_vault.services.errors import ConflictError, InvalidRequestError, NotFoundError
from knowledge_vault.services.ingestion import IngestionService


def _only_described_by(assertion_ids: list[UUID]) -> Any:
    """Artifacts linked to these assertions and to no other."""
    link = AssertionArtifactRow
    other = aliased(AssertionArtifactRow)
    return select(link.artifact_id).where(
        link.assertion_id.in_(assertion_ids),
        ~exists().where(
            other.artifact_id == link.artifact_id,
            other.assertion_id.notin_(assertion_ids),
        ),
    )


def _temporal_retirement_targets(assertion_ids: list[UUID]) -> Any:
    removed = aliased(TemporalEvidenceRow)
    target = aliased(TemporalEvidenceRow)
    return (
        select(target.evidence_key)
        .join(
            removed,
            (removed.payload["temporal"]["corrects_key"].as_string() == target.evidence_key)
            & (removed.identity_hash == target.identity_hash),
        )
        .where(
            removed.assertion_id.in_(assertion_ids),
            target.assertion_id.notin_(assertion_ids),
            removed.payload["temporal"]["mode"].as_string() == "correction",
            removed.payload["evidence_state"].as_string().in_(["reported", "verified"]),
            func.coalesce(removed.payload["status"].as_string(), "current") == "current",
            func.coalesce(removed.payload["confidence"].as_float(), 1.0) > 0,
            removed.payload["origin"]
            .as_string()
            .in_(["user", "joint", "external_source", "artifact"]),
        )
        .distinct()
    )


class AdministrationService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        ingestion: IngestionService,
        *,
        embedding_identity: str,
        usage_tracking_enabled: bool = True,
    ) -> None:
        self._sessions = sessions
        self._ingestion = ingestion
        self._embedding_identity = embedding_identity
        self._usage_tracking_enabled = usage_tracking_enabled

    async def correct(
        self,
        principal_id: str,
        idempotency_key: str,
        correction: AssertionInput,
    ) -> CommitResult:
        if not correction.supersedes_id and not (
            correction.temporal and correction.temporal.mode == "correction"
        ):
            raise InvalidRequestError(
                "a correction must identify supersedes_id or temporal.corrects_key"
            )
        payload = correction.model_dump(mode="json", exclude_unset=True)
        batch = await self._ingestion.begin(
            principal_id,
            idempotency_key,
            1,
            1,
            receipt_payload=payload,
            legacy_receipt_payload=correction.receipt_payload(),
        )
        try:
            await self._ingestion.append(principal_id, batch.id, 1, [payload])
        except ConflictError:
            # Prior/concurrent identical calls may have committed; begin checked the digest.
            return await self._ingestion.commit(principal_id, batch.id)
        return await self._ingestion.commit(principal_id, batch.id)

    async def list_conflicts(self, *, limit: int = 50) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise InvalidRequestError("limit must be between 1 and 100")
        async with self._sessions() as session:
            rows = list(
                (
                    await session.scalars(
                        select(ConflictRow)
                        .where(ConflictRow.resolved_at.is_(None))
                        .order_by(ConflictRow.created_at, ConflictRow.id)
                        .limit(limit)
                    )
                ).all()
            )
        return [
            {
                "id": str(row.id),
                "left_assertion_id": str(row.left_assertion_id),
                "right_assertion_id": str(row.right_assertion_id),
                "reason": row.reason,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]

    async def preview_forgetting(
        self, principal_id: str, assertion_ids: list[UUID]
    ) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(assertion_ids))
        if not unique_ids or len(unique_ids) > 100:
            raise InvalidRequestError("provide a bounded list of 1 through 100 assertion IDs")
        async with self._sessions.begin() as session:
            rows = (
                await session.execute(
                    select(AssertionRow.id, AssertionRow.supersedes_id).where(
                        AssertionRow.id.in_(unique_ids)
                    )
                )
            ).all()
            found = [row.id for row in rows]
            predecessor_ids = {
                row.supersedes_id for row in rows if row.supersedes_id is not None
            } - set(found)
            # Forgetting a correction does not bring the assertion it replaced back into the
            # default search view; report those so the caller can decide what to do with them.
            hidden_predecessors = list(
                (
                    await session.scalars(
                        select(AssertionRow.id).where(
                            AssertionRow.id.in_(predecessor_ids),
                            AssertionRow.status == AssertionStatus.SUPERSEDED,
                        )
                    )
                ).all()
            )
            artifact_count = (
                await session.scalar(
                    select(func.count()).select_from(
                        _only_described_by(found).distinct().subquery()
                    )
                )
                if found
                else 0
            )
            relationship_count = await session.scalar(
                select(func.count())
                .select_from(AssertionLinkRow)
                .where(
                    (AssertionLinkRow.source_id.in_(found))
                    | (AssertionLinkRow.target_id.in_(found))
                )
            )
            usage_count = await session.scalar(
                select(func.count())
                .select_from(AssertionUsageRow)
                .where(AssertionUsageRow.assertion_id.in_(found))
            )
            temporal_count = await session.scalar(
                select(func.count())
                .select_from(TemporalEvidenceRow)
                .where(TemporalEvidenceRow.assertion_id.in_(found))
            )
            retired_count = await session.scalar(
                select(func.count()).select_from(_temporal_retirement_targets(found).subquery())
            )
            context_ids = list(
                await session.scalars(
                    select(AssertionRow.context_id)
                    .where(AssertionRow.id.in_(found), AssertionRow.context_id.is_not(None))
                    .distinct()
                )
            )
            orphaned_contexts = [
                ident
                for ident in context_ids
                if not await session.scalar(
                    select(AssertionRow.id)
                    .where(AssertionRow.context_id == ident, AssertionRow.id.notin_(found))
                    .limit(1)
                )
            ]
            reopened = list(
                await session.scalars(
                    select(AssertionLinkRow.source_id)
                    .where(
                        AssertionLinkRow.kind == "resolves",
                        AssertionLinkRow.target_id.in_(found),
                        AssertionLinkRow.source_id.notin_(found),
                    )
                    .distinct()
                )
            )
            token = secrets.token_urlsafe(32)
            session.add(
                ConfirmationTokenRow(
                    token_hash=hashlib.sha256(token.encode()).digest(),
                    principal_id=principal_id,
                    assertion_ids=found,
                    expires_at=datetime.now(UTC) + timedelta(minutes=10),
                )
            )
        return {
            "matched_ids": [str(item) for item in found],
            "matched_count": len(found),
            "superseded_predecessor_ids": [str(item) for item in hidden_predecessors],
            "artifact_count": artifact_count or 0,
            "relationship_count": relationship_count or 0,
            "usage_record_count": usage_count or 0,
            "temporal_evidence_count": temporal_count or 0,
            "temporal_retirement_count": retired_count or 0,
            "orphaned_context_count": len(orphaned_contexts),
            "reopened_question_ids": [str(ident) for ident in reopened],
            "confirmation_token": token,
            "expires_in_seconds": 600,
            "warning": (
                "Confirmation permanently deletes assertion content, derived embeddings, and "
                "artifacts that no other assertion describes."
            ),
        }

    async def confirm_forgetting(self, principal_id: str, token: str) -> dict[str, Any]:
        token_hash = hashlib.sha256(token.encode()).digest()
        async with self._sessions.begin() as session:
            confirmation = await session.get(ConfirmationTokenRow, token_hash, with_for_update=True)
            if not confirmation or confirmation.principal_id != principal_id:
                raise NotFoundError("confirmation token was not found")
            now = datetime.now(UTC)
            if confirmation.used_at or confirmation.expires_at <= now:
                raise ConflictError("confirmation token is expired or already used")
            ids = confirmation.assertion_ids
            # Serialize with graph edits, so a linked answer cannot disappear during resolution.
            from knowledge_vault.services.maintenance import maintenance_lock

            await maintenance_lock(session, "assertion-links")
            context_ids = list(
                await session.scalars(
                    select(AssertionRow.context_id)
                    .where(AssertionRow.id.in_(ids), AssertionRow.context_id.is_not(None))
                    .distinct()
                )
            )
            reopened = select(AssertionLinkRow.source_id).where(
                AssertionLinkRow.kind == "resolves",
                AssertionLinkRow.target_id.in_(ids),
                AssertionLinkRow.source_id.notin_(ids),
            )
            # Reopen only if no retained answer remains; all related text stays absent from audit.
            retained = aliased(AssertionLinkRow)
            await session.execute(
                update(AssertionRow)
                .where(
                    AssertionRow.id.in_(reopened),
                    ~exists().where(
                        retained.source_id == AssertionRow.id,
                        retained.kind == "resolves",
                        retained.target_id.notin_(ids),
                    ),
                )
                .values(workflow_state="unresolved")
            )
            # Preserve unrelated corrections but remove their pointer to a forgotten predecessor.
            await session.execute(
                update(AssertionRow)
                .where(AssertionRow.supersedes_id.in_(ids))
                .values(supersedes_id=None)
            )
            # An artifact is kept only while an assertion describes it.
            artifact_ids = list((await session.scalars(_only_described_by(ids))).all())
            # Content-free metadata about retained claims, never the deleted correction or value.
            # Prevents deletion from reactivating knowledge that was explicitly invalidated.
            await session.execute(
                insert(TemporalRetirementRow)
                .from_select(["evidence_key"], _temporal_retirement_targets(ids))
                .on_conflict_do_nothing()
            )
            result = await session.execute(delete(AssertionRow).where(AssertionRow.id.in_(ids)))
            deleted_count = int(cast(CursorResult[Any], result).rowcount or 0)
            await session.execute(
                delete(KnowledgeContextRow).where(
                    KnowledgeContextRow.id.in_(context_ids),
                    ~exists().where(AssertionRow.context_id == KnowledgeContextRow.id),
                )
            )
            artifacts = await session.execute(
                delete(ArtifactRow).where(ArtifactRow.id.in_(artifact_ids))
            )
            deleted_artifacts = int(cast(CursorResult[Any], artifacts).rowcount or 0)
            confirmation.used_at = now
            correlation_id = secrets.token_hex(16)
            session.add(
                DeletionAuditRow(
                    principal_id=principal_id,
                    deleted_count=deleted_count,
                    correlation_id=UUID(correlation_id),
                )
            )
        return {
            "deleted_count": deleted_count,
            "deleted_artifact_count": deleted_artifacts,
            "correlation_id": correlation_id,
        }

    async def purge_confirmation_tokens(self) -> int:
        """Delete confirmation tokens that can no longer be used."""
        async with self._sessions.begin() as session:
            result = await session.execute(
                delete(ConfirmationTokenRow).where(
                    ConfirmationTokenRow.expires_at <= datetime.now(UTC)
                )
            )
        return int(cast(CursorResult[Any], result).rowcount or 0)

    async def statistics(self) -> dict[str, Any]:
        async with self._sessions() as session:
            total = await session.scalar(select(func.count()).select_from(AssertionRow))
            status_rows = (
                await session.execute(
                    select(AssertionRow.status, func.count()).group_by(AssertionRow.status)
                )
            ).all()
            kind_rows = (
                await session.execute(
                    select(AssertionRow.kind, func.count()).group_by(AssertionRow.kind)
                )
            ).all()
            evidence_rows = (
                await session.execute(
                    select(AssertionRow.evidence_state, func.count()).group_by(
                        AssertionRow.evidence_state
                    )
                )
            ).all()
            embedding_rows = (
                await session.execute(
                    select(AssertionRow.embedding_state, func.count()).group_by(
                        AssertionRow.embedding_state
                    )
                )
            ).all()
            job_rows = (
                await session.execute(
                    select(EmbeddingJobRow.state, func.count()).group_by(EmbeddingJobRow.state)
                )
            ).all()
            awaiting = await session.scalar(
                select(func.count())
                .select_from(AssertionRow)
                .where(awaiting_rebuild(self._embedding_identity))
            )
            conflicts = await session.scalar(
                select(func.count())
                .select_from(ConflictRow)
                .where(ConflictRow.resolved_at.is_(None))
            )
            artifacts = await session.scalar(
                select(func.count())
                .select_from(ArtifactRow)
                .where(ArtifactRow.state == ArtifactState.STORED)
            )
            artifact_bytes = await session.scalar(
                select(func.sum(ArtifactRow.size_bytes)).where(
                    ArtifactRow.state == ArtifactState.STORED
                )
            )
            oldest_pending = await session.scalar(
                select(
                    func.extract(
                        "epoch", func.clock_timestamp() - func.min(EmbeddingJobRow.created_at)
                    )
                ).where(
                    EmbeddingJobRow.state == "pending",
                    # Jobs of an earlier identity are never claimed and would age forever.
                    EmbeddingJobRow.model == self._embedding_identity,
                )
            )
            current_job_rows = (
                await session.execute(
                    select(EmbeddingJobRow.state, func.count())
                    .where(EmbeddingJobRow.model == self._embedding_identity)
                    .group_by(EmbeddingJobRow.state)
                )
            ).all()
            usage_totals = {}
            for label, column in (
                ("retrievals", AssertionUsageRow.retrieval_count),
                ("explicit_fetches", AssertionUsageRow.explicit_fetch_count),
                ("reported_uses", AssertionUsageRow.use_count),
            ):
                usage_totals[label] = int(await session.scalar(select(func.sum(column))) or 0)
            utilization_row = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(AssertionUsageRow.retrieval_count > 0),
                        func.count().filter(AssertionUsageRow.use_count > 0),
                    )
                    .select_from(AssertionRow)
                    .outerjoin(AssertionUsageRow, AssertionUsageRow.assertion_id == AssertionRow.id)
                )
            ).one()
            most_retrieved = (
                await session.execute(
                    select(
                        AssertionUsageRow.assertion_id,
                        AssertionUsageRow.retrieval_count,
                        AssertionUsageRow.last_retrieved_at,
                    )
                    .where(AssertionUsageRow.retrieval_count > 0)
                    .order_by(
                        AssertionUsageRow.retrieval_count.desc(), AssertionUsageRow.assertion_id
                    )
                    .limit(10)
                )
            ).all()
            most_used = (
                await session.execute(
                    select(
                        AssertionUsageRow.assertion_id,
                        AssertionUsageRow.use_count,
                        AssertionUsageRow.last_used_at,
                    )
                    .where(AssertionUsageRow.use_count > 0)
                    .order_by(AssertionUsageRow.use_count.desc(), AssertionUsageRow.assertion_id)
                    .limit(10)
                )
            ).all()
            quality_row = (
                await session.execute(
                    select(
                        func.count().filter(AssertionRow.observed_at.is_(None)),
                        func.count().filter(
                            ~exists().where(SourceRow.assertion_id == AssertionRow.id)
                        ),
                        func.count().filter(AssertionRow.valid_from.is_not(None)),
                        func.count().filter(AssertionRow.evidence_state == "verified"),
                        func.count().filter(func.jsonb_array_length(AssertionRow.provenance) > 0),
                        func.count().filter(
                            (AssertionRow.kind == "open_question")
                            & (AssertionRow.workflow_state == "unresolved")
                        ),
                        func.count().filter(AssertionRow.supersedes_id.is_not(None)),
                    ).select_from(AssertionRow)
                )
            ).one()
            maintenance_totals = {
                "contexts": int(
                    await session.scalar(select(func.count()).select_from(KnowledgeContextRow)) or 0
                ),
                "topic_aliases": int(
                    await session.scalar(select(func.count()).select_from(TopicAliasRow)) or 0
                ),
                "review_due": int(
                    await session.scalar(
                        select(func.count())
                        .select_from(AssertionRow)
                        .where(AssertionRow.review_after <= func.now())
                    )
                    or 0
                ),
            }
            heartbeat_rows = (
                await session.execute(
                    select(
                        HeartbeatRow.name,
                        # A concurrent heartbeat can commit after this statistics
                        # transaction began; its age needs the current clock.
                        func.extract("epoch", func.clock_timestamp() - HeartbeatRow.succeeded_at),
                    )
                )
            ).all()
        heartbeat_ages = {name: float(seconds) for name, seconds in heartbeat_rows}
        return {
            "assertions_total": total or 0,
            "by_status": {str(key): count for key, count in status_rows},
            "by_kind": {str(key): count for key, count in kind_rows},
            "by_evidence_state": {str(key): count for key, count in evidence_rows},
            "by_embedding_state": {str(key): count for key, count in embedding_rows},
            "embedding_jobs": {str(key): count for key, count in job_rows},
            "current_embedding_jobs": {str(key): count for key, count in current_job_rows},
            "embeddings_awaiting_rebuild": awaiting or 0,
            "unresolved_conflicts": conflicts or 0,
            "artifacts_total": artifacts or 0,
            "artifact_bytes": int(artifact_bytes or 0),
            "usage_totals": usage_totals,
            "utilization": {
                "retrieved_assertions": utilization_row[1],
                "never_observed_retrieved_assertions": utilization_row[0] - utilization_row[1],
                "reported_used_assertions": utilization_row[2],
            },
            "utilization_percentages": {
                "observed_retrieved": (
                    100.0 * utilization_row[1] / utilization_row[0] if utilization_row[0] else None
                ),
                "never_observed_retrieved": (
                    100.0 * (utilization_row[0] - utilization_row[1]) / utilization_row[0]
                    if utilization_row[0]
                    else None
                ),
            },
            "automatic_retrieval_tracking_enabled": self._usage_tracking_enabled,
            "reported_use_coverage": "unknown",
            "most_retrieved": [
                {"assertion_id": str(row[0]), "count": row[1], "last_retrieved_at": row[2]}
                for row in most_retrieved
            ],
            "most_used": [
                {"assertion_id": str(row[0]), "count": row[1], "last_used_at": row[2]}
                for row in most_used
            ],
            "quality": {
                "missing_observation_date": quality_row[0],
                "without_sources": quality_row[1],
                "with_valid_from": quality_row[2],
                "verified": quality_row[3],
                "with_provenance": quality_row[4],
                "explicitly_unresolved_questions": quality_row[5],
                "assertions_with_supersedes_reference": quality_row[6],
            },
            "maintenance_totals": maintenance_totals,
            "operations": {
                "worker_heartbeat_age_seconds": heartbeat_ages.get("worker"),
                "backup_heartbeat_age_seconds": heartbeat_ages.get("backup"),
                "oldest_pending_embedding_age_seconds": (
                    max(0.0, float(oldest_pending)) if oldest_pending is not None else None
                ),
            },
        }
