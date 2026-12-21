"""Lab-only server-side candidate retrieval. Never imported by product runtime.

Projection v1 contains tokens derived independently from each canonical assertion;
no links, inferred entity identity, labels, or mutations to canonical data.
"""

import re
from dataclasses import dataclass
from math import ceil
from uuid import UUID

from sqlalchemy import Column, MetaData, String, Table, case, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from knowledge_vault.domain.models import SearchFilters
from knowledge_vault.persistence.tables import AssertionRow as A
from knowledge_vault.services.ranking import reciprocal_rank_fusion
from knowledge_vault.services.search import (
    _QUESTION_TERMS,
    SearchService,
    _multilingual_prefix_query,
    _question_subject_query,
)

P = Table(
    "kv_c_projection_v1",
    MetaData(),
    Column("id", PG_UUID, primary_key=True),
    Column("cues", ARRAY(String)),
    Column("topic_cues", ARRAY(String)),
    Column("identifiers", ARRAY(String)),
)
STOP = _QUESTION_TERMS | frozenset(
    [
        "i",
        "my",
        "me",
        "chose",
        "choose",
        "selected",
        "why",
        "option",
        "project",
        "что",
        "я",
        "и",
        "почему",
        "по",
        "какой",
        "причине",
        "проект",
        "остановился",
        "выбрал",
        "выбрали",
        "какая",
        "какую",
        "który",
        "którą",
        "które",
        "do",
        "projektu",
        "wybrałem",
        "wybrałam",
        "dlaczego",
        "model",
    ]
)
ID = re.compile(
    r"(?<![\w./-])(?=[A-Za-z0-9._/-]*[A-Za-z])(?=[A-Za-z0-9._/-]*\d)[A-Za-z0-9]+(?:[./_-][A-Za-z0-9]+)*(?![\w/-])"
)


def identifiers(text: str) -> list[str]:
    return list(dict.fromkeys(ID.findall(text)))


def cues(text: str) -> list[str]:
    # Prefix is a deliberately approximate morphology feature, not a lemma or entity.
    return list(
        dict.fromkeys(
            w[:5] if len(w) >= 5 else w
            for w in re.findall(r"[^\W\d_]+", text.casefold())
            if len(w) >= 3 and w not in STOP
        )
    )


def explicit_query(q: str) -> str | None:
    if '"' not in q and not re.search(r"\b(?:AND|OR|NOT)\b|(?:^|\s)-\w", q):
        return None
    if q.count('"') % 2 or "(" in q or ")" in q or (identifiers(q) and " OR " in q):
        raise ValueError("unsupported experimental Boolean expression")
    # Only rewrite outside quoted phrases. PostgreSQL websearch handles OR and unary minus.
    parts = q.split('"')
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"\bAND\b", " ", parts[i])
        parts[i] = re.sub(r"\bNOT\s+", "-", parts[i])
    return '"'.join(parts)


@dataclass
class Result:
    text: list[UUID]
    semantic: list[UUID]
    ranked: list[UUID]
    sql: int
    degraded: bool
    literal_matches: list[UUID]

    @property
    def pool(self) -> set[UUID]:
        return set(self.text + self.semantic)


def base(filters: SearchFilters):
    # Exact canonical filtering, reused from SearchService. Projection never authorizes a row.
    return SearchService.filtered(filters).with_only_columns(A.id)


def retrieve(conn, q, vector, filters, model, arm="baseline", *, depth=50, aliases=None):
    """Two channels, <=2*depth raw rows. Sync SQL component, not MCP response."""
    if not 1 <= depth <= 50 or not 1 <= len(q) <= 2000:
        raise ValueError("experimental query/depth bound")
    # Caller supplies a snapshot of the explicitly registered topic-alias map, never inferred.
    aliases = aliases or {}
    topic_values = set(filters.topics)
    for alias, canonical in aliases.items():
        if alias in topic_values or canonical in topic_values:
            topic_values.update((alias, canonical))
    scoped = base(filters.model_copy(update={"topics": sorted(topic_values)}))
    count = 0

    def run(statement):
        nonlocal count
        count += 1
        return list(conn.scalars(statement))

    def fts(statement, ts, n):
        return run(
            statement.where(A.search_vector.op("@@")(ts))
            .order_by(func.ts_rank_cd(A.search_vector, ts).desc(), A.id)
            .limit(n)
        )

    protected = identifiers(q) if arm != "baseline" else []
    explicit = explicit_query(q) if arm != "baseline" else None
    joined = False
    if explicit is not None:
        # Restrict explicit semantics to source content, not inferred cues/topics.
        original = func.to_tsvector("simple", A.content)
        scoped = scoped.where(original.op("@@")(func.websearch_to_tsquery("simple", explicit)))
    if protected and explicit is not None:
        # Do not silently relax mixed identifier/Boolean semantics.
        raise ValueError("unsupported experimental mixed identifier expression")
    if protected and explicit is None:
        scoped = scoped.join(P, P.c.id == A.id).where(P.c.identifiers.contains(protected))
        joined = True
        if q.strip() in protected:
            literal = run(scoped.order_by((A.kind == "decision").desc(), A.id).limit(depth))
            return Result(literal, [], literal, count, vector is None, literal)
    lexical_query = explicit if explicit is not None else q
    if explicit is None and not protected:
        if q.casefold() in aliases:
            lexical_query = q + " OR " + aliases[q.casefold()]
        elif q.casefold() in aliases.values():
            lexical_query = " OR ".join([q, *[a for a, c in aliases.items() if c == q.casefold()]])
    text = fts(scoped, func.websearch_to_tsquery("simple", lexical_query), depth)
    if not text and (fallback := _question_subject_query(lexical_query)):
        text = fts(scoped, func.websearch_to_tsquery("simple", fallback), depth)
    if not text and explicit is None and (fallback := _multilingual_prefix_query(q)):
        text = fts(scoped, func.to_tsquery("simple", fallback), depth)

    words = cues(q)[:8]
    if (
        arm in {"morph", "topic", "intent"}
        and explicit is None
        and not protected
        and len(text) < 10
        and words
    ):
        # Only relax one cue, never unrestricted OR for long input. For two terms,
        # one matching prefix may be a discovery candidate, never support.
        joined_scope = scoped if joined else scoped.join(P, P.c.id == A.id)
        content_count = sum(case((P.c.cues.contains([w]), 1), else_=0) for w in words)
        if arm in {"topic", "intent"}:
            combined = sum(
                case((P.c.cues.contains([w]), 2), (P.c.topic_cues.contains([w]), 1), else_=0)
                for w in words
            )
            count_match = sum(
                case((P.c.cues.contains([w]) | P.c.topic_cues.contains([w]), 1), else_=0)
                for w in words
            )
        else:
            combined = content_count
            count_match = content_count
        required = max(1, ceil(len(words) * 0.6) if len(words) >= 3 else len(words) - 1)
        rank = [combined.desc(), content_count.desc()]
        if vector is not None:
            safe_distance = case(
                (
                    (A.embedding_state == "ready") & (A.embedding_model == model),
                    A.embedding.cosine_distance(vector),
                ),
                else_=None,
            )
            rank.append(safe_distance.asc().nulls_last())
        relaxed = run(
            joined_scope.where(count_match >= required)
            .order_by(*rank, A.id)
            .limit(depth - len(text))
        )
        text = list(dict.fromkeys(text + relaxed))
    semantic = []
    if vector is not None:
        distance = A.embedding.cosine_distance(vector)
        semantic = run(
            scoped.where(
                A.embedding_state == "ready", A.embedding.is_not(None), A.embedding_model == model
            )
            .order_by(distance, A.id)
            .limit(depth)
        )
    fused = [x.item for x in reciprocal_rank_fusion(text, semantic)]
    return Result(text, semantic, fused, count, vector is None, [])


def rerank(conn, q, result, filters):
    """Fixed-pool soft signal; membership unchanged; unknown type never excluded."""
    if (
        not re.search(r"(?i)\b(?:choose|chose|selected|выбрал\w*|выбрали|wybra\w*)\b", q)
        or not result.ranked
    ):
        return result.ranked
    kinds = dict(
        conn.execute(
            SearchService.filtered(filters)
            .with_only_columns(A.id, A.kind)
            .where(A.id.in_(result.ranked))
        ).all()
    )
    # Gentle 4-position boost, not a categorical ordering or completion signal.
    return [
        x
        for i, x in sorted(
            enumerate(result.ranked),
            key=lambda t: (t[0] - 4 * (kinds.get(t[1]) == "decision"), t[0]),
        )
    ]
