"""Bounded, content-free hourly MCP usage aggregates."""

import sqlalchemy as sa
from alembic import op

revision = "0007_usage_analytics"
down_revision = "0006_temporal_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "observability_installation",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "installed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("id = 1", name="ck_observability_installation_singleton"),
    )
    op.execute("INSERT INTO observability_installation (id) VALUES (1)")
    op.create_index(
        "ix_assertion_usage_retrieval_rank",
        "assertion_usage",
        [sa.text("retrieval_count DESC"), "assertion_id"],
        postgresql_where=sa.text("retrieval_count > 0"),
    )
    op.create_index(
        "ix_assertion_usage_use_rank",
        "assertion_usage",
        [sa.text("use_count DESC"), "assertion_id"],
        postgresql_where=sa.text("use_count > 0"),
    )
    op.create_table(
        "usage_hourly",
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("operation", sa.String(80), primary_key=True),
        sa.Column("family", sa.String(16), primary_key=True),
        sa.Column("outcome", sa.String(16), primary_key=True),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("count > 0", name="ck_usage_hourly_count"),
        sa.CheckConstraint(
            "family IN ('chatgpt','codex','copilot','dashboard','automation','other','unknown')",
            name="ck_usage_hourly_family",
        ),
        sa.CheckConstraint("outcome IN ('ok','rejected','error')", name="ck_usage_hourly_outcome"),
    )
    op.create_table(
        "security_hourly",
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("category", sa.String(32), primary_key=True),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("count > 0", name="ck_security_hourly_count"),
        sa.CheckConstraint(
            "category IN ('unauthorized','forbidden','rate_limited','oversized',"
            "'sensitive_attempt','sensitive_success','deletion_attempt','deletion_success',"
            "'invalid_host','invalid_origin','authenticated','missing_credentials',"
            "'invalid_credentials','secret_rejection')",
            name="ck_security_hourly_category",
        ),
    )
    op.create_table(
        "client_hourly",
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("client", sa.String(48), primary_key=True),
        sa.Column("family", sa.String(16), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("count > 0", name="ck_client_hourly_count"),
        sa.CheckConstraint(
            "client ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$'", name="ck_client_hourly_name"
        ),
        sa.CheckConstraint(
            "family IN ('chatgpt','codex','copilot','dashboard','automation','other','unknown')",
            name="ck_client_hourly_family",
        ),
    )
    op.create_table(
        "ingestion_hourly",
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("outcome", sa.String(32), primary_key=True),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("count > 0", name="ck_ingestion_hourly_count"),
        sa.CheckConstraint(
            "outcome IN ('inserted','confirmed_existing','enriched_updated','superseded','rejected')",
            name="ck_ingestion_hourly_outcome",
        ),
    )
    op.create_table(
        "ingestion_analytics_receipts",
        sa.Column("batch_id", sa.UUID(), primary_key=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_ingestion_analytics_receipts_recorded_at",
        "ingestion_analytics_receipts",
        ["recorded_at"],
    )
    op.create_table(
        "artifact_ingestion_hourly",
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("outcome", sa.String(16), primary_key=True),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("count > 0", name="ck_artifact_ingestion_count"),
        sa.CheckConstraint(
            "outcome IN ('stored','duplicate')", name="ck_artifact_ingestion_outcome"
        ),
    )
    op.create_table(
        "artifact_analytics_receipts",
        sa.Column("artifact_id", sa.UUID(), primary_key=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_artifact_analytics_receipts_recorded_at", "artifact_analytics_receipts", ["recorded_at"]
    )


def downgrade() -> None:
    op.drop_table("artifact_analytics_receipts")
    op.drop_table("artifact_ingestion_hourly")
    op.drop_table("ingestion_analytics_receipts")
    op.drop_table("ingestion_hourly")
    op.drop_table("security_hourly")
    op.drop_table("client_hourly")
    op.drop_table("usage_hourly")
    op.drop_table("observability_installation")
    op.drop_index("ix_assertion_usage_use_rank", table_name="assertion_usage")
    op.drop_index("ix_assertion_usage_retrieval_rank", table_name="assertion_usage")
