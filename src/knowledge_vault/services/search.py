import hashlib
import json
import re
import time
from itertools import zip_longest
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    and_,
    case,
    cast,
    exists,
    false,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import raiseload, selectinload

from knowledge_vault.config import Settings
from knowledge_vault.domain.enums import (
    AssertionKind,
    AssertionOrigin,
    AssertionStatus,
    EmbeddingState,
    Sensitivity,
)
from knowledge_vault.domain.maintenance import KnowledgeMetadata, Purpose, UsageView
from knowledge_vault.domain.models import (
    ArtifactRef,
    AssertionView,
    CandidateCheck,
    CandidateCheckPage,
    CandidateError,
    CandidateMatch,
    SearchFilters,
    SearchHit,
    SearchPage,
    SourceView,
)
from knowledge_vault.domain.normalization import content_hash, normalize_content
from knowledge_vault.domain.secrets import detect_secret
from knowledge_vault.domain.temporal import StateIdentity
from knowledge_vault.embeddings.base import EmbeddingProvider
from knowledge_vault.observability.metrics import (
    SEARCH_CANDIDATES,
    SEARCH_LATENCY,
    SEARCH_REQUESTS,
    SEARCH_RESULTS,
    USAGE_EVENTS,
)
from knowledge_vault.persistence.embedding_space import awaiting_rebuild
from knowledge_vault.persistence.tables import AssertionRow, TemporalEvidenceRow, TopicAliasRow
from knowledge_vault.services.cursors import Cursor, CursorCodec, InvalidCursorError
from knowledge_vault.services.errors import InvalidRequestError, NotFoundError
from knowledge_vault.services.identifiers import (
    Spelling,
    distinctive_identifiers,
    exact_before_conflicting,
    protected_identifiers,
    replace_with_exact,
    spelling,
    whole_token_pattern,
)
from knowledge_vault.services.maintenance import UsageService
from knowledge_vault.services.ranking import RankedItem, reciprocal_rank_fusion

# Enrichment can attach more sources over time; responses stay bounded.
_MAX_SOURCES_PER_VIEW = 32

# Bounds of a candidate check: candidates per call, matches per candidate, and how much of a
# stored assertion is returned. Together they cap the response at a few thousand words.
MAX_CHECK_CANDIDATES = 50
MAX_CHECK_MATCHES = 5
_CHECK_EXCERPT_CHARS = 400
_MAX_CANDIDATE_CHARS = 16_000
# Words-only matching, used when embeddings are unavailable, reads this much of a candidate.
_LEXICAL_CANDIDATE_CHARS = 1_000
# ...and accepts a stored assertion that contains at least this share (2/5) of its words.
_LEXICAL_SHARE_NUMERATOR = 2
_LEXICAL_SHARE_DENOMINATOR = 5
# A candidate is compared with assertions a client could still confirm, refine or supersede.
_CHECKED_STATUSES = (
    AssertionStatus.CURRENT,
    AssertionStatus.UNCERTAIN,
    AssertionStatus.DISPUTED,
)

_QUESTION_TERMS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "choosing",
        "current",
        "did",
        "do",
        "does",
        "exact",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "jak",
        "jaka",
        "jakie",
        "jaki",
        "jaką",
        "matters",
        "of",
        "on",
        "or",
        "preferuje",
        "the",
        "to",
        "tried",
        "user",
        "użytkownik",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "worked",
        "для",
        "как",
        "какие",
        "какой",
        "пользователю",
        "что",
    }
)
_QUESTION_VERB_FORMS = {"purchase": "purchased", "require": "requires", "select": "selected"}


def _question_subject_query(query: str) -> str | None:
    """Keep subject terms conjunctive when a plain question has no strict text hits."""
    if '"' in query or re.search(r"\b(?:AND|OR|NOT)\b|(?:^|\s)-\w", query):
        return None
    if "?" not in query and not re.match(
        r"(?i)^(?:what|which|who|why|how|when|where|jak|jaki|jaka|jakie|jaką|что|какой)\b",
        query,
    ):
        return None
    terms: list[str] = []
    for term in re.findall(r"[^\W_]+(?:[.-][^\W_]+)*", query.casefold()):
        if len(term) >= 2 and term not in _QUESTION_TERMS and term not in terms:
            terms.append(term)
    if not 2 <= len(terms) <= 8:
        return None
    return " ".join(_QUESTION_VERB_FORMS.get(term, term) for term in terms)


def _multilingual_prefix_query(query: str) -> str | None:
    """Bounded, approximate discovery for non-ASCII questions with no other text hits."""
    if "?" not in query or not any(ord(char) > 127 for char in query):
        return None
    if '"' in query or re.search(r"\b(?:AND|OR|NOT)\b|(?:^|\s)-\w", query):
        return None
    terms = re.findall(r"[^\W_]+", query.casefold())
    prefixes = dict.fromkeys(
        term[:5] for term in terms if len(term) >= 5 and term not in _QUESTION_TERMS
    )
    if len(prefixes) != 1:
        return None
    return " | ".join(f"{prefix}:*" for prefix in prefixes)


# A short keyword query that matches nothing as written may match by word beginnings. Longer
# queries are excluded: any one of many common words would bring unrelated records along.
_RELAXED_MAX_TERMS = 3
_PREFIX_CHARS = 5
# A question that matched nothing stays without text results (ADR 0008).
_QUESTION_START = re.compile(
    r"(?i)^(?:what|which|who|why|how|when|where|jak|jaki|jaka|jakie|jaką|что|чем|кто|как|какой|"
    r"какая|какое|какие|какую|где|когда|почему|сколько)\b"
)
# Weaker evidence than a full match: it lifts a semantic candidate and does not override it.
_RELAXED_TEXT_WEIGHT = 0.2
# A quoted phrase is consumed whole, so that a hyphen inside it excludes nothing.
_EXCLUSION = re.compile(r'(?:^|(?<=\s))-(?:"([^"]+)"|([^\s"]+))|"[^"]*"')


def _split_exclusions(query: str) -> tuple[str, list[str]]:
    """Separate `-word` and `-"a phrase"` from the text to be searched for."""
    excluded: list[str] = []

    def take(found: re.Match[str]) -> str:
        term = found[1] or found[2]
        if term is None:
            return found[0]
        if re.search(r"\w", term):
            excluded.append(term)
        return " "

    remainder = " ".join(_EXCLUSION.sub(take, query).split())
    return remainder, excluded


def _relaxed_prefix_query(query: str) -> str | None:
    """Match any of a few word beginnings; never for identifiers or explicit query syntax."""
    if _QUESTION_START.match(query):
        return None
    if '"' in query or any(char.isdigit() for char in query) or _split_exclusions(query)[1]:
        return None
    if re.search(r"(?i)(?:^|\s)(?:AND|OR|NOT)(?:\s|$)", query):
        return None
    terms = [
        term
        for term in dict.fromkeys(re.findall(r"[^\W_]+", query.casefold()))
        if len(term) >= 2 and term not in _QUESTION_TERMS
    ]
    if not 1 <= len(terms) <= _RELAXED_MAX_TERMS:
        return None
    prefixes = dict.fromkeys(t[:_PREFIX_CHARS] for t in terms if len(t) >= _PREFIX_CHARS)
    return " | ".join(f"{prefix}:*" for prefix in prefixes) or None


def _explicit_syntax(query: str) -> bool:
    """A quoted phrase or an operator states what a result must hold; no fallback relaxes it."""
    return '"' in query or re.search(r"(?:^|\s)(?:AND|OR|NOT)(?:\s|$)", query) is not None


def _spells(identifier: str) -> ColumnElement[bool]:
    """The record has this exact spelling as a whole token."""
    # The full-text index narrows to the case-folded matches; the pattern keeps exact ones.
    return and_(
        AssertionRow.search_vector.op("@@")(func.phraseto_tsquery("simple", identifier)),
        AssertionRow.content.regexp_match(whole_token_pattern(identifier)),
    )


def _candidate_error(candidate: object) -> CandidateError | None:
    if not isinstance(candidate, str) or not candidate.strip():
        return CandidateError(
            code="invalid_candidate", message="a candidate must be non-empty text"
        )
    if len(candidate) > _MAX_CANDIDATE_CHARS or "\x00" in candidate:
        return CandidateError(
            code="invalid_candidate",
            message=f"a candidate must have at most {_MAX_CANDIDATE_CHARS} characters and no NUL",
        )
    secret = detect_secret(candidate)
    if secret:
        return CandidateError(
            code="secret_detected",
            message=f"suspected {secret}; a secret value must not be submitted or stored",
        )
    return None


def _match(row: AssertionRow, *, exact: bool, similarity: float | None) -> CandidateMatch:
    return CandidateMatch(
        id=row.id,
        content=row.content[:_CHECK_EXCERPT_CHARS],
        truncated=len(row.content) > _CHECK_EXCERPT_CHARS,
        kind=AssertionKind(row.kind),
        status=AssertionStatus(row.status),
        context_id=row.context_id,
        facet=row.facet,
        claim_key=row.claim_key,
        exact=exact,
        similarity=similarity,
    )


# Part of the cursor's query hash for queries whose ordering depends on spelling, so that a cursor
# from a ranking without that rule is refused instead of silently skipping records, and the reverse.
_IDENTIFIER_RANKING = "exact-case-2"
# Records selected only by an identifier the query names, when no words matched. An identifier in
# more records than this does not single out an answer. They go after the first
# `_IDENTIFIER_AFTER` results, which therefore never change: the answer may not repeat it.
_IDENTIFIER_MAX_RECORDS = 5
_IDENTIFIER_AFTER = 5


def _query_hash(query: str, filters: SearchFilters, identifiers: list[str] | None = None) -> str:
    hashed: dict[str, object] = {"query": query, "filters": filters.model_dump(mode="json")}
    if identifiers:
        hashed["ranking"] = _IDENTIFIER_RANKING
    value = json.dumps(hashed, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def assertion_view(row: AssertionRow, *, include_related: bool = True) -> AssertionView:
    return AssertionView(
        **{name: getattr(row, name) for name in KnowledgeMetadata.model_fields},
        revision=row.revision,
        id=row.id,
        claim_key=row.claim_key,
        content=row.content,
        kind=AssertionKind(row.kind),
        origin=AssertionOrigin(row.origin),
        status=AssertionStatus(row.status),
        confidence=row.confidence,
        topics=row.topics,
        sensitivity=Sensitivity(row.sensitivity),
        valid_from=row.valid_from,
        valid_to=row.valid_to,
        observed_at=row.observed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_confirmed_at=row.last_confirmed_at,
        confirmation_count=row.confirmation_count,
        supersedes_id=row.supersedes_id,
        embedding_state=EmbeddingState(row.embedding_state),
        sources=[
            SourceView(
                url=source.url,
                title=source.title,
                publisher=source.publisher,
                retrieved_at=source.retrieved_at,
            )
            for source in (
                sorted(row.sources, key=lambda source: source.url)[:_MAX_SOURCES_PER_VIEW]
                if include_related
                else []
            )
        ],
        artifacts=[
            ArtifactRef(
                id=artifact.id,
                filename=artifact.filename,
                media_type=artifact.media_type,
                size_bytes=artifact.size_bytes or 0,
                description=artifact.description,
            )
            for artifact in (
                sorted(row.artifacts, key=lambda artifact: str(artifact.id))
                if include_related
                else []
            )
        ],
    )


def _conflicts(found: Spelling) -> bool:
    """Whether an exact record could be owed a place above this one."""
    return found.level is not None and found.level < 2


def _by_position(ordered: list[UUID]) -> list[RankedItem[UUID]]:
    """The score is a rank position only, and has to fall with position for cursors."""
    return [RankedItem(ident, 1.0 / (60 + position)) for position, ident in enumerate(ordered, 1)]


class SearchService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings,
        embedder: EmbeddingProvider | None,
    ) -> None:
        self._sessions = sessions
        self._settings = settings
        self._embedder = embedder
        self._cursors = CursorCodec(settings.token_pepper or "development-only-cursor-key")

    @staticmethod
    def filtered(filters: SearchFilters) -> Select[tuple[AssertionRow]]:
        statement = select(AssertionRow)
        conditions = [AssertionRow.confidence >= filters.minimum_confidence]
        if filters.kinds:
            conditions.append(AssertionRow.kind.in_(filters.kinds))
        if filters.origins:
            conditions.append(AssertionRow.origin.in_(filters.origins))
        if filters.statuses:
            conditions.append(AssertionRow.status.in_(filters.statuses))
        if filters.topics:
            conditions.append(AssertionRow.topics.overlap(filters.topics))
        if filters.sensitivities:
            conditions.append(AssertionRow.sensitivity.in_(filters.sensitivities))
        if filters.valid_at:
            conditions.extend(
                [
                    or_(
                        AssertionRow.valid_from.is_(None),
                        AssertionRow.valid_from <= filters.valid_at,
                    ),
                    or_(AssertionRow.valid_to.is_(None), AssertionRow.valid_to > filters.valid_at),
                ]
            )
        if filters.created_after:
            conditions.append(AssertionRow.created_at >= filters.created_after)
        if filters.created_before:
            conditions.append(AssertionRow.created_at < filters.created_before)
        if filters.context_id:
            conditions.append(AssertionRow.context_id == filters.context_id)
        if filters.facet:
            conditions.append(AssertionRow.facet == filters.facet)
        for field, values in (
            ("evidence_state", filters.evidence_states),
            ("temporal_role", filters.temporal_roles),
            ("workflow_state", filters.workflow_states),
        ):
            if values:
                conditions.append(getattr(AssertionRow, field).in_(values))
        if filters.review_due:
            conditions.append(AssertionRow.review_after <= func.now())
        return statement.where(and_(*conditions))

    @staticmethod
    def _exact_identifiers(
        base: Select[tuple[AssertionRow]],
        identifiers: list[str],
        tsquery: ColumnElement[Any],
        query_vector: list[float] | None,
        embedding_identity: str,
    ) -> Select[tuple[AssertionRow]]:
        """Records in scope that contain a requested spelling exactly, as a whole token.

        Those with no other casing of a requested identifier come first, so a limit cannot spend
        itself on mixed records while one with only the asked spelling is left out.
        """
        matches = [_spells(identifier) for identifier in identifiers]
        order: list[ColumnElement[Any]] = [
            func.ts_rank_cd(AssertionRow.search_vector, tsquery).desc()
        ]
        if query_vector is not None:
            # A vector from another model is not comparable with the query's.
            distance = case(
                (
                    AssertionRow.embedding_model == embedding_identity,
                    AssertionRow.embedding.cosine_distance(query_vector),
                )
            )
            order.insert(0, distance.asc().nulls_last())
        mixed = []
        for folded in dict.fromkeys(identifier.lower() for identifier in identifiers):
            spelled = [identifier for identifier in identifiers if identifier.lower() == folded]
            # Plain string functions first: the patterns run only on a record that still has
            # these characters after the asked spellings are taken out of it.
            rest: Any = AssertionRow.content
            for identifier in spelled:
                rest = func.replace(rest, identifier, " ")
            asked = [
                func.regexp_count(AssertionRow.content, whole_token_pattern(identifier))
                for identifier in spelled
            ]
            any_case = func.regexp_count(AssertionRow.content, whole_token_pattern(folded), 1, "i")
            remains = func.strpos(func.lower(rest), folded) > 0
            mixed.append(case((remains, any_case > sum(asked[1:], asked[0])), else_=false()))
        return base.where(or_(*matches)).order_by(or_(*mixed), *order, AssertionRow.id)

    async def _named_records(
        self,
        session: AsyncSession,
        base: Select[tuple[AssertionRow]],
        identifiers: list[str],
        tsquery: ColumnElement[Any],
        query_vector: list[float] | None,
    ) -> list[AssertionRow]:
        """The few records that spell a rare requested identifier exactly, closest first.

        The other words of a question need not occur in the record that answers it.
        """
        rare: set[UUID] = set()
        for identifier in identifiers:
            # Unordered and bounded: a common identifier must not cost a sort of all its records.
            rows = list(
                await session.scalars(
                    base.where(_spells(identifier)).limit(_IDENTIFIER_MAX_RECORDS + 1)
                )
            )
            if len(rows) <= _IDENTIFIER_MAX_RECORDS:
                rare.update(row.id for row in rows)
        if not rare:
            return []
        statement = self._exact_identifiers(
            base.where(AssertionRow.id.in_(rare)),
            identifiers,
            tsquery,
            query_vector,
            self._settings.embedding_identity,
        )
        return list(await session.scalars(statement.limit(_IDENTIFIER_MAX_RECORDS)))

    async def search(
        self,
        query: str,
        filters: SearchFilters | None = None,
        *,
        limit: int = 20,
        cursor: str | None = None,
        purpose: Purpose = "normal",
        event_id: UUID | None = None,
        principal: str = "retrieval",
        include_related: bool = True,
    ) -> SearchPage:
        started = time.perf_counter()
        query = " ".join(query.split())
        if not query or len(query) > 2000 or "\x00" in query:
            raise InvalidRequestError(
                "query must contain 1 through 2000 characters and no NUL characters"
            )
        if not 1 <= limit <= self._settings.max_page_size:
            raise InvalidRequestError(f"limit must be between 1 and {self._settings.max_page_size}")
        effective_filters = filters or SearchFilters()
        identifiers = protected_identifiers(_split_exclusions(query)[0])
        query_hash = _query_hash(query, effective_filters, identifiers)
        boundary = self._cursors.decode(cursor) if cursor else None
        if boundary and boundary.query_hash != query_hash:
            raise InvalidCursorError("cursor does not belong to this query and filter set")

        async with self._sessions() as alias_session:
            aliases = {
                a: c
                for a, c in (
                    await alias_session.execute(
                        select(TopicAliasRow.alias, TopicAliasRow.canonical).limit(1000)
                    )
                ).all()
            }
        topic_values = set(effective_filters.topics)
        for alias, canonical in aliases.items():
            if alias in topic_values or canonical in topic_values:
                topic_values.update((alias, canonical))
        expanded = effective_filters.model_copy(update={"topics": sorted(topic_values)})
        base = self.filtered(expanded)
        if not include_related:
            base = base.options(raiseload("*"))
        # An exclusion restricts every channel: semantic ranking would otherwise bring the
        # excluded records straight back.
        semantic_query, excluded = _split_exclusions(query)
        for term in excluded:
            base = base.where(
                ~AssertionRow.search_vector.op("@@")(func.phraseto_tsquery("simple", term))
            )
        candidate_limit = min(max(limit * 5, 50), 250)
        lexical_query = query
        if query.casefold() in aliases:
            lexical_query = query + " OR " + aliases[query.casefold()]
        elif query.casefold() in aliases.values():
            lexical_query = " OR ".join(
                [query, *[a for a, c in aliases.items() if c == query.casefold()]]
            )
        tsquery = func.websearch_to_tsquery("simple", lexical_query)
        text_statement = (
            base.add_columns(func.ts_rank_cd(AssertionRow.search_vector, tsquery).label("rank"))
            .where(AssertionRow.search_vector.op("@@")(tsquery))
            .order_by(func.ts_rank_cd(AssertionRow.search_vector, tsquery).desc(), AssertionRow.id)
            .limit(candidate_limit)
        )
        degraded = False
        query_vector: list[float] | None = None
        if self._embedder and self._settings.embeddings_enabled:
            try:
                query_vector = (await self._embedder.embed([semantic_query or query]))[0]
            except Exception:
                degraded = True
        else:
            degraded = True

        async with self._sessions() as session:
            text_rows = list((await session.execute(text_statement)).tuples().all())
            strict_count = len(text_rows)
            fallback_count = 0
            text_stage = "strict" if text_rows else "none"
            if not text_rows and (question_query := _question_subject_query(lexical_query)):
                question_tsquery = func.websearch_to_tsquery("simple", question_query)
                question_statement = (
                    base.add_columns(
                        func.ts_rank_cd(AssertionRow.search_vector, question_tsquery).label("rank")
                    )
                    .where(AssertionRow.search_vector.op("@@")(question_tsquery))
                    .order_by(
                        func.ts_rank_cd(AssertionRow.search_vector, question_tsquery).desc(),
                        AssertionRow.id,
                    )
                    .limit(candidate_limit)
                )
                text_rows = list((await session.execute(question_statement)).tuples().all())
                fallback_count = len(text_rows)
                if text_rows:
                    text_stage = "question"
            if not text_rows and (prefix_query := _multilingual_prefix_query(query)):
                alternate = func.to_tsquery("simple", prefix_query)
                statement = (
                    base.add_columns(
                        func.ts_rank_cd(AssertionRow.search_vector, alternate).label("rank")
                    )
                    .where(AssertionRow.search_vector.op("@@")(alternate))
                    .order_by(
                        func.ts_rank_cd(AssertionRow.search_vector, alternate).desc(),
                        AssertionRow.id,
                    )
                    .limit(candidate_limit)
                )
                text_rows = list((await session.execute(statement)).tuples().all())
                fallback_count += len(text_rows)
                if text_rows:
                    text_stage = "prefix"
            relaxed_count = 0
            if not text_rows and (relaxed_query := _relaxed_prefix_query(query)):
                relaxed = func.to_tsquery("simple", relaxed_query)
                statement = (
                    base.add_columns(
                        func.ts_rank_cd(AssertionRow.search_vector, relaxed).label("rank")
                    )
                    .where(AssertionRow.search_vector.op("@@")(relaxed))
                    .order_by(
                        func.ts_rank_cd(AssertionRow.search_vector, relaxed).desc(),
                        AssertionRow.id,
                    )
                    .limit(candidate_limit)
                )
                text_rows = list((await session.execute(statement)).tuples().all())
                relaxed_count = len(text_rows)
                if text_rows:
                    text_stage = "relaxed"
            named: list[AssertionRow] = []
            if (
                not text_rows
                and not _explicit_syntax(query)
                and (wanted := distinctive_identifiers(query, identifiers))
                and (
                    named := await self._named_records(session, base, wanted, tsquery, query_vector)
                )
            ):
                text_stage = "identifier"
            vector_rows: list[tuple[AssertionRow, float]] = []
            if query_vector is not None:
                distance = AssertionRow.embedding.cosine_distance(query_vector)
                vector_statement = (
                    base.add_columns(distance.label("distance"))
                    .where(
                        AssertionRow.embedding_state == EmbeddingState.READY,
                        AssertionRow.embedding.is_not(None),
                        # Vectors from another model or inference contract live in a different
                        # space; ignore them until the rebuild has replaced them.
                        AssertionRow.embedding_model == self._settings.embedding_identity,
                    )
                    .order_by(distance, AssertionRow.id)
                    .limit(candidate_limit)
                )
                vector_rows = list((await session.execute(vector_statement)).tuples().all())
                # Say so when records in scope are missing from semantic ranking altogether.
                stale = base.where(awaiting_rebuild(self._settings.embedding_identity)).limit(1)
                degraded = await session.scalar(stale) is not None
            # Neither channel above distinguishes case. When what they found conflicts with a
            # requested spelling, the records that have it are selected directly, so that a
            # candidate limit cannot hide them.
            pooled = {row.id: row for row, _ in [*text_rows, *vector_rows]}
            pooled.update({row.id: row for row in named})
            spellings = {ident: spelling(row.content, identifiers) for ident, row in pooled.items()}
            exact_rows: list[AssertionRow] = []
            if any(_conflicts(found) for found in spellings.values()):
                exact_statement = self._exact_identifiers(
                    base, identifiers, tsquery, query_vector, self._settings.embedding_identity
                )
                exact_rows = list(
                    await session.scalars(
                        exact_statement.where(AssertionRow.id.not_in(list(pooled))).limit(
                            candidate_limit // 2
                        )
                    )
                )

        SEARCH_CANDIDATES.labels(source="strict").observe(strict_count)
        SEARCH_CANDIDATES.labels(source="question").observe(fallback_count)
        SEARCH_CANDIDATES.labels(source="relaxed").observe(relaxed_count)
        SEARCH_CANDIDATES.labels(source="vector").observe(len(vector_rows))
        SEARCH_CANDIDATES.labels(source="overlap").observe(
            len({row.id for row, _ in text_rows} & {row.id for row, _ in vector_rows})
        )

        rows_by_id: dict[UUID, AssertionRow] = {row.id: row for row, _ in text_rows}
        rows_by_id.update({row.id: row for row, _ in vector_rows})
        text_match: Literal["text", "partial"] = (
            "text" if text_stage in ("strict", "question") else "partial"
        )
        support: Literal["matched", "partial", "none"] = "none"
        # A query of exclusions alone asks for nothing, so no word can support a result.
        if text_rows and semantic_query:
            support = "matched" if text_match == "text" else "partial"
        text_ids = [row.id for row, _ in text_rows]
        vector_ids = [row.id for row, _ in vector_rows]
        fused = (
            reciprocal_rank_fusion(text_ids, vector_ids, text_weight=_RELAXED_TEXT_WEIGHT)
            if text_stage == "relaxed"
            else reciprocal_rank_fusion(text_ids, vector_ids)
        )
        named_ids = [row.id for row in named]
        if named:
            rows_by_id.update({row.id: row for row in named})
            support = "partial"
            SEARCH_CANDIDATES.labels(source="identifier").observe(len(named))
            order = [item.item for item in fused]
            head = order[:_IDENTIFIER_AFTER]
            moved = [ident for ident in named_ids if ident not in head]
            tail = [ident for ident in order[_IDENTIFIER_AFTER:] if ident not in moved]
            fused = _by_position([*head, *moved, *tail])
        downgraded: set[UUID] = set()
        added: set[UUID] = set()
        displaced = 0
        if identifiers:
            # Recovered records take the places of weaker ones, so the number of candidates is
            # what the text and vector channels produced, never more.
            for row in exact_rows:
                rows_by_id[row.id] = row
                spellings[row.id] = spelling(row.content, identifiers)
            candidates, entered = replace_with_exact(
                [item.item for item in fused], [row.id for row in exact_rows], spellings
            )
            added.update(entered)
            displaced = len(entered)
            ordered = exact_before_conflicting(candidates, spellings)
            if ordered != [item.item for item in fused]:
                fused = _by_position(ordered)
            # A case-folded match is approximate: it must not read as exact evidence.
            downgraded = {ident for ident, found in spellings.items() if found.wrong_only}
            if support == "matched" and set(text_ids) <= downgraded:
                support = "partial"
            if added and support == "none":
                support = "partial"
            SEARCH_CANDIDATES.labels(source="exact").observe(len(added))
        if boundary:
            fused = [
                item
                for item in fused
                if (item.score < boundary.score)
                or (item.score == boundary.score and str(item.item) > str(boundary.assertion_id))
            ]
        page_items = fused[: limit + 1]
        has_more = len(page_items) > limit
        page_items = page_items[:limit]
        matched_ids = set(text_ids) if semantic_query else set()
        results = [
            SearchHit(
                assertion=assertion_view(rows_by_id[item.item], include_related=include_related),
                score=item.score,
                match=(
                    ("partial" if item.item in downgraded else text_match)
                    if item.item in matched_ids
                    else "partial"
                    if item.item in added or item.item in named_ids
                    else "semantic"
                ),
            )
            for item in page_items
        ]
        if self._settings.search_diagnostics:
            self._log_diagnostics(
                semantic_query or query,
                stage=text_stage,
                support=support,
                degraded=degraded,
                text_ids=text_ids,
                vector_rows=vector_rows,
                page_ids=[item.item for item in page_items],
                identifiers=len(identifiers),
                candidates=len(fused) if not boundary else None,
                exact_added=len(added),
                displaced=displaced,
                page_spelling=[
                    found.level if (found := spellings.get(item.item)) else None
                    for item in page_items
                ]
                if identifiers
                else [],
            )
        await self._account(
            [hit.assertion for hit in results],
            purpose=purpose,
            event_id=event_id,
            principal=principal,
            operation="search",
        )
        next_cursor = None
        if has_more and page_items:
            final = page_items[-1]
            next_cursor = self._cursors.encode(Cursor(query_hash, final.score, final.item))
        SEARCH_LATENCY.labels(mode="text" if query_vector is None else "hybrid").observe(
            time.perf_counter() - started
        )
        SEARCH_REQUESTS.labels(
            request="page" if cursor else "search",
            mode="text" if query_vector is None else "hybrid",
            degraded="yes" if degraded else "no",
            empty="yes" if not results else "no",
        ).inc()
        SEARCH_RESULTS.observe(len(results))
        return SearchPage(
            results=results,
            next_cursor=next_cursor,
            embedding_degraded=degraded,
            support=support,
        )

    def _log_diagnostics(
        self,
        query: str,
        *,
        stage: str,
        support: str,
        degraded: bool,
        text_ids: list[UUID],
        vector_rows: list[tuple[AssertionRow, float]],
        page_ids: list[UUID],
        identifiers: int,
        candidates: int | None,
        exact_added: int,
        displaced: int,
        page_spelling: list[int | None],
    ) -> None:
        """Opt-in ranking explanation: counts and positions, never text, vectors or ids."""
        text_ranks = {ident: rank for rank, ident in enumerate(text_ids, start=1)}
        vector_ranks = {
            row.id: (rank, round(float(distance), 3))
            for rank, (row, distance) in enumerate(vector_rows, start=1)
        }
        truncates = getattr(self._embedder, "truncates", None)
        structlog.get_logger().info(
            "search_diagnostics",
            text_stage=stage,
            support=support,
            degraded=degraded,
            text_candidates=len(text_ids),
            vector_candidates=len(vector_rows),
            text_vector_overlap=len(set(text_ids) & {row.id for row, _ in vector_rows}),
            # Candidates ranked for the first page, including the exact ones that replaced others.
            candidates=candidates,
            identifiers=identifiers,
            exact_added=exact_added,
            displaced=displaced,
            # Per returned position: spelling precedence, or null for unrelated records.
            page_spelling=page_spelling,
            embedding_identity=self._settings.embedding_identity,
            query_truncated=truncates(query) if truncates else None,
            # Per returned position: text rank, vector rank, cosine distance.
            ranks=[
                (text_ranks.get(ident), *vector_ranks.get(ident, (None, None)))
                for ident in page_ids
            ],
        )

    async def check_candidates(
        self,
        candidates: list[str],
        *,
        limit: int = 3,
        min_similarity: float = 0.65,
    ) -> CandidateCheckPage:
        """Find, for each planned assertion, the stored assertions closest to it.

        Nothing is written and nothing is merged: the caller decides whether a candidate is
        already stored, refines a record, or replaces one. An unusable candidate gets an error
        of its own and never fails the others.
        """
        started = time.perf_counter()
        if not 1 <= len(candidates) <= MAX_CHECK_CANDIDATES:
            raise InvalidRequestError(
                f"provide 1 through {MAX_CHECK_CANDIDATES} candidates per call"
            )
        if not 1 <= limit <= MAX_CHECK_MATCHES:
            raise InvalidRequestError(f"limit must be between 1 and {MAX_CHECK_MATCHES}")
        if not 0.0 <= min_similarity <= 1.0:
            raise InvalidRequestError("min_similarity must be between 0 and 1")

        errors = [_candidate_error(candidate) for candidate in candidates]
        usable = [index for index, error in enumerate(errors) if error is None]
        hashes = {index: content_hash(normalize_content(candidates[index])) for index in usable}

        vectors: dict[int, list[float]] = {}
        degraded = not (self._embedder and self._settings.embeddings_enabled)
        if usable and self._embedder and not degraded:
            try:
                embedded = await self._embedder.embed([candidates[index] for index in usable])
                vectors = dict(zip(usable, embedded, strict=True))
                degraded = False
            except Exception:
                degraded = True

        results: list[CandidateCheck] = []
        identity = self._settings.embedding_identity
        async with self._sessions() as session:
            stale = bool(vectors) and bool(
                await session.scalar(
                    select(
                        exists().where(
                            AssertionRow.status.in_(_CHECKED_STATUSES), awaiting_rebuild(identity)
                        )
                    )
                )
            )
            degraded = degraded or stale
            if stale or not vectors:
                # Words are matched once per candidate. From the eleventh of a call PostgreSQL
                # may give the prepared statement a generic plan, which parses the candidate
                # again for every record. Compiling a plan costs more than it saves here.
                await session.execute(text("SET LOCAL plan_cache_mode = force_custom_plan"))
                await session.execute(text("SET LOCAL jit = off"))
            for index, error in enumerate(errors):
                if error is not None:
                    results.append(CandidateCheck(index=index, error=error))
                    continue
                matches: list[CandidateMatch] = []
                same_hash = list(
                    await session.scalars(
                        select(AssertionRow)
                        .where(AssertionRow.content_hash == hashes[index])
                        .order_by(
                            (AssertionRow.content == candidates[index]).desc(), AssertionRow.id
                        )
                        .limit(limit + 1)
                    )
                )
                for row in same_hash[:limit]:
                    identical = row.content == candidates[index]
                    matches.append(
                        _match(row, exact=identical, similarity=1.0 if identical else None)
                    )
                near = select(AssertionRow).where(
                    AssertionRow.status.in_(_CHECKED_STATUSES),
                    AssertionRow.content_hash != hashes[index],
                )
                semantic: list[CandidateMatch] = []
                if index in vectors:
                    distance = AssertionRow.embedding.cosine_distance(vectors[index])
                    rows = (
                        await session.execute(
                            near.add_columns(distance.label("distance"))
                            .where(
                                AssertionRow.embedding_state == EmbeddingState.READY,
                                AssertionRow.embedding.is_not(None),
                                AssertionRow.embedding_model == identity,
                                distance <= 1.0 - min_similarity,
                            )
                            .order_by(distance, AssertionRow.id)
                            .limit(limit)
                        )
                    ).tuples()
                    semantic = [
                        _match(row, exact=False, similarity=round(1.0 - float(found), 3))
                        for row, found in rows
                    ]
                lexical: list[CandidateMatch] = []
                if index not in vectors or stale:
                    # Without a query vector every record is matched by words. During a rebuild
                    # only the records semantic ranking cannot see are, so that a near duplicate
                    # is not reported as absent.
                    searched = near
                    if index in vectors:
                        searched = near.where(awaiting_rebuild(identity))
                    # Rank by how many distinct words a stored assertion shares with the
                    # candidate, and require a fair share of them: term frequency would let a
                    # long record full of common words outrank the one that says the same thing.
                    excerpt = candidates[index][:_LEXICAL_CANDIDATE_CHARS]
                    words = func.tsvector_to_array(func.to_tsvector("simple", excerpt))
                    any_word = cast(
                        func.replace(cast(func.plainto_tsquery("simple", excerpt), Text), "&", "|"),
                        TSQUERY,
                    )
                    stored_word = func.unnest(
                        func.tsvector_to_array(AssertionRow.search_vector)
                    ).column_valued("word")
                    shared = (
                        select(func.count()).where(stored_word == func.any(words)).scalar_subquery()
                    )
                    rows_by_words = (
                        await session.scalars(
                            searched.where(
                                AssertionRow.search_vector.op("@@")(any_word),
                                shared * _LEXICAL_SHARE_DENOMINATOR
                                >= func.cardinality(words) * _LEXICAL_SHARE_NUMERATOR,
                            )
                            .order_by(shared.desc(), AssertionRow.id)
                            .limit(limit)
                        )
                    ).all()
                    lexical = [_match(row, exact=False, similarity=None) for row in rows_by_words]
                # Alternate the two sources so that neither one crowds the other out of `limit`.
                for pair in zip_longest(lexical, semantic):
                    matches.extend(match for match in pair if match is not None)
                results.append(
                    CandidateCheck(
                        index=index, matches=matches[:limit], identity_ambiguous=len(same_hash) > 1
                    )
                )
        SEARCH_LATENCY.labels(mode="check_text" if degraded else "check").observe(
            time.perf_counter() - started
        )
        return CandidateCheckPage(results=results, embedding_degraded=degraded)

    async def get(
        self,
        assertion_id: UUID,
        *,
        purpose: Purpose = "normal",
        event_id: UUID | None = None,
        principal: str = "retrieval",
    ) -> AssertionView:
        async with self._sessions() as session:
            row = await session.scalar(
                select(AssertionRow)
                .options(selectinload(AssertionRow.sources))
                .where(AssertionRow.id == assertion_id)
            )
            identities = list(
                await session.scalars(
                    select(
                        TemporalEvidenceRow.payload["temporal"]["identity"].label("state_identity")
                    )
                    .where(TemporalEvidenceRow.assertion_id == assertion_id)
                    .distinct()
                    .order_by("state_identity")
                    .limit(33)
                )
            )
        if not row:
            raise NotFoundError("assertion was not found")
        view = assertion_view(row)
        view.temporal_identities = [
            StateIdentity.model_validate(value) for value in identities[:32]
        ]
        view.temporal_identities_truncated = len(identities) > 32
        await self._account(
            [view], purpose=purpose, event_id=event_id, principal=principal, operation="fetch"
        )
        return view

    async def _account(
        self,
        views: list[AssertionView],
        *,
        purpose: Purpose,
        event_id: UUID | None,
        principal: str,
        operation: str,
    ) -> None:
        if purpose not in {"normal", "maintenance"}:
            raise InvalidRequestError("invalid retrieval purpose")
        usage = UsageService(self._sessions)
        ids = [v.id for v in views]
        try:
            if purpose == "normal" and self._settings.usage_tracking_enabled:
                await usage.record(ids, event_id=event_id, principal=principal, operation=operation)
            recorded = await usage.views(ids)
            for view in views:
                view.usage = recorded.get(view.id, UsageView())
        except Exception:
            # Operational failure is content-free and never turns a valid read into a failure.
            USAGE_EVENTS.labels(outcome="failed").inc()
            for view in views:
                view.usage = UsageView(available=False)
