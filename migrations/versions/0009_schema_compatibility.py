"""Record which older applications may run against a newer schema."""

import sqlalchemy as sa
from alembic import op

revision = "0009_schema_compatibility"
down_revision = "0008_ingestion_identity"
branch_labels = None
depends_on = None

# The oldest schema head whose application may read and write on this schema. Every later
# revision declares its own value, never older than the previous one (ADR 0016).
OLDEST_COMPATIBLE_REVISION = "0008_ingestion_identity"


def upgrade() -> None:
    op.create_table(
        "schema_compatibility",
        sa.Column("revision", sa.String(32), primary_key=True),
        sa.Column("oldest_compatible_revision", sa.String(32), nullable=False),
    )
    op.execute(
        sa.text(
            "INSERT INTO schema_compatibility (revision, oldest_compatible_revision) "
            "VALUES (:revision, :floor)"
        ).bindparams(revision=revision, floor=OLDEST_COMPATIBLE_REVISION)
    )


def downgrade() -> None:
    op.drop_table("schema_compatibility")
