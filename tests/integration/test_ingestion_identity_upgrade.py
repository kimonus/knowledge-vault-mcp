"""Disposable PostgreSQL migration and fail-closed rollback tests."""

from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration


def test_0008_preserves_legacy_and_refuses_lossy_downgrade(postgres_url, monkeypatch):
    admin_url = postgres_url.replace("postgresql+psycopg://", "postgresql://")
    name = "kv_identity_upgrade_" + uuid4().hex[:10]
    url = admin_url.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setenv("KNOWLEDGE_VAULT_DATABASE_URL", url)
    monkeypatch.setenv("KNOWLEDGE_VAULT_ENVIRONMENT", "test")
    cfg = Config("alembic.ini")
    ident = uuid4()
    staged = uuid4()

    def stage(conn):
        conn.execute(
            """INSERT INTO flush_batches(id,principal_id,idempotency_hash,declared_parts,
            declared_items,state,expires_at)
            VALUES (%s,'test-user',%s,1,1,'open',now()+interval '1 hour')""",
            (staged, "b" * 64),
        )
        conn.execute(
            """INSERT INTO flush_parts(id,batch_id,part_number,payload_hash,item_count,payload)
            VALUES (%s,%s,1,%s,1,'[]'::jsonb)""",
            (uuid4(), staged, "c" * 64),
        )

    try:
        command.upgrade(cfg, "0007_usage_analytics")
        with psycopg.connect(url) as conn:
            conn.execute(
                """
                INSERT INTO assertions(id,content,normalized_content,content_hash,kind,origin,
                  status,confidence,topics,sensitivity,confirmation_count,embedding_state,
                  created_at,updated_at,last_confirmed_at)
                VALUES (%s,'Synthetic legacy claim','synthetic legacy claim',%s,'configuration',
                  'user','uncertain',0.3,ARRAY['fixture'],'private',2,'disabled',now(),now(),now())
                """,
                (ident, "a" * 64),
            )
            before = conn.execute("SELECT row_to_json(a)::jsonb FROM assertions a").fetchall()
            stage(conn)
        with pytest.raises(DBAPIError, match="drain or abort open staged batches before upgrading"):
            command.upgrade(cfg, "head")
        with psycopg.connect(url) as conn:
            conn.execute("DELETE FROM flush_batches WHERE id=%s", (staged,))
        command.upgrade(cfg, "head")
        command.check(cfg)
        with psycopg.connect(url) as conn:
            assert (
                conn.execute(
                    "SELECT row_to_json(a)::jsonb - 'claim_key' FROM assertions a"
                ).fetchall()
                == before
            )
        with psycopg.connect(url) as conn:
            stage(conn)
        with pytest.raises(
            DBAPIError, match="drain or abort open staged batches before downgrading"
        ):
            command.downgrade(cfg, "0007_usage_analytics")
        with psycopg.connect(url) as conn:
            conn.execute("DELETE FROM flush_batches WHERE id=%s", (staged,))
        command.downgrade(cfg, "0007_usage_analytics")
        command.upgrade(cfg, "head")
        with psycopg.connect(url) as conn:
            conn.execute("UPDATE assertions SET claim_key=%s WHERE id=%s", (uuid4(), ident))
        with pytest.raises(DBAPIError, match="new identity or receipt data exists"):
            command.downgrade(cfg, "0007_usage_analytics")
        with psycopg.connect(url) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
                "0010_embedding_model_index",  # the refused downgrade rolls back as a whole
            )
            assert conn.execute("SELECT count(*) FROM assertions").fetchone() == (1,)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
