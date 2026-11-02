"""轻量结构升级。

项目仍用 ``create_all`` 建表，它只建缺失的表、不补缺失的列。
这里在启动时补上后加的列，旧库升级时不会因为一句 “no such column” 直接起不来。

列类型按数据库方言替换占位符，SQLite 与 PostgreSQL 用同一份声明。
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

DIALECT_TYPES: dict[str, dict[str, str]] = {
    "sqlite": {"timestamp": "DATETIME", "boolean": "BOOLEAN"},
    "postgresql": {"timestamp": "TIMESTAMP WITH TIME ZONE", "boolean": "BOOLEAN"},
}

# 表名 -> 需要保证存在的列（DDL 片段，含方言占位符）
EXPECTED_COLUMNS: dict[str, dict[str, str]] = {
    "batches": {
        "workspace_id": "VARCHAR(36)",
        "created_by": "VARCHAR(36)",
        "engine": "VARCHAR(24) DEFAULT 'rules'",
        "engine_model": "VARCHAR(120)",
        "engine_note": "TEXT",
        "source_feed_id": "VARCHAR(36)",
        "reused_units": "INTEGER DEFAULT 0",
        "stale_units": "INTEGER DEFAULT 0",
    },
    "source_assets": {
        "relative_path": "VARCHAR(700)",
    },
    "users": {
        "is_active": "%(boolean)s DEFAULT TRUE",
        "is_platform_admin": "%(boolean)s DEFAULT FALSE",
    },
    "workspaces": {
        "description": "TEXT DEFAULT ''",
        "is_active": "%(boolean)s DEFAULT TRUE",
        "created_by": "VARCHAR(36)",
    },
    "auth_sessions": {
        "workspace_id": "VARCHAR(36)",
    },
    "invitations": {
        "user_id": "VARCHAR(36)",
    },
    "quality_issues": {
        "resolved_by": "VARCHAR(36)",
        "resolved_at": "%(timestamp)s",
    },
    "deliveries": {
        "created_by": "VARCHAR(36)",
        "revoked_at": "%(timestamp)s",
        "revoked_by": "VARCHAR(36)",
        "revoke_message": "TEXT",
    },
    "jobs": {
        "dedupe_key": "VARCHAR(160)",
    },
}

INDEXES = {
    "ix_batches_workspace_id": (
        "CREATE INDEX IF NOT EXISTS ix_batches_workspace_id ON batches (workspace_id)"
    ),
}


def _render(ddl: str, dialect: str) -> str:
    return ddl % DIALECT_TYPES.get(dialect, DIALECT_TYPES["sqlite"])


def upgrade_schema(engine: Engine) -> list[str]:
    """返回本次实际执行的升级动作，便于启动日志核对。"""
    applied: list[str] = []
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    dialect = engine.dialect.name

    for table, columns in EXPECTED_COLUMNS.items():
        if table not in existing_tables:
            continue
        present = {column["name"] for column in inspector.get_columns(table)}
        for name, ddl in columns.items():
            if name in present:
                continue
            with engine.begin() as connection:
                connection.execute(
                    text(f"ALTER TABLE {table} ADD COLUMN {name} {_render(ddl, dialect)}")
                )
            applied.append(f"{table}.{name}")

    if applied:
        with engine.begin() as connection:
            for statement in INDEXES.values():
                connection.execute(text(statement))
        logger.info("已补充数据库字段：%s", ", ".join(applied))

    return applied
