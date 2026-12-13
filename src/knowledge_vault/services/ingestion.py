import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID

import structlog
from pydantic import ValidationError
from sqlalchemy import CursorResult, delete, func, or_, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from knowledge_vault.config import Settings
from knowledge_vault.domain.enums import (
    ArtifactState,
    AssertionStatus,
    BatchState,
    EmbeddingState,
)
from knowledge_vault.domain.models import (
    AssertionInput,
    CommitCounts,
    CommitItem,
    CommitResult,
    RejectedItem,
)
from knowledge_vault.observability.metrics import (
    ASSERTION_OUTCOMES,
    ASSERTION_REJECTIONS,
    BATCH_TRANSITIONS,
)
from knowledge_vault.persistence.tables import (
    ArtifactRow,
    AssertionArtifactRow,
    AssertionRow,
    ConflictRow,
    EmbeddingJobRow,
    FlushBatchRow,
    FlushPartRow,
    SourceRow,
    TemporalEvidenceRow,
)
from knowledge_vault.services.analytics import AnalyticsService
from knowledge_vault.services.conflicts import looks_contradictory, polarity_key
from knowledge_vault.services.errors import (
    BatchIncompleteError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)

# A concurrent commit can insert the same normalized content first. Rerunning the transaction
# then confirms that row instead, so a small bounded number of attempts always converges.
_COMMIT_ATTEMPTS = 4
_CONTENT_HASH_CONSTRAINT = "assertions_content_hash_key"
_BATCH_IDEMPOTENCY_CONSTRAINT = "uq_batch_idempotency"
_MAX_CONFLICT_CANDIDATES = 200


def violates(error: IntegrityError, constraint: str) -> bool:
    """True when the error is a violation of exactly this named constraint."""
    diagnostics = getattr(error.orig, "diag", None)
    return getattr(diagnostics, "constraint_name", None) == constraint


def _lost_content_race(error: IntegrityError) -> bool:
    """True only for the unique violation that a rerun resolves by confirming the other row."""
    return violates(error, _CONTENT_HASH_CONSTRAINT)


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _idempotency_hash(principal_id: str, key: str) -> str:
    return hashlib.sha256(f"{principal_id}\0{key}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class _Applied:
    assertion_id: UUID
    outcome: Literal["inserted", "confirmed_existing", "enriched_updated"]
    conflict_ids: list[UUID]
    superseded_id: UUID | None = None
    ignored_fields: list[str] = field(default_factory=list[str])


# Match fixed validator messages, never use arbitrary messages or paths as metric labels.
_REJECTION_REASONS = {
    "known provenance requires a locator": ("provenance_locator_required", "provenance"),
    "verified evidence needs a verification date and provenance": (
        "verification_metadata_required",
        "evidence_state",
    ),
    "artifact provenance must also be listed in artifact_ids": (
        "artifact_reference_required",
        "artifact_ids",
    ),
    "state evidence kind must match identity.state_type": ("temporal_kind_mismatch", "temporal"),
    "historical recollection must use temporal.mode=historical": (
        "temporal_role_mismatch",
        "temporal_role",
    ),
    "temporal corrections use corrects_key, never supersedes_id": (
        "temporal_correction_mismatch",
        "supersedes_id",
    ),
    "valid_to must be later than valid_from": ("invalid_validity_interval", "valid_to"),
    "workflow state does not apply to this assertion kind": (
        "workflow_kind_mismatch",
        "workflow_state",
    ),
    "context_id was not found; create the context first": ("context_not_found", "context_id"),
    "evidence_key already identifies a different immutable payload": (
        "evidence_key_conflict",
        "temporal",
    ),
    "insert a question before explicitly linking its resolution": (
        "resolution_reference_required",
        "workflow_state",
    ),
    "legacy supersession review requires admin attachment": (
        "admin_attachment_required",
        "temporal",
    ),
}
_GENERIC_REASONS = {
    "missing": "missing_field",
    "extra_forbidden": "unexpected_field",
    "enum": "invalid_choice",
    "literal_error": "invalid_choice",
    "string_too_long": "limit_exceeded",
    "too_long": "limit_exceeded",
    "value_error": "invalid_value",
    "invalid_request": "invalid_reference",
}


def _rejection(index: int, code: str, message: str, field: str | None = None) -> RejectedItem:
    normalized = message.removeprefix("Value error, ")
    match = _REJECTION_REASONS.get(normalized)
    if match is not None:
        reason, field = match
    elif normalized.startswith("suspected ") or normalized.startswith("text contains a prohibited"):
        reason = "prohibited_value"
    else:
        reason = _GENERIC_REASONS.get(code, "other")
    return RejectedItem(index=index, code=code, message=message, reason=reason, field=field)


def _validate_items(raw_items: list[Any]) -> tuple[list[dict[str, Any]], list[RejectedItem]]:
    staged: list[dict[str, Any]] = []
    rejected: list[RejectedItem] = []
    for index, raw in enumerate(raw_items):
        try:
            item = AssertionInput.model_validate(raw)
            staged.append(item.model_dump(mode="json"))
        except ValidationError as exc:
            issue = exc.errors(include_input=False)[0]
            location = issue["loc"]
            # Unknown input keys may themselves be private data; only expose schema field names.
            first = location[0] if location else None
            field = (
                first if isinstance(first, str) and first in AssertionInput.model_fields else None
            )
            rejected_item = _rejection(index, str(issue["type"]), str(issue["msg"]), field)
            rejected.append(rejected_item)
            staged.append({"_rejected": rejected_item.model_dump(mode="json")})
    return staged, rejected


def _observe_rejections(
    stage: Literal["preflight", "append", "commit"],
    batch_id: UUID | None,
    rejected: list[RejectedItem],
    *,
    part_number: int | None = None,
) -> None:
    if not rejected:
        return
    for item in rejected:
        ASSERTION_REJECTIONS.labels(stage=stage, reason=item.reason).inc()
    # No messages, content, user-supplied keys, principals or source identifiers in logs.
    structlog.get_logger().warning(
        "assertions_rejected",
        operation=stage,
        batch_id=str(batch_id) if batch_id else None,
        part_number=part_number,
        rejected_count=len(rejected),
        omitted_rejections=max(0, len(rejected) - 20),
        rejections=[
            {"index": item.index, "reason": item.reason, "field": item.field}
            for item in rejected[:20]
        ],
    )


class IngestionService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings,
        analytics: AnalyticsService | None = None,
    ) -> None:
        self._sessions = sessions
        self._settings = settings
        self._analytics = analytics

    async def begin(
        self,
        principal_id: str,
        idempotency_key: str,
        declared_parts: int,
        declared_items: int,
        *,
        receipt_payload: dict[str, Any] | None = None,
    ) -> FlushBatchRow:
        if not idempotency_key or len(idempotency_key) > 200:
            raise InvalidRequestError("idempotency_key must contain 1 through 200 characters")
        if not 1 <= declared_parts <= self._settings.max_parts:
            raise InvalidRequestError(
                f"declared_parts must be between 1 and {self._settings.max_parts}"
            )
        if not 1 <= declared_items <= self._settings.max_batch_items:
            raise InvalidRequestError(
                f"declared_items must be between 1 and {self._settings.max_batch_items}"
            )
        key_hash = _idempotency_hash(principal_id, idempotency_key)
        # Validate one-call correction replays even after staging is purged, without retaining
        # a reversible content hash. The pepper stays outside PostgreSQL.
        request_digest = (
            hmac.new(
                self._settings.token_pepper.encode(),
                _canonical_hash(receipt_payload).encode(),
                hashlib.sha256,
            ).hexdigest()
            if receipt_payload is not None
            else None
        )
        for _ in range(2):
            try:
                async with self._sessions.begin() as session:
                    existing = await session.scalar(
                        select(FlushBatchRow).where(
                            FlushBatchRow.principal_id == principal_id,
                            FlushBatchRow.idempotency_hash == key_hash,
                        )
                    )
                    if existing:
                        if (
                            existing.declared_parts != declared_parts
                            or existing.declared_items != declared_items
                            or existing.request_digest != request_digest
                        ):
                            raise ConflictError(
                                "idempotency key was already used with different totals or request"
                            )
                        existing.replayed = True
                        return existing
                    batch = FlushBatchRow(
                        principal_id=principal_id,
                        idempotency_hash=key_hash,
                        request_digest=request_digest,
                        declared_parts=declared_parts,
                        declared_items=declared_items,
                        expires_at=datetime.now(UTC)
                        + timedelta(seconds=self._settings.staging_ttl_seconds),
                    )
                    session.add(batch)
            except IntegrityError as error:
                # A concurrent begin with the same key inserted first; the rerun returns its row.
                if not violates(error, _BATCH_IDEMPOTENCY_CONSTRAINT):
                    raise
                continue
            BATCH_TRANSITIONS.labels(state=BatchState.OPEN).inc()
            return batch
        raise ConflictError("begin conflicted with a concurrent request; retry the same call")

    def check_assertions(self, raw_items: list[Any]) -> list[RejectedItem]:
        """Validate schema and local semantics, without touching the database."""
        if not 1 <= len(raw_items) <= self._settings.max_part_items:
            raise InvalidRequestError("assertions exceed the configured part limit")
        _, rejected = _validate_items(raw_items)
        _observe_rejections("preflight", None, rejected)
        return rejected

    async def append(
        self,
        principal_id: str,
        batch_id: UUID,
        part_number: int,
        raw_items: list[Any],
    ) -> tuple[int, list[RejectedItem], bool]:
        if not 1 <= len(raw_items) <= self._settings.max_part_items:
            raise InvalidRequestError(
                f"a part must contain 1 through {self._settings.max_part_items} items"
            )
        request_hash = _canonical_hash(raw_items)
        staged, rejected = _validate_items(raw_items)

        async with self._sessions.begin() as session:
            batch = await session.scalar(
                select(FlushBatchRow)
                .where(
                    FlushBatchRow.id == batch_id,
                    FlushBatchRow.principal_id == principal_id,
                )
                .with_for_update()
            )
            if not batch:
                raise NotFoundError("flush batch was not found")
            if batch.state != BatchState.OPEN:
                raise ConflictError(f"cannot append to batch in {batch.state} state")
            expired = batch.expires_at <= datetime.now(UTC)
            if expired:
                await self._expire(session, batch)
            else:
                if not 1 <= part_number <= batch.declared_parts:
                    raise ConflictError("part_number is outside the declared range")
                prior = await session.scalar(
                    select(FlushPartRow).where(
                        FlushPartRow.batch_id == batch_id,
                        FlushPartRow.part_number == part_number,
                    )
                )
                if prior:
                    if prior.payload_hash != request_hash:
                        raise ConflictError(
                            "part number was already accepted with a different payload"
                        )
                    prior_rejected = [
                        RejectedItem.model_validate(item["_rejected"])
                        for item in prior.payload
                        if "_rejected" in item
                    ]
                    return prior.item_count - len(prior_rejected), prior_rejected, True
                session.add(
                    FlushPartRow(
                        batch_id=batch_id,
                        part_number=part_number,
                        payload_hash=request_hash,
                        item_count=len(raw_items),
                        payload=staged,
                    )
                )
        if expired:
            # Raised only after the transaction recording the expiry has committed.
            raise ConflictError("flush batch has expired")
        _observe_rejections("append", batch_id, rejected, part_number=part_number)
        structlog.get_logger().debug(
            "assertion_part_staged",
            batch_id=str(batch_id),
            part_number=part_number,
            accepted=len(raw_items) - len(rejected),
            rejected=len(rejected),
        )
        return len(raw_items) - len(rejected), rejected, False

    async def commit(self, principal_id: str, batch_id: UUID) -> CommitResult:
        for _ in range(_COMMIT_ATTEMPTS):
            try:
                result, fresh = await self._commit_once(principal_id, batch_id)
            except IntegrityError as error:
                if not _lost_content_race(error):
                    # Any other violation is deterministic; retrying cannot help.
                    raise
                continue
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) not in {"40P01", "40001"}:
                    raise
                # Deadlock/serialization aborts roll back the entire batch, including evidence.
                continue
            if result is None:
                raise ConflictError("flush batch has expired")
            if fresh:
                BATCH_TRANSITIONS.labels(state=BatchState.COMMITTED).inc()
                _observe_rejections("commit", batch_id, result.rejected_items)
                for outcome, value in result.counts.model_dump().items():
                    if value:
                        ASSERTION_OUTCOMES.labels(outcome=outcome).inc(value)
            if self._analytics is not None:
                await self._analytics.record_ingestion(
                    result.batch_id,
                    result.counts,
                    self._settings.analytics_retention_days,
                    sum(
                        item.message.startswith("Value error, suspected ")
                        for item in result.rejected_items
                    ),
                )
            return result
        raise ConflictError("commit conflicted with concurrent writes; retry the same commit")

    async def _commit_once(
        self, principal_id: str, batch_id: UUID
    ) -> tuple[CommitResult | None, bool]:
        """Return (result, newly committed); a None result means the batch expired."""
        async with self._sessions.begin() as session:
            batch = await session.scalar(
                select(FlushBatchRow)
                .options(selectinload(FlushBatchRow.parts))
                .where(
                    FlushBatchRow.id == batch_id,
                    FlushBatchRow.principal_id == principal_id,
                )
                .with_for_update()
            )
            if not batch:
                raise NotFoundError("flush batch was not found")
            if batch.state == BatchState.COMMITTED and batch.result:
                return CommitResult.model_validate(batch.result), False
            if batch.state != BatchState.OPEN:
                raise ConflictError(f"cannot commit batch in {batch.state} state")
            if batch.expires_at <= datetime.now(UTC):
                await self._expire(session, batch)
                return None, False
            expected = set(range(1, batch.declared_parts + 1))
            received = {part.part_number for part in batch.parts}
            received_items = sum(part.item_count for part in batch.parts)
            if received != expected or received_items != batch.declared_items:
                missing = sorted(expected - received)
                raise BatchIncompleteError(
                    f"batch is incomplete: missing parts={missing}, "
                    f"received_items={received_items}, declared_items={batch.declared_items}"
                )

            counts = CommitCounts()
            assertion_ids: list[UUID] = []
            items: list[CommitItem] = []
            conflict_ids: list[UUID] = []
            rejected_items: list[RejectedItem] = []
            ordered_parts = sorted(batch.parts, key=lambda part: part.part_number)
            # Take every stable-key lock before touching assertion rows, in one global order.
            # Different keys need no property lock: the projection reads a single MVCC snapshot.
            from knowledge_vault.services.maintenance import maintenance_lock

            lock_keys = {
                "temporal:" + raw["temporal"]["evidence_key"]
                for part in ordered_parts
                for raw in part.payload
                if "_rejected" not in raw and raw.get("temporal")
            }
            lock_keys.update(
                "content:" + AssertionInput.model_validate(raw).stable_hash
                for part in ordered_parts
                for raw in part.payload
                if "_rejected" not in raw
            )
            for key in sorted(lock_keys):
                await maintenance_lock(session, key)
            global_index = 0
            for part in ordered_parts:
                for raw in part.payload:
                    if "_rejected" in raw:
                        rejection = RejectedItem.model_validate(raw["_rejected"])
                        rejection.index = global_index
                        rejected_items.append(rejection)
                        counts.rejected += 1
                        global_index += 1
                        continue
                    item = AssertionInput.model_validate(raw)
                    from knowledge_vault.services.maintenance import validate_metadata_refs

                    try:
                        await validate_metadata_refs(session, item)
                        if item.workflow_state == "resolved":
                            raise InvalidRequestError(
                                "insert a question before explicitly linking its resolution"
                            )
                        prior_evidence = None
                        if item.temporal:
                            if (
                                item.temporal.legacy_supersession_reason != "unknown"
                                or item.temporal.transition_assertion_id is not None
                            ):
                                raise InvalidRequestError(
                                    "legacy supersession review requires admin attachment"
                                )
                            prior_evidence = await session.get(
                                TemporalEvidenceRow, item.temporal.evidence_key
                            )
                            if prior_evidence and prior_evidence.payload_hash != _canonical_hash(
                                item.model_dump(mode="json")
                            ):
                                raise InvalidRequestError(
                                    "evidence_key already identifies a different immutable payload"
                                )
                    except InvalidRequestError as error:
                        rejected_items.append(_rejection(global_index, error.code, str(error)))
                        counts.rejected += 1
                        global_index += 1
                        continue
                    if prior_evidence:
                        applied = _Applied(prior_evidence.assertion_id, "confirmed_existing", [])
                    else:
                        applied = await self._apply_item(session, item)
                        if item.temporal:
                            session.add(
                                TemporalEvidenceRow(
                                    evidence_key=item.temporal.evidence_key,
                                    assertion_id=applied.assertion_id,
                                    identity_hash=item.temporal.identity.digest,
                                    payload_hash=_canonical_hash(item.model_dump(mode="json")),
                                    payload=item.model_dump(mode="json"),
                                )
                            )
                            await session.flush()
                    assertion_ids.append(applied.assertion_id)
                    items.append(
                        CommitItem(
                            index=global_index,
                            assertion_id=applied.assertion_id,
                            outcome=applied.outcome,
                            superseded_id=applied.superseded_id,
                            conflict_ids=applied.conflict_ids,
                            ignored_fields=applied.ignored_fields,
                            evidence_key=item.temporal.evidence_key if item.temporal else None,
                            evidence_outcome=(
                                ("replayed" if prior_evidence else "inserted")
                                if item.temporal
                                else None
                            ),
                        )
                    )
                    setattr(counts, applied.outcome, getattr(counts, applied.outcome) + 1)
                    if applied.outcome == "inserted" and self._settings.embeddings_enabled:
                        counts.embedding_pending += 1
                    if applied.superseded_id:
                        counts.superseded += 1
                    counts.possible_conflicts += len(applied.conflict_ids)
                    conflict_ids.extend(applied.conflict_ids)
                    global_index += 1

            result = CommitResult(
                batch_id=batch.id,
                counts=counts,
                assertion_ids=assertion_ids,
                items=items,
                readback_ids=list(
                    dict.fromkeys(
                        entry.assertion_id
                        for entry in items
                        if entry.ignored_fields or entry.conflict_ids
                    )
                ),
                conflict_ids=conflict_ids,
                rejected_items=rejected_items,
            )
            batch.state = BatchState.COMMITTED
            batch.committed_at = datetime.now(UTC)
            batch.result = result.model_dump(mode="json")
            # Once committed, retain only hashes/counters/result metadata, not
            # assertion staging text.
            await session.execute(delete(FlushPartRow).where(FlushPartRow.batch_id == batch.id))
        return result, True

    @staticmethod
    async def _expire(session: AsyncSession, batch: FlushBatchRow) -> None:
        batch.state = BatchState.EXPIRED
        await session.execute(delete(FlushPartRow).where(FlushPartRow.batch_id == batch.id))

    async def _apply_item(self, session: AsyncSession, item: AssertionInput) -> _Applied:
        from knowledge_vault.services.maintenance import validate_metadata_refs

        await validate_metadata_refs(session, item)
        existing = await session.scalar(
            select(AssertionRow)
            .options(selectinload(AssertionRow.sources))
            .where(AssertionRow.content_hash == item.stable_hash)
            .with_for_update()
        )
        if existing:
            if (
                item.temporal
                and existing.status == AssertionStatus.SUPERSEDED
                and item.status != AssertionStatus.SUPERSEDED
            ):
                raise ConflictError(
                    "legacy claim is superseded; review its correction history "
                    "before temporal enrichment"
                )
            changed = False
            if item.supersedes_id:
                # An explicit correction back to already-known wording: retire the named
                # assertion and make the existing row carry the submitted status again.
                if item.supersedes_id == existing.id:
                    raise ConflictError("an assertion cannot supersede itself")
                await self._supersede(session, item.supersedes_id)
                if existing.status != item.status:
                    existing.status = item.status
                    changed = True
            elif (
                existing.status in (AssertionStatus.UNCERTAIN, AssertionStatus.DISPUTED)
                and item.status is AssertionStatus.CURRENT
            ):
                existing.status = AssertionStatus.CURRENT
                changed = True
            existing.confirmation_count += 1
            existing.last_confirmed_at = datetime.now(UTC)
            changed = self._enrich(existing, item) or changed
            changed = await self._link_artifacts(session, existing.id, item.artifact_ids) or changed
            return _Applied(
                existing.id,
                "enriched_updated" if changed else "confirmed_existing",
                [],
                item.supersedes_id,
                self._ignored_fields(existing, item),
            )

        if item.supersedes_id:
            await self._supersede(session, item.supersedes_id)

        row = AssertionRow(
            content=item.content,
            normalized_content=item.normalized_content,
            content_hash=item.stable_hash,
            kind=item.kind,
            origin=item.origin,
            status=item.status,
            confidence=item.confidence,
            **item.model_dump(
                include={
                    "evidence_state",
                    "temporal_role",
                    "workflow_state",
                    "last_verified_at",
                    "review_after",
                    "context_id",
                    "facet",
                }
            ),
            provenance=[p.model_dump(mode="json") for p in item.provenance],
            topics=item.topics,
            valid_from=item.valid_from,
            valid_to=item.valid_to,
            observed_at=item.observed_at,
            sensitivity=item.sensitivity,
            supersedes_id=item.supersedes_id,
            embedding_state=(
                EmbeddingState.PENDING
                if self._settings.embeddings_enabled
                else EmbeddingState.DISABLED
            ),
            sources=[
                SourceRow(
                    url=str(source.url),
                    title=source.title,
                    publisher=source.publisher,
                    retrieved_at=source.retrieved_at,
                )
                for source in item.sources
            ],
        )
        session.add(row)
        await session.flush()
        await self._link_artifacts(session, row.id, item.artifact_ids)
        if self._settings.embeddings_enabled:
            session.add(EmbeddingJobRow(assertion_id=row.id, model=self._settings.embedding_model))
        conflicts = [] if item.temporal else await self._record_conflicts(session, row)
        return _Applied(row.id, "inserted", conflicts, item.supersedes_id)

    @staticmethod
    def _ignored_fields(existing: AssertionRow, item: AssertionInput) -> list[str]:
        """Name the submitted fields that an exact-content match left as they were stored.

        Call it after the match has been applied. Only names are returned, never values.
        """
        pairs: list[tuple[str, object, object]] = [
            ("content", existing.content, item.content),
            ("kind", existing.kind, item.kind),
            ("origin", existing.origin, item.origin),
            ("status", existing.status, item.status),
            ("confidence", existing.confidence, item.confidence),
            ("valid_from", existing.valid_from, item.valid_from),
            ("valid_to", existing.valid_to, item.valid_to),
            ("observed_at", existing.observed_at, item.observed_at),
            ("sensitivity", existing.sensitivity, item.sensitivity),
        ]
        for name in (
            "evidence_state",
            "temporal_role",
            "workflow_state",
            "last_verified_at",
            "review_after",
            "context_id",
            "facet",
        ):
            if name in item.model_fields_set:
                pairs.append((name, getattr(existing, name), getattr(item, name)))
        if "provenance" in item.model_fields_set:
            pairs.append(
                (
                    "provenance",
                    existing.provenance,
                    [p.model_dump(mode="json") for p in item.provenance],
                )
            )
        return [name for name, stored, submitted in pairs if stored != submitted]

    @staticmethod
    async def _link_artifacts(
        session: AsyncSession, assertion_id: UUID, artifact_ids: list[UUID]
    ) -> bool:
        """Link stored artifacts to an assertion. Return whether a link was added."""
        if not artifact_ids:
            return False
        stored = set(
            (
                await session.scalars(
                    select(ArtifactRow.id)
                    .where(
                        ArtifactRow.id.in_(artifact_ids),
                        ArtifactRow.state == ArtifactState.STORED,
                    )
                    # Keeps the artifacts from being purged as unreferenced while they are linked.
                    .with_for_update()
                )
            ).all()
        )
        for artifact_id in artifact_ids:
            if artifact_id not in stored:
                raise NotFoundError(
                    f"artifact {artifact_id} was not found; commit the artifact before the flush"
                )
        linked = set(
            (
                await session.scalars(
                    select(AssertionArtifactRow.artifact_id).where(
                        AssertionArtifactRow.assertion_id == assertion_id
                    )
                )
            ).all()
        )
        added = [artifact_id for artifact_id in artifact_ids if artifact_id not in linked]
        session.add_all(
            AssertionArtifactRow(assertion_id=assertion_id, artifact_id=artifact_id)
            for artifact_id in added
        )
        await session.flush()
        return bool(added)

    @staticmethod
    async def _supersede(session: AsyncSession, assertion_id: UUID) -> None:
        old = await session.get(AssertionRow, assertion_id, with_for_update=True)
        if not old:
            raise NotFoundError(f"superseded assertion {assertion_id} was not found")
        if await session.scalar(
            select(TemporalEvidenceRow.evidence_key)
            .where(TemporalEvidenceRow.assertion_id == assertion_id)
            .limit(1)
        ):
            raise ConflictError(
                "structured evidence requires temporal.corrects_key, not supersedes_id"
            )
        if old.status == AssertionStatus.SUPERSEDED:
            raise ConflictError(f"assertion {old.id} is already superseded")
        old.status = AssertionStatus.SUPERSEDED
        # A conflict involving a retired assertion no longer needs review.
        await session.execute(
            update(ConflictRow)
            .where(
                ConflictRow.resolved_at.is_(None),
                or_(
                    ConflictRow.left_assertion_id == assertion_id,
                    ConflictRow.right_assertion_id == assertion_id,
                ),
            )
            .values(resolved_at=datetime.now(UTC))
        )

    @staticmethod
    def _enrich(existing: AssertionRow, item: AssertionInput) -> bool:
        changed = False
        merged_topics = sorted(set(existing.topics) | set(item.topics))
        if merged_topics != sorted(existing.topics):
            existing.topics = merged_topics
            changed = True
        if item.confidence > existing.confidence:
            existing.confidence = item.confidence
            changed = True
        source_urls = {source.url for source in existing.sources}
        for source in item.sources:
            if str(source.url) not in source_urls:
                existing.sources.append(
                    SourceRow(
                        url=str(source.url),
                        title=source.title,
                        publisher=source.publisher,
                        retrieved_at=source.retrieved_at,
                    )
                )
                source_urls.add(str(source.url))
                changed = True
        return changed

    @staticmethod
    async def _record_conflicts(session: AsyncSession, new: AssertionRow) -> list[UUID]:
        if new.supersedes_id:
            return []
        key, _ = polarity_key(new.normalized_content)
        if not key:
            return []
        # A contradicting statement contains every word of this one apart from the negation, so
        # the full-text index finds candidates whether or not the assertions share a topic.
        candidates = (
            await session.scalars(
                select(AssertionRow)
                .where(
                    AssertionRow.id != new.id,
                    AssertionRow.kind == new.kind,
                    AssertionRow.status == AssertionStatus.CURRENT,
                    or_(
                        AssertionRow.search_vector.op("@@")(func.plainto_tsquery("simple", key)),
                        AssertionRow.topics.overlap(new.topics),
                    ),
                )
                .order_by(AssertionRow.created_at.desc(), AssertionRow.id)
                .limit(_MAX_CONFLICT_CANDIDATES)
            )
        ).all()
        conflict_ids: list[UUID] = []
        for candidate in candidates:
            if looks_contradictory(candidate.normalized_content, new.normalized_content):
                left, right = sorted((candidate.id, new.id), key=str)
                conflict = ConflictRow(
                    left_assertion_id=left,
                    right_assertion_id=right,
                    reason="opposite_polarity",
                )
                session.add(conflict)
                await session.flush()
                conflict_ids.append(conflict.id)
        return conflict_ids

    async def abort(self, principal_id: str, batch_id: UUID) -> bool:
        async with self._sessions.begin() as session:
            batch = await session.scalar(
                select(FlushBatchRow)
                .where(
                    FlushBatchRow.id == batch_id,
                    FlushBatchRow.principal_id == principal_id,
                )
                .with_for_update()
            )
            if not batch:
                raise NotFoundError("flush batch was not found")
            if batch.state == BatchState.ABORTED:
                return True
            if batch.state != BatchState.OPEN:
                raise ConflictError(f"cannot abort batch in {batch.state} state")
            batch.state = BatchState.ABORTED
            await session.execute(delete(FlushPartRow).where(FlushPartRow.batch_id == batch.id))
        BATCH_TRANSITIONS.labels(state=BatchState.ABORTED).inc()
        return True

    async def expire_and_purge(self) -> tuple[int, int]:
        """Expire abandoned open batches and purge staging metadata past its retention."""
        now = datetime.now(UTC)
        retention_cutoff = now - timedelta(seconds=self._settings.staging_retention_seconds)
        async with self._sessions.begin() as session:
            expired = await session.execute(
                update(FlushBatchRow)
                .where(FlushBatchRow.state == BatchState.OPEN, FlushBatchRow.expires_at <= now)
                .values(state=BatchState.EXPIRED)
            )
            await session.execute(
                delete(FlushPartRow).where(
                    FlushPartRow.batch_id.in_(
                        select(FlushBatchRow.id).where(FlushBatchRow.state != BatchState.OPEN)
                    )
                )
            )
            purged = await session.execute(
                delete(FlushBatchRow).where(
                    FlushBatchRow.state.in_(
                        [BatchState.ABORTED, BatchState.EXPIRED, BatchState.COMMITTED]
                    ),
                    FlushBatchRow.updated_at < retention_cutoff,
                )
            )
        expired_count = int(cast(CursorResult[Any], expired).rowcount or 0)
        if expired_count:
            BATCH_TRANSITIONS.labels(state=BatchState.EXPIRED).inc(expired_count)
        return expired_count, int(cast(CursorResult[Any], purged).rowcount or 0)
