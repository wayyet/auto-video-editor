"""迁移 006 在 PostgreSQL 上的幂等与结构验证(隔离测试库)。"""

from __future__ import annotations

import psycopg

from db.migrations import MIGRATIONS, apply_migrations_to_db


def _tables(uri: str) -> set[str]:
    with psycopg.connect(uri) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )
            return {row[0] for row in cur.fetchall()}


def test_history_catalog_migration_is_idempotent(isolated_postgres_db):
    uri = isolated_postgres_db()
    # 工厂已跑过一次迁移
    assert apply_migrations_to_db(uri=uri) == []
    assert apply_migrations_to_db(uri=uri) == []

    tables = _tables(uri)
    for table in (
        "workflow_history_runs",
        "workflow_history_artifacts",
        "workflow_history_sources",
        "workflow_history_import_batches",
        "workflow_history_import_items",
    ):
        assert table in tables

    with psycopg.connect(uri) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version FROM app_schema_migrations ORDER BY version")
            versions = [row[0] for row in cur.fetchall()]
            assert versions == [m.version for m in MIGRATIONS]
            # 迁移 006 不创建 Saver 表
            assert "checkpoints" not in tables
            # 约束与索引存在
            cur.execute(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'public.workflow_history_runs'::regclass"
            )
            names = {row[0] for row in cur.fetchall()}
            assert "workflow_history_runs_thread_id_check" in names
            cur.execute(
                "SELECT indexname FROM pg_indexes "
                "WHERE tablename = 'workflow_history_runs'"
            )
            indexes = {row[0] for row in cur.fetchall()}
            assert "idx_workflow_history_runs_created" in indexes
