# api/alembic/env.py
"""
Alembic migration environment for the InsightX METADATA database only.

Design notes
────────────
* Scope: the application metadata DB (PostgreSQL). The customer/target
  datasources InsightX queries at runtime are NEVER migrated here — they are
  introspected read-only elsewhere in the app.

* Driver: Alembic runs with the SYNC psycopg2 driver even though the app runs
  on asyncpg. Migrations are a one-shot deploy step, and psycopg2 handles
  multi-statement scripts, `DO $$ ... $$` blocks, Apache AGE session commands
  (`LOAD 'age'`, `SET search_path`) and `CREATE EXTENSION` cleanly. The runtime
  application is unaffected (it keeps using asyncpg).

* URL: taken from application settings (single source of truth), with the async
  driver swapped for the sync one — no credentials live in alembic.ini.

* Autogenerate safety guards (so a future `--autogenerate` never proposes a
  destructive change against the hand-written / extension-managed objects):
    - Apache AGE lives in the `ag_catalog` schema, and each graph in a schema
      named after it (`insightx_schema_graph`) → only `public` is reflected.
    - The pgvector HNSW indexes (and any raw-SQL object not present in the ORM
      metadata) are never dropped — see `include_object`.
    - `m3_table_embeddings.embedding` and `kg_column_embeddings.embedding` are
      `vector(1024)` in the DB but mapped as TEXT in the ORM (pgvector ops run
      via raw SQL) → their type is never diffed, so autogenerate can never emit
      a destructive `ALTER ... TYPE TEXT`. See `_PGVECTOR_TEXT_COLUMNS`.
"""
from __future__ import annotations

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool

# ── Make the `app` package importable when alembic is invoked from api/ ───────
_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

from app.core.config import settings  # noqa: E402
from app.db.base import Base          # noqa: E402
import app.db.models                  # noqa: E402,F401  — imported for side effect: populates Base.metadata

# ── Alembic config / logging ─────────────────────────────────────────────────
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _sync_url(url: str) -> str:
    """Swap async drivers for their sync equivalents for migration time."""
    return url.replace("+asyncpg", "+psycopg2").replace("+aiosqlite", "")


DB_URL = _sync_url(settings.database_url)

# Index / constraint names the ORM actually defines — used to leave raw,
# hand-written objects (e.g. the HNSW vector index) untouched by autogenerate.
_MD_INDEX_NAMES = {ix.name for t in target_metadata.tables.values() for ix in t.indexes}
_MD_CONSTRAINT_NAMES = {
    c.name for t in target_metadata.tables.values() for c in t.constraints if c.name is not None
}


# Columns that exist in the database but are deliberately NOT mapped on their
# ORM model, so autogenerate must never propose dropping them. The thumbs-down
# detail (0030) is written through a Core construct only, because a mapped
# nullable column is named in every ORM INSERT — see NL_QUERY_FEEDBACK in
# app/db/models/nl_query.py.
_CORE_ONLY_COLUMNS = {
    ("nl_query_history", "feedback_reasons"),
    ("nl_query_history", "feedback_comment"),
    ("nl_query_history", "feedback_at"),
    # 0031 — curator review of thumbs-down feedback (app/modules/feedback_review/).
    ("nl_query_history", "feedback_review_status"),
    ("nl_query_history", "feedback_reviewed_by"),
    ("nl_query_history", "feedback_reviewed_at"),
    ("nl_query_history", "feedback_review_note"),
    ("nl_query_history", "feedback_review_refs"),
    # 0032 — per-stage model choices (app/core/llm_stages.py); every LLM call
    # reads TenantModelConfig, so the column must stay unmapped.
    ("tenant_model_config", "stage_models"),
}


def include_name(name, type_, parent_names):
    # Reflect only the public schema — keeps Apache AGE's `ag_catalog` out of diffs.
    if type_ == "schema":
        return name in (None, "public")
    return True


def include_object(obj, name, type_, reflected, compare_to):
    schema = getattr(obj, "schema", None)
    if schema not in (None, "public"):
        return False
    if type_ == "table" and name == "alembic_version":
        return False
    # Never DROP raw objects that exist in the DB but not in the ORM metadata
    # (reflected + no metadata counterpart) — e.g. the pgvector HNSW index.
    if reflected and compare_to is None:
        if type_ == "column" and (obj.table.name, name) in _CORE_ONLY_COLUMNS:
            return False
        if type_ == "index" and name not in _MD_INDEX_NAMES:
            return False
        if type_ in ("unique_constraint", "check_constraint") and name not in _MD_CONSTRAINT_NAMES:
            return False
    return True


# Every (table, column) that is `vector(N)` in the database but mapped as Text
# in the ORM. All pgvector operations run through raw text() SQL so the ORM
# never needs the real type — but autogenerate would otherwise see Text vs
# vector and propose a destructive `ALTER ... TYPE TEXT`, silently discarding
# every embedding. Add to this set whenever a new pgvector column appears.
_PGVECTOR_TEXT_COLUMNS = {
    ("m3_column_embeddings", "embedding"),
    ("m3_table_embeddings", "heading_embedding"),
    ("m3_table_embeddings", "embedding"),
    ("kg_column_embeddings", "embedding"),
    ("m3_code_domains", "embedding"),        # 0014 — code-value catalog
    ("m3_code_row_annotations", "embedding"),  # 0026 — annotated lookup rows
}


def compare_type(context_, insp_col, meta_col, insp_type, meta_type):
    # Leave the pgvector columns alone (DB: vector(1024) ; ORM: Text). Returning
    # False = "types are equivalent, emit no change". None elsewhere = default.
    tbl = getattr(insp_col, "table", None)
    if tbl is not None and (tbl.name, insp_col.name) in _PGVECTOR_TEXT_COLUMNS:
        return False
    return None


def _configure(**kw):
    context.configure(
        target_metadata=target_metadata,
        include_name=include_name,
        include_object=include_object,
        compare_type=compare_type,
        compare_server_default=True,
        transaction_per_migration=True,
        version_table="alembic_version",
        **kw,
    )


def run_migrations_offline() -> None:
    """Emit SQL to stdout without a DB connection (`alembic upgrade head --sql`)."""
    _configure(url=DB_URL, literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(DB_URL, poolclass=pool.NullPool, future=True)
    with connectable.connect() as connection:
        _configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
