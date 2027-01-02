"""Find assertions that the current embedding identity cannot yet search."""

from sqlalchemy import ColumnElement, and_, bindparam, exists, or_

from knowledge_vault.persistence.tables import AssertionRow, EmbeddingJobRow


def awaiting_rebuild(identity: str) -> ColumnElement[bool]:
    """Rows left behind by a change of embedding identity.

    Either their vector belongs to another space, or only a job of another identity, which no
    current worker claims, was ever going to embed them. Ordinary pending work does not match.
    """
    job = EmbeddingJobRow.assertion_id == AssertionRow.id
    model = AssertionRow.embedding_model
    # Written into the statement, not sent as a parameter. A prepared statement may switch to a
    # generic plan, which cannot know that hardly any record is outside the identity and reads
    # the whole table.
    current = bindparam(None, identity, type_=model.type, literal_execute=True)
    return and_(
        # "Is distinct from", written as ranges and a NULL test so that the index answers it: a
        # healthy vault has nothing outside the current identity and must not be read in full.
        or_(model < current, model > current, model.is_(None)),
        or_(
            AssertionRow.embedding.is_not(None),
            and_(
                exists().where(job, EmbeddingJobRow.model != current),
                ~exists().where(job, EmbeddingJobRow.model == current),
            ),
        ),
    )
