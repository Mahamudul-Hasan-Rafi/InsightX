"""baseline: full pre-Alembic metadata schema (migrations 001-018 + lifespan shims)

Revision ID: 0001_baseline
Revises:
Create Date: 2026-08-11

WHAT THIS IS
────────────
A squashed baseline that reproduces the ENTIRE metadata schema as it existed
before Alembic was adopted — every table, the pgvector extension + HNSW index,
the Apache AGE graph, CHECK constraints and grants — by executing the proven,
idempotent legacy SQL files in `api/database/migrations/` in order, followed by
the column additions that were previously applied ad-hoc in `main.py`'s
lifespan (now made idempotent).

HOW IT IS USED
──────────────
* FRESH database:     `alembic upgrade head` runs this and builds the schema.
* EXISTING database:  DO NOT run this. Run `alembic stamp 0001_baseline` once so
  Alembic records that the DB is already at the baseline without re-executing it.
  (See api/alembic/README.md → "Adopting Alembic on the existing database".)

WHY EXECUTE THE LEGACY SQL rather than autogenerate from ORM models
──────────────────────────────────────────────────────────────────
The live schema contains objects the ORM does not (and cannot) describe:
`CREATE EXTENSION vector/age`, an HNSW vector index, the AGE property graph
(`create_graph`, `ag_catalog` grants, PL/pgSQL DO blocks), and CHECK
constraints. Replaying the exact SQL that built production guarantees a fresh
DB is byte-for-byte equivalent to production; autogenerate would silently omit
all of the above.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# api/database/migrations/  (this file is at api/alembic/versions/0001_*.py)
_LEGACY_SQL_DIR = Path(__file__).resolve().parents[2] / "database" / "migrations"

# `011_insights_become_reports.sql` is a near-identical twin of
# `011_insights_pdf_export.sql` (same numeric prefix, same idempotent DDL).
# Execute only the canonical one to avoid running the duplicate.
_SKIP_FILES = {"011_insights_become_reports.sql"}

# Column additions historically applied by main.py's lifespan (not present in
# any .sql file). Made idempotent so a fresh build is complete and re-runs are
# safe. `IF NOT EXISTS` no-ops once the corresponding legacy .sql has run.
_LIFESPAN_COLUMN_SHIMS = """
ALTER TABLE datasources         ADD COLUMN IF NOT EXISTS default_schema    VARCHAR(255);
ALTER TABLE datasources         ADD COLUMN IF NOT EXISTS is_active         BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE table_relationships ADD COLUMN IF NOT EXISTS is_discovered     BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE chat_messages       ADD COLUMN IF NOT EXISTS narrative_summary TEXT;
ALTER TABLE chat_messages       ADD COLUMN IF NOT EXISTS visualization     JSONB;
ALTER TABLE column_annotations  ADD COLUMN IF NOT EXISTS pii_flag          BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE column_annotations  ADD COLUMN IF NOT EXISTS sensitivity_tag   VARCHAR(20);
"""


def upgrade() -> None:
    bind = op.get_bind()

    if not _LEGACY_SQL_DIR.is_dir():
        raise RuntimeError(
            f"Baseline SQL directory not found: {_LEGACY_SQL_DIR}. "
            "The legacy migration files under api/database/migrations/ are the "
            "source of the 0001 baseline and must ship with the image."
        )

    sql_files = sorted(
        p for p in _LEGACY_SQL_DIR.glob("*.sql") if p.name not in _SKIP_FILES
    )
    if not sql_files:
        raise RuntimeError(f"No legacy .sql files found in {_LEGACY_SQL_DIR}.")

    # Deliberately NOT bind.exec_driver_sql(): SQLAlchemy 2.x still distills a
    # parameters value (an empty `immutabledict`) for that call even when none
    # are given, and psycopg2 treats ANY non-None second argument to
    # cursor.execute() as a signal to scan the SQL text for its own `%`-style
    # placeholders. Several legacy files' PL/pgSQL exception handlers use bare
    # `%` as RAISE's own interpolation placeholder (e.g.
    # 003_create_nl_query.sql's `RAISE NOTICE '...(%)...', SQLERRM;`) — valid
    # SQL, but psycopg2 then expects a positional sequence to fill it and
    # crashes with "immutabledict is not a sequence" instead. Going straight
    # to the raw DBAPI cursor's execute(sql), with NO second argument at all,
    # makes psycopg2 skip that scan entirely and send the SQL through
    # unchanged — exactly what `psql -f <file>` does, and what this loop is
    # documented to replicate. The cursor still runs inside bind's own
    # transaction, so this doesn't change Alembic's commit/rollback behavior.
    raw_cursor = bind.connection.cursor()
    try:
        for path in sql_files:
            sql = path.read_text(encoding="utf-8")
            if sql.strip():
                raw_cursor.execute(sql)

        raw_cursor.execute(_LIFESPAN_COLUMN_SHIMS)
    finally:
        raw_cursor.close()


def downgrade() -> None:
    raise NotImplementedError(
        "0001_baseline is a squashed baseline of the pre-Alembic schema and is "
        "intentionally irreversible. To tear down a development database, drop it "
        "and recreate; to revert production, restore from a backup."
    )
