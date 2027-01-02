import re
from datetime import UTC, datetime
from typing import Annotated, Any, ClassVar, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

from knowledge_vault.domain.enums import (
    AssertionKind,
    AssertionOrigin,
    AssertionStatus,
    EmbeddingState,
    Sensitivity,
)
from knowledge_vault.domain.maintenance import (
    PROHIBITED_VALUE,
    EvidenceState,
    KnowledgeMetadata,
    TemporalRole,
    UsageView,
    WorkflowState,
    any_string,
)
from knowledge_vault.domain.normalization import content_hash, normalize_content, normalize_topic
from knowledge_vault.domain.secrets import detect_secret
from knowledge_vault.domain.temporal import StateIdentity, TemporalInput


def _topic(value: str) -> str:
    normalized = normalize_topic(value)
    if not normalized:
        raise ValueError("topic is empty after normalization")
    return normalized


def _as_utc(value: datetime) -> datetime:
    """Interpret a timestamp without an offset as UTC so comparisons and storage are uniform."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("text must not contain NUL characters")
    return value


Topic = Annotated[str, Field(min_length=1, max_length=80), AfterValidator(_topic)]
Timestamp = Annotated[datetime, AfterValidator(_as_utc)]
SafeText = Annotated[str, AfterValidator(_no_nul)]


class SourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    title: Annotated[SafeText, Field(max_length=500)] | None = None
    publisher: Annotated[SafeText, Field(max_length=200)] | None = None
    retrieved_at: Timestamp | None = None

    @model_validator(mode="after")
    def reject_embedded_credentials(self) -> "SourceInput":
        if self.url.username or self.url.password:
            raise ValueError("source URL must not contain embedded credentials")
        return self


# Text only: the content is stored and returned as a string. Binary types need a storage kind
# of their own and an upload path that does not pass through tool arguments.
_TEXT_MEDIA_TYPE = re.compile(
    r"^(?:text/[a-z0-9][a-z0-9.+-]*"
    r"|application/(?:json|x-ndjson|yaml|x-yaml|xml|toml|sql|csv|javascript|x-sh"
    r"|[a-z0-9][a-z0-9.-]*\+(?:json|xml|yaml)))$"
)


class ArtifactBeginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: Annotated[SafeText, Field(min_length=1, max_length=255)]
    media_type: Annotated[str, Field(min_length=3, max_length=100)]
    declared_chunks: int = Field(ge=1)
    description: Annotated[SafeText, Field(max_length=1000)] | None = None

    @model_validator(mode="after")
    def validate_metadata(self) -> "ArtifactBeginInput":
        if self.filename in {".", ".."} or any(
            character in "/\\" or ord(character) < 32 for character in self.filename
        ):
            raise ValueError("filename must be a plain name without path separators")
        self.media_type = self.media_type.strip().lower()
        if not _TEXT_MEDIA_TYPE.fullmatch(self.media_type):
            raise ValueError("media_type must be a text type such as text/csv or application/json")
        for value in (self.filename, self.description):
            secret = detect_secret(value) if value else None
            if secret:
                raise ValueError(f"suspected {secret}; store only a reference to the secret")
        return self


class AssertionInput(KnowledgeMetadata):
    model_config = ConfigDict(extra="forbid")
    screens_secrets: ClassVar[bool] = True

    content: Annotated[SafeText, Field(min_length=1, max_length=16_000)]
    kind: AssertionKind
    origin: AssertionOrigin
    status: AssertionStatus = Field(
        default=AssertionStatus.CURRENT,
        description=(
            "current means active evidence, not verified truth. Keep competing active source "
            "reports current with evidence_state=reported; the resolver determines conflict. "
            "disputed/uncertain evidence is unreliable for state resolution."
        ),
    )
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    topics: list[Topic] = Field(default_factory=list, max_length=32)
    sources: list[SourceInput] = Field(default_factory=list, max_length=16)
    valid_from: Timestamp | None = None
    valid_to: Timestamp | None = None
    observed_at: Timestamp | None = None
    sensitivity: Sensitivity = Sensitivity.NORMAL
    claim_key: UUID | None = Field(
        default=None,
        description=(
            "Stable identity of one claim/instance, not a delivery ID. "
            "Reuse for the same exact claim; distinct events use distinct keys."
        ),
    )
    target_assertion_id: UUID | None = Field(
        default=None,
        description=(
            "Explicit reviewed assertion to enrich; original content and supplied scope must match."
        ),
    )
    occurrence_id: UUID | None = Field(
        default=None,
        description=(
            "Stable ID of a source occurrence; reuse for exact delivery retries across batches. "
            "A new ID is not proof of independent verification."
        ),
    )
    supersedes_id: UUID | None = None
    # IDs returned by commit_knowledge_artifact; the assertion describes those artifacts.
    artifact_ids: list[UUID] = Field(default_factory=list, max_length=8)
    temporal: TemporalInput | None = Field(
        default=None,
        description=(
            "Optional structured configuration/preference/fact evidence. Omit for decisions, "
            "procedures and rejected options; preserve their content and rationale directly. "
            "For observed/corrected state, assertion kind must match identity.state_type."
        ),
    )

    @field_validator("sources")
    @classmethod
    def screen_sources(cls, sources: list[SourceInput]) -> list[SourceInput]:
        if cls.screens_secrets:
            for source in sources:
                for value in (str(source.url), source.title, source.publisher):
                    secret = detect_secret(value) if value else None
                    if secret:
                        raise ValueError(f"suspected {secret} in source; store only a reference")
        return sources

    @field_validator("provenance", "temporal")
    @classmethod
    def screen_nested(cls, value: Any) -> Any:
        if cls.screens_secrets and value:
            entries = value if isinstance(value, list) else [value]
            if any_string([entry.model_dump(mode="json") for entry in entries], detect_secret):
                raise ValueError(PROHIBITED_VALUE)
        return value

    @model_validator(mode="after")
    def validate_semantics(self) -> "AssertionInput":
        if self.target_assertion_id and (self.temporal or self.supersedes_id):
            raise ValueError(
                "explicit enrichment target cannot be used with temporal evidence or supersession"
            )
        if self.temporal:
            if self.occurrence_id:
                raise ValueError("temporal evidence uses evidence_key instead of occurrence_id")
            if any(
                value and not 2 <= value.year <= 9998
                for value in (self.valid_from, self.valid_to, self.observed_at)
            ):
                raise ValueError("temporal dates must have years from 2 through 9998")
            if self.supersedes_id:
                raise ValueError("temporal corrections use corrects_key, never supersedes_id")
            if self.temporal.mode in {"snapshot", "change", "correction", "historical"}:
                expected = {
                    "configuration": {AssertionKind.CONFIGURATION},
                    "preference": {AssertionKind.PREFERENCE},
                    "fact": {AssertionKind.USER_FACT, AssertionKind.EXTERNAL_FACT},
                }
                if self.kind not in expected[self.temporal.identity.state_type]:
                    raise ValueError("state evidence kind must match identity.state_type")
                if self.temporal_role == "historical" and self.temporal.mode != "historical":
                    raise ValueError("historical recollection must use temporal.mode=historical")
        for value in (self.content, *self.topics) if type(self).screens_secrets else ():
            secret = detect_secret(value)
            if secret:
                raise ValueError(f"suspected {secret}; store only a reference to the secret")
        if self.valid_from and self.valid_to and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be later than valid_from")
        object.__setattr__(self, "topics", list(dict.fromkeys(self.topics)))
        # One provenance row per URL: a repeated URL would violate the database constraint.
        unique_sources: dict[str, SourceInput] = {}
        for source in self.sources:
            prior = unique_sources.get(str(source.url))
            if prior is None:
                unique_sources[str(source.url)] = source
                continue
            for name in ("title", "publisher", "retrieved_at"):
                if name not in source.model_fields_set:
                    continue
                if name in prior.model_fields_set and getattr(prior, name) != getattr(source, name):
                    raise ValueError("conflicting metadata for the same source URL")
                setattr(prior, name, getattr(source, name))
        object.__setattr__(self, "sources", list(unique_sources.values()))
        object.__setattr__(self, "artifact_ids", list(dict.fromkeys(self.artifact_ids)))
        if self.status is AssertionStatus.SUPERSEDED and self.supersedes_id:
            raise ValueError("a new correction cannot itself be submitted as superseded")
        if self.evidence_state == "verified" and (
            not self.last_verified_at
            or not (self.sources or any(p.kind != "unknown" for p in self.provenance))
        ):
            raise ValueError("verified evidence needs a verification date and provenance")
        states = {
            AssertionKind.PLAN: {"proposed", "active", "completed", "cancelled"},
            AssertionKind.OPEN_QUESTION: {"unresolved", "resolved"},
        }
        if self.workflow_state and self.workflow_state not in states.get(self.kind, set()):
            raise ValueError("workflow state does not apply to this assertion kind")
        return self

    def receipt_payload(self) -> dict[str, Any]:
        # Preserve the v0007 canonical payload for historical temporal/correction receipts.
        excluded = {
            name
            for name in ("claim_key", "occurrence_id", "target_assertion_id")
            if getattr(self, name) is None
        }
        return self.model_dump(mode="json", exclude=excluded)

    @property
    def normalized_content(self) -> str:
        return normalize_content(self.content)

    @property
    def stable_hash(self) -> str:
        return content_hash(self.normalized_content)


class StoredAssertion(AssertionInput):
    """Rebuilt from storage, where the rules of the time it was written screened it."""

    screens_secrets: ClassVar[bool] = False


class ReviewedTemporalAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assertion_id: UUID
    expected_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence: AssertionInput


class SourceView(BaseModel):
    url: str
    title: str | None = None
    publisher: str | None = None
    retrieved_at: datetime | None = None


class ArtifactRef(BaseModel):
    """What an assertion shows of a linked artifact; the content is read separately."""

    id: UUID
    filename: str
    media_type: str
    size_bytes: int
    description: str | None = None


class AssertionView(KnowledgeMetadata):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    claim_key: UUID | None = None
    content: str
    kind: AssertionKind
    origin: AssertionOrigin
    status: AssertionStatus
    confidence: float
    topics: list[str]
    sensitivity: Sensitivity
    valid_from: datetime | None
    valid_to: datetime | None
    observed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    last_confirmed_at: datetime
    confirmation_count: int
    supersedes_id: UUID | None
    embedding_state: EmbeddingState
    sources: list[SourceView] = Field(default_factory=list)
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    revision: int = 1
    usage: UsageView = Field(default_factory=UsageView)
    # Populated by get_knowledge; search remains a lightweight evidence discovery operation.
    temporal_identities: list[StateIdentity] = Field(default_factory=list)
    temporal_identities_truncated: bool = False


class RejectedItem(BaseModel):
    index: int
    code: str
    message: str
    reason: str = "other"
    field: str | None = None


class CommitCounts(BaseModel):
    inserted: int = 0
    confirmed_existing: int = 0
    enriched_updated: int = 0
    superseded: int = 0
    possible_conflicts: int = 0
    rejected: int = 0
    embedding_pending: int = 0


class CommitItem(BaseModel):
    """What the commit did with one accepted item. Holds no assertion content."""

    # Position among all submitted items, as in `rejected_items`.
    index: int
    assertion_id: UUID
    outcome: Literal["inserted", "confirmed_existing", "enriched_updated"]
    superseded_id: UUID | None = None
    conflict_ids: list[UUID] = Field(default_factory=list)
    # Submitted fields that differ from the existing record and were not applied to it.
    ignored_fields: list[str] = Field(default_factory=list)
    evidence_key: str | None = None
    evidence_outcome: Literal["inserted", "replayed"] | None = None
    identity_basis: Literal["scoped", "unscoped_text", "claim_key", "explicit_target"] | None = None
    occurrence_outcome: Literal["inserted", "replayed"] | None = None
    # The record's stored status when the batch committed. Null in results stored before it was
    # reported.
    status: AssertionStatus | None = None
    # The record that now stands in place of a superseded one. Null unless stored history names
    # exactly one.
    successor_id: UUID | None = None


class CommitResult(BaseModel):
    batch_id: UUID
    counts: CommitCounts
    assertion_ids: list[UUID] = Field(default_factory=list)
    # Empty in results that were stored before per-item outcomes existed.
    items: list[CommitItem] = Field(default_factory=list)
    # The only records worth reading after this commit: those that kept stored values instead of
    # submitted ones, matched a record that is not current, matched by text alone, replayed a
    # receipt, or created a possible conflict. Empty means nothing needs readback.
    readback_ids: list[UUID] = Field(default_factory=list)
    conflict_ids: list[UUID] = Field(default_factory=list)
    rejected_items: list[RejectedItem] = Field(default_factory=list)


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kinds: list[AssertionKind] = Field(default_factory=list, max_length=12)
    origins: list[AssertionOrigin] = Field(default_factory=list, max_length=5)
    statuses: list[AssertionStatus] = Field(
        default_factory=lambda: [AssertionStatus.CURRENT], max_length=4
    )
    topics: list[Topic] = Field(default_factory=list, max_length=16)
    sensitivities: list[Sensitivity] = Field(default_factory=list, max_length=3)
    minimum_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    valid_at: Timestamp | None = None
    created_after: Timestamp | None = None
    created_before: Timestamp | None = None
    context_id: UUID | None = None
    facet: str | None = Field(default=None, max_length=80)
    evidence_states: list[EvidenceState] = Field(default_factory=list, max_length=4)
    temporal_roles: list[TemporalRole] = Field(default_factory=list, max_length=3)
    workflow_states: list[WorkflowState] = Field(default_factory=list, max_length=6)
    review_due: bool = False


class SearchHit(BaseModel):
    assertion: AssertionView
    # Rank position only. It is not a similarity or a confidence.
    score: float = Field(ge=0.0)
    # Membership in the selected text candidate channel: strict/question ("text"),
    # prefix/relaxed ("partial"), or no channel support ("semantic").
    # Not evidence of factual relevance or of zero shared words.
    match: Literal["text", "partial", "semantic"] = "semantic"


class SearchPage(BaseModel):
    results: list[SearchHit]
    next_cursor: str | None = None
    embedding_degraded: bool = False
    # The selected lexical stage across the query before pagination, not answer confidence.
    # "none" indicates no lexical support, not absence of relevant stored knowledge.
    support: Literal["matched", "partial", "none"] = "none"


class CandidateMatch(BaseModel):
    """A stored assertion that may already say what a candidate says."""

    id: UUID
    # The first characters of the stored content; `truncated` tells whether more follows.
    content: str
    truncated: bool = False
    kind: AssertionKind
    status: AssertionStatus
    context_id: UUID | None = None
    facet: str | None = None
    claim_key: UUID | None = None
    # True for identical original text only. It is not proof of claim identity.
    exact: bool = False
    # Cosine similarity of the embeddings; null when the match was found by words only.
    similarity: float | None = Field(default=None, ge=-1.0, le=1.0)


class CandidateError(BaseModel):
    code: str
    message: str


class CandidateCheck(BaseModel):
    # Position of the candidate in the request.
    index: int
    matches: list[CandidateMatch] = Field(default_factory=list)
    identity_ambiguous: bool = False
    # Set when the candidate could not be checked; the other candidates are unaffected.
    error: CandidateError | None = None


class CandidateCheckPage(BaseModel):
    results: list[CandidateCheck]
    embedding_degraded: bool = False


class ProblemDetail(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str | None = None
    errors: list[dict[str, Any]] | None = None
