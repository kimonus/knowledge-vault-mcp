"""Separate the legacy text fingerprint from claim identity."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_ingestion_identity"
down_revision = "0007_usage_analytics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Old staged payloads have already lost field-presence information. Drain them with
    # the old application or explicitly abort them before switching writers.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM flush_parts p JOIN flush_batches b ON b.id=p.batch_id
                   WHERE b.state='open') THEN
            RAISE EXCEPTION 'drain or abort open staged batches before upgrading';
        END IF;
    END $$""")
    op.add_column(
        "flush_batches",
        sa.Column("request_digest_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "temporal_evidence",
        sa.Column("payload_digest_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.drop_constraint("assertions_content_hash_key", "assertions", type_="unique")
    op.create_index("ix_assertions_content_hash", "assertions", ["content_hash"])
    op.add_column("assertions", sa.Column("claim_key", sa.UUID(), nullable=True))
    op.create_unique_constraint("assertions_claim_key_key", "assertions", ["claim_key"])
    op.create_table(
        "ingestion_occurrences",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "assertion_id",
            sa.UUID(),
            sa.ForeignKey("assertions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("diagnostics", postgresql.JSONB(), nullable=False),
    )
    op.create_index(
        "ix_ingestion_occurrences_assertion_id", "ingestion_occurrences", ["assertion_id"]
    )


def downgrade() -> None:
    # Open staged parts also contain v0008-only fields and presence information.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM flush_parts p JOIN flush_batches b ON b.id=p.batch_id
                   WHERE b.state='open') THEN
            RAISE EXCEPTION 'drain or abort open staged batches before downgrading';
        END IF;
    END $$""")
    # Do not silently discard scoped claims to recreate historical global uniqueness.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM assertions GROUP BY content_hash HAVING count(*) > 1) THEN
            RAISE EXCEPTION 'cannot restore global uniqueness; restore a verified pre-upgrade backup';
        END IF;
    END $$""")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM ingestion_occurrences) OR EXISTS (SELECT 1 FROM assertions WHERE claim_key IS NOT NULL)
           OR EXISTS (SELECT 1 FROM flush_batches WHERE request_digest IS NOT NULL AND request_digest_version=2)
           OR EXISTS (SELECT 1 FROM temporal_evidence WHERE payload_digest_version=2) THEN
            RAISE EXCEPTION 'new identity or receipt data exists; restore verified backup instead';
        END IF;
    END $$""")
    op.drop_column("temporal_evidence", "payload_digest_version")
    op.drop_column("flush_batches", "request_digest_version")
    op.drop_table("ingestion_occurrences")
    op.drop_constraint("assertions_claim_key_key", "assertions", type_="unique")
    op.drop_column("assertions", "claim_key")
    op.drop_index("ix_assertions_content_hash", table_name="assertions")
    op.create_unique_constraint("assertions_content_hash_key", "assertions", ["content_hash"])
