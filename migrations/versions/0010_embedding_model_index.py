"""Index the embedding identity so that the rebuild check need not read every record."""

import sqlalchemy as sa
from alembic import op

revision = "0010_embedding_model_index"
down_revision = "0009_schema_compatibility"
branch_labels = None
depends_on = None

# An index changes nothing an application reads or writes (ADR 0016).
OLDEST_COMPATIBLE_REVISION = "0009_schema_compatibility"


def upgrade() -> None:
    op.create_index("ix_assertions_embedding_model", "assertions", ["embedding_model"])
    op.execute(
        sa.text(
            "INSERT INTO schema_compatibility (revision, oldest_compatible_revision) "
            "VALUES (:revision, :floor)"
        ).bindparams(revision=revision, floor=OLDEST_COMPATIBLE_REVISION)
    )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM schema_compatibility WHERE revision = :revision").bindparams(
            revision=revision
        )
    )
    op.drop_index("ix_assertions_embedding_model", table_name="assertions")
