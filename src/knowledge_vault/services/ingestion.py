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
    Sensitivity,
)
from knowledge_vault.domain.models import (
    AssertionInput,
    CommitCounts,
    CommitItem,
    CommitResult,
    RejectedItem,
    StoredAssertion,
)
from knowledge_vault.observability.metrics import (
    ASSERTION_OUTCOMES,
    ASSERTION_REJECTIONS,
    BATCH_TRANSITIONS,
)
from knowledge_vault.persistence.tables import (
    TEMPORAL_DIAGNOSTICS_KEY,
    ArtifactRow,
    AssertionArtifactRow,
    AssertionRow,
    ConflictRow,
    EmbeddingJobRow,
    FlushBatchRow,
    FlushPartRow,
    IngestionOccurrenceRow,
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
_MAX_SUCCESSOR_HOPS = 100
# A match with one of these is not what default search returns as the user's present knowledge.
_READBACK_STATUSES = frozenset(
    {AssertionStatus.SUPERSEDED, AssertionStatus.UNCERTAIN, AssertionStatus.DISPUTED}
)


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
    identity_basis: Literal["scoped", "unscoped_text", "claim_key", "explicit_target"] | None = None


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
    "new evidence needs an explicit claim_key or reviewed target_assertion_id": (
        "ambiguous_identity",
        "target_assertion_id",
    ),
    "explicit enrichment target does not match content or scope": (
        "ambiguous_identity",
        "target_assertion_id",
    ),
    "distinct dated evidence requires structured temporal evidence or a distinct claim_key": (
        "ambiguous_identity",
        "observed_at",
    ),
    "claim identity is ambiguous; supply or review its scope": ("ambiguous_identity", "context_id"),
    "claim identity candidate limit exceeded; review its scope": (
        "ambiguous_identity",
        "context_id",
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


def _invalid_item(index: int, exc: ValidationError) -> RejectedItem:
    issue = exc.errors(include_input=False)[0]
    location = issue["loc"]
    # Unknown input keys may themselves be private data; only expose schema field names.
    first = location[0] if location else None
    field = first if isinstance(first, str) and first in AssertionInput.model_fields else None
    return _rejection(index, str(issue["type"]), str(issue["msg"]), field)


def _validate_items(raw_items: list[Any]) -> tuple[list[dict[str, Any]], list[RejectedItem]]:
    staged: list[dict[str, Any]] = []
    rejected: list[RejectedItem] = []
    for index, raw in enumerate(raw_items):
        try:
            item = AssertionInput.model_validate(raw)
            staged.append(
                item.model_dump(
                    mode="json",
                    include=set(raw) if isinstance(raw, dict) else item.model_fields_set,
                    exclude_unset=True,
                )
            )
        except ValidationError as exc:
            rejected_item = _invalid_item(index, exc)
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
        legacy_receipt_payload: dict[str, Any] | None = None,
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
        legacy_digest = (
            hmac.new(
                self._settings.token_pepper.encode(),
                _canonical_hash(legacy_receipt_payload).encode(),
                hashlib.sha256,
            ).hexdigest()
            if legacy_receipt_payload is not None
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
                            or existing.request_digest
                            != (
                                legacy_digest
                                if existing.request_digest_version == 1
                                and legacy_digest is not None
                                else request_digest
                            )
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
                        request_digest_version=2,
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
                "content:" + StoredAssertion.model_validate(raw).stable_hash
                for part in ordered_parts
                for raw in part.payload
                if "_rejected" not in raw
            )
            lock_keys.update(
                field + ":" + str(raw[field])
                for part in ordered_parts
                for raw in part.payload
                for field in ("claim_key", "occurrence_id")
                if raw.get(field)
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
                    try:
                        item = AssertionInput.model_validate(raw)
                    except ValidationError as exc:
                        # Staged before a rule that now refuses it: this is still a new write.
                        rejected_items.append(_invalid_item(global_index, exc))
                        counts.rejected += 1
                        global_index += 1
                        continue
                    from knowledge_vault.services.maintenance import validate_metadata_refs

                    try:
                        await validate_metadata_refs(session, item)
                        if item.workflow_state == "resolved":
                            raise InvalidRequestError(
                                "insert a question before explicitly linking its resolution"
                            )
                        prior_occurrence = None
                        occurrence_digest = None
                        if item.occurrence_id:
                            occurrence_digest = hmac.new(
                                self._settings.token_pepper.encode(),
                                _canonical_hash(raw).encode(),
                                hashlib.sha256,
                            ).hexdigest()
                            prior_occurrence = await session.get(
                                IngestionOccurrenceRow, item.occurrence_id
                            )
                            if (
                                prior_occurrence
                                and prior_occurrence.payload_hash != occurrence_digest
                            ):
                                raise InvalidRequestError(
                                    "occurrence_id already identifies a different payload"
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
                                raw
                                if prior_evidence.payload_digest_version == 2
                                else item.receipt_payload()
                            ):
                                raise InvalidRequestError(
                                    "evidence_key already identifies a different immutable payload"
                                )
                    except InvalidRequestError as error:
                        rejected_items.append(_rejection(global_index, error.code, str(error)))
                        counts.rejected += 1
                        global_index += 1
                        continue
                    if prior_occurrence:
                        applied = _Applied(
                            prior_occurrence.assertion_id,
                            "confirmed_existing",
                            [],
                            ignored_fields=prior_occurrence.diagnostics.get("ignored_fields", []),
                            identity_basis=prior_occurrence.diagnostics.get("identity_basis"),
                        )
                    elif prior_evidence:
                        diagnostics: dict[str, Any] | None = prior_evidence.payload.get(
                            TEMPORAL_DIAGNOSTICS_KEY
                        )
                        if diagnostics is None:
                            # Older receipts (including reviewed attachments) cannot tell
                            # us the original match decision. Report current differences
                            # conservatively; every temporal replay requires readback.
                            canonical = await session.get(
                                AssertionRow,
                                prior_evidence.assertion_id,
                                with_for_update=True,
                                populate_existing=True,
                            )
                            diagnostics = {
                                "ignored_fields": self._ignored_fields(canonical, item)
                                if canonical is not None
                                else [],
                            }
                        applied = _Applied(
                            prior_evidence.assertion_id,
                            "confirmed_existing",
                            [],
                            ignored_fields=diagnostics.get("ignored_fields", []),
                            identity_basis=diagnostics.get("identity_basis"),
                        )
                    else:
                        try:
                            async with session.begin_nested():
                                applied = await self._apply_item(session, item)
                        except InvalidRequestError as error:
                            rejected_items.append(_rejection(global_index, error.code, str(error)))
                            counts.rejected += 1
                            global_index += 1
                            continue
                        if item.temporal:
                            session.add(
                                TemporalEvidenceRow(
                                    evidence_key=item.temporal.evidence_key,
                                    assertion_id=applied.assertion_id,
                                    identity_hash=item.temporal.identity.digest,
                                    payload_hash=_canonical_hash(raw),
                                    payload_digest_version=2,
                                    payload={
                                        **raw,
                                        TEMPORAL_DIAGNOSTICS_KEY: {
                                            "ignored_fields": applied.ignored_fields,
                                            "identity_basis": applied.identity_basis,
                                        },
                                    },
                                )
                            )
                            await session.flush()
                    if item.occurrence_id and not prior_occurrence and occurrence_digest:
                        session.add(
                            IngestionOccurrenceRow(
                                id=item.occurrence_id,
                                assertion_id=applied.assertion_id,
                                payload_hash=occurrence_digest,
                                diagnostics={
                                    "ignored_fields": applied.ignored_fields,
                                    "identity_basis": applied.identity_basis,
                                },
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
                            identity_basis=applied.identity_basis,
                            occurrence_outcome=("replayed" if prior_occurrence else "inserted")
                            if item.occurrence_id
                            else None,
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

            # Read once, after every item: a later item can supersede an earlier one's record.
            await self._report_statuses(session, items)

            result = CommitResult(
                batch_id=batch.id,
                counts=counts,
                assertion_ids=assertion_ids,
                items=items,
                readback_ids=list(
                    dict.fromkeys(
                        entry.assertion_id
                        for entry in items
                        if entry.ignored_fields
                        or entry.conflict_ids
                        or entry.identity_basis in ("unscoped_text", "scoped")
                        or entry.occurrence_outcome == "replayed"
                        or entry.evidence_outcome == "replayed"
                        or (entry.outcome != "inserted" and entry.status in _READBACK_STATUSES)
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

    async def _report_statuses(self, session: AsyncSession, items: list[CommitItem]) -> None:
        rows = await session.execute(
            select(AssertionRow.id, AssertionRow.status).where(
                AssertionRow.id.in_({entry.assertion_id for entry in items})
            )
        )
        statuses = {row.id: AssertionStatus(row.status) for row in rows}
        for entry in items:
            entry.status = statuses.get(entry.assertion_id)
            if entry.status is AssertionStatus.SUPERSEDED:
                entry.successor_id = await self._current_successor(session, entry.assertion_id)

    @staticmethod
    async def _current_successor(session: AsyncSession, assertion_id: UUID) -> UUID | None:
        """Follow corrections from a superseded record to the one that stands in its place.

        Reviving a record stores no link from the one it replaced, so a `supersedes_id` pointer
        is conclusive only for a target that was never revived. A revival always raises
        `confirmation_count`; anything above one, a fork or a dead end yields no answer.
        """
        current = assertion_id
        for _ in range(_MAX_SUCCESSOR_HOPS):
            row = (
                await session.execute(
                    select(AssertionRow.status, AssertionRow.confirmation_count).where(
                        AssertionRow.id == current
                    )
                )
            ).one()
            if row.status != AssertionStatus.SUPERSEDED:
                return current
            if row.confirmation_count != 1:
                return None
            successors = list(
                await session.scalars(
                    select(AssertionRow.id).where(AssertionRow.supersedes_id == current).limit(2)
                )
            )
            if len(successors) != 1:
                return None
            current = successors[0]
        return None

    @staticmethod
    async def _expire(session: AsyncSession, batch: FlushBatchRow) -> None:
        batch.state = BatchState.EXPIRED
        await session.execute(delete(FlushPartRow).where(FlushPartRow.batch_id == batch.id))

    async def _apply_item(self, session: AsyncSession, item: AssertionInput) -> _Applied:
        from knowledge_vault.services.maintenance import validate_metadata_refs

        await validate_metadata_refs(session, item)
        # The persisted normalization is a discovery fingerprint, never an identity key.
        # The batch already owns its advisory lock. Check all same-hash candidates under
        # that lock, preserving exact technical text and explicit scope.
        predicate = (
            AssertionRow.id == item.target_assertion_id
            if item.target_assertion_id
            else AssertionRow.claim_key == item.claim_key
            if item.claim_key
            else AssertionRow.content_hash == item.stable_hash
        )
        candidates = list(
            await session.scalars(
                select(AssertionRow)
                .options(selectinload(AssertionRow.sources))
                .where(predicate)
                .order_by(AssertionRow.id)
                .limit(201)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(candidates) > 200:
            raise InvalidRequestError("claim identity candidate limit exceeded; review its scope")
        exact = [row for row in candidates if row.content == item.content]
        matching = []
        legacy_temporal_ambiguity = False
        keyed = None
        if item.target_assertion_id:
            target = next((row for row in exact if row.id == item.target_assertion_id), None)
            if target is None or any(
                getattr(target, name) != getattr(item, name)
                for name in ("kind", "origin", "context_id", "facet", "claim_key")
                if name in item.model_fields_set
            ):
                raise InvalidRequestError(
                    "explicit enrichment target does not match content or scope"
                )
            matching = [target]
        if item.claim_key and not item.target_assertion_id:
            keyed = candidates[0] if candidates else None
            if keyed and keyed not in exact:
                raise InvalidRequestError("claim_key already identifies different content")
        for row in [] if item.target_assertion_id else exact:
            if row.claim_key != item.claim_key:
                continue
            if row.context_id != item.context_id or row.facet != item.facet:
                continue
            identities = set(
                await session.scalars(
                    select(TemporalEvidenceRow.identity_hash)
                    .where(TemporalEvidenceRow.assertion_id == row.id)
                    .distinct()
                )
            )
            if item.temporal:
                if identities and identities != {item.temporal.identity.digest}:
                    continue
                if (
                    not identities
                    and not item.claim_key
                    and row.status != AssertionStatus.SUPERSEDED
                ):
                    legacy_temporal_ambiguity = True
                    continue
            elif identities:
                continue
            if row.kind != item.kind or row.origin != item.origin:
                continue
            matching.append(row)
        if legacy_temporal_ambiguity and not matching:
            raise InvalidRequestError(
                "legacy text match requires reviewed temporal attachment or a distinct claim_key"
            )
        if keyed and not matching:
            raise InvalidRequestError("claim_key already identifies different scope or metadata")
        if (
            not item.target_assertion_id
            and not item.claim_key
            and (
                len(matching) > 1
                or (
                    exact
                    and not item.temporal
                    and item.context_id is None
                    and (not matching or len(exact) > len(matching))
                )
                or (
                    not matching
                    and exact
                    and not item.temporal
                    and any(
                        row.context_id is None or row.context_id == item.context_id for row in exact
                    )
                )
            )
        ):
            raise InvalidRequestError("claim identity is ambiguous; supply or review its scope")
        existing = matching[0] if matching else None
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
            # Scope/context alone is not proof of an entity occurrence. Keep safe legacy repeats,
            # but require a deliberately reviewed target or claim key before adding source evidence.
            if not (
                item.claim_key or item.target_assertion_id or item.temporal or item.supersedes_id
            ) and (
                any(p.model_dump(mode="json") not in existing.provenance for p in item.provenance)
                or any(
                    not any(
                        s.url == str(source.url)
                        and all(
                            getattr(s, name) == getattr(source, name)
                            for name in ("title", "publisher", "retrieved_at")
                            if name in source.model_fields_set
                        )
                        for s in existing.sources
                    )
                    for source in item.sources
                )
                or (
                    item.artifact_ids
                    and not set(item.artifact_ids).issubset(
                        set(
                            await session.scalars(
                                select(AssertionArtifactRow.artifact_id).where(
                                    AssertionArtifactRow.assertion_id == existing.id
                                )
                            )
                        )
                    )
                )
                or any(
                    getattr(item, name) is not None
                    and getattr(item, name) != getattr(existing, name)
                    for name in ("observed_at", "valid_from", "valid_to")
                )
            ):
                raise InvalidRequestError(
                    "new evidence needs an explicit claim_key or reviewed target_assertion_id"
                )
            if item.occurrence_id and any(
                getattr(existing, name) is not None
                and getattr(item, name) is not None
                and getattr(existing, name) != getattr(item, name)
                for name in ("observed_at", "valid_from", "valid_to")
            ):
                raise InvalidRequestError(
                    "distinct dated evidence requires structured temporal evidence "
                    "or a distinct claim_key"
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
            # Repeated wording is not new independent evidence. Explicit correction or
            # reviewed metadata mutation is required for epistemic promotion.
            if item.temporal or item.supersedes_id:
                existing.confirmation_count += 1
                existing.last_confirmed_at = datetime.now(UTC)
            changed = self._enrich(existing, item) or changed
            # The parent row is locked until commit. Explicitly version logical enrichment
            # before any autoflush; the PostgreSQL parent trigger assigns the same OLD+1
            # when scalar fields also changed. New immutable temporal evidence is a logical
            # change too, unlike an occurrence receipt or exact evidence replay.
            versioned = changed or item.temporal is not None
            if versioned:
                existing.revision += 1
            linked = await self._link_artifacts(session, existing.id, item.artifact_ids)
            if linked and not versioned:
                existing.revision += 1
            changed = changed or linked
            return _Applied(
                existing.id,
                "enriched_updated" if changed else "confirmed_existing",
                [],
                item.supersedes_id,
                self._ignored_fields(existing, item),
                "explicit_target"
                if item.target_assertion_id
                else "claim_key"
                if item.claim_key
                else "scoped"
                if item.context_id or item.temporal
                else "unscoped_text",
            )

        if item.supersedes_id:
            await self._supersede(session, item.supersedes_id)

        row = AssertionRow(
            content=item.content,
            normalized_content=item.normalized_content,
            content_hash=item.stable_hash,
            claim_key=item.claim_key,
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
            session.add(
                EmbeddingJobRow(assertion_id=row.id, model=self._settings.embedding_identity)
            )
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
        ignored = [
            name
            for name, stored, submitted in pairs
            if name in item.model_fields_set and stored != submitted and name != "provenance"
        ]
        if any(p.model_dump(mode="json") not in existing.provenance for p in item.provenance):
            ignored.append("provenance")
        if any(
            not any(
                s.url == str(source.url)
                and all(
                    name not in source.model_fields_set or getattr(s, name) == getattr(source, name)
                    for name in ("title", "publisher", "retrieved_at")
                )
                for s in existing.sources
            )
            for source in item.sources
        ):
            ignored.append("sources")
        return ignored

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
        sensitivity_order = list(Sensitivity)
        if sensitivity_order.index(item.sensitivity) > sensitivity_order.index(
            Sensitivity(existing.sensitivity)
        ):
            existing.sensitivity = item.sensitivity
            changed = True
        if (
            item.supersedes_id
            and "confidence" in item.model_fields_set
            and item.confidence != existing.confidence
        ):
            existing.confidence = item.confidence
            changed = True
        # Merge distinct references without inventing evidence or replacing existing metadata.
        merged_provenance = list(existing.provenance)
        for provenance in item.provenance:
            data = provenance.model_dump(mode="json")
            if data not in merged_provenance:
                merged_provenance.append(data)
        if len(merged_provenance) > 16:
            raise InvalidRequestError("provenance capacity exceeded; review existing evidence")
        if merged_provenance != existing.provenance:
            existing.provenance = merged_provenance
            changed = True
        for name in ("observed_at", "valid_from", "valid_to"):
            value = getattr(item, name)
            if getattr(existing, name) is None and value is not None and not item.temporal:
                setattr(existing, name, value)
                changed = True
        if existing.valid_from and existing.valid_to and existing.valid_to <= existing.valid_from:
            raise InvalidRequestError("valid_to must be later than valid_from")
        by_url = {source.url: source for source in existing.sources}
        if len(set(by_url) | {str(s.url) for s in item.sources}) > max(16, len(by_url)):
            raise InvalidRequestError("source capacity exceeded; review existing evidence")
        for source in item.sources:
            prior = by_url.get(str(source.url))
            if prior is None:
                existing.sources.append(
                    SourceRow(
                        url=str(source.url),
                        title=source.title,
                        publisher=source.publisher,
                        retrieved_at=source.retrieved_at,
                    )
                )
                changed = True
            else:
                for name in ("title", "publisher", "retrieved_at"):
                    if getattr(prior, name) is None and getattr(source, name) is not None:
                        setattr(prior, name, getattr(source, name))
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
