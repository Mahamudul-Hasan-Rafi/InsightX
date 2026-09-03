"""Add datasource_id foreign keys + soft table_annotation_id links

Revision ID: 0010_add_datasource_foreign_keys
Revises: 0009_token_usage_cost_accuracy
Create Date: 2026-08-24

WHY THIS REVISION EXISTS
─────────────────────────
Almost every table that references `datasource_id` (table_annotations,
column_annotations, table_relationships, m3_table_embeddings,
nl_query_history, nl_query_examples, insights) has always been a bare UUID
column with no actual foreign-key constraint to datasources.id —
`glossary_terms` was the only exception. This revision closes that gap.

Two groups, different `ON DELETE` behavior, matching how the app already
treats each table:

  CASCADE  — table_annotations, column_annotations, table_relationships,
             m3_table_embeddings. `delete_datasource_annotations()`
             (annotations/service.py) already bulk-deletes the first three
             manually; this makes it DB-enforced too. m3_table_embeddings
             was NEVER cleaned up by that helper — this FK closes a real
             orphan-row leak for free, no application code change needed.

  SET NULL — nl_query_history, nl_query_examples, insights. These are meant
             to survive a datasource being deleted (audit trail / reusable
             training data / a report is a self-contained artifact). All
             three columns are currently NOT NULL — an `ON DELETE SET NULL`
             FK on a NOT NULL column is accepted by Postgres at CREATE time,
             but the first actual delete of a referenced row fails at that
             moment, because SET NULL cannot satisfy the column's own NOT
             NULL. So this revision relaxes all three to nullable FIRST.
             (insights.py's own docstring explains this bare-column choice
             was deliberate for a different reason — ABAC-check reuse — that
             reasoning is unaffected by adding the FK; only the "bare, no
             FK" framing was ever accurate, not "should never be nullable".
             api/app/modules/insights/service.py's two dict-builders and the
             InsightSummary/InsightDetail schemas were updated in the same
             change to guard the new None case — see their diffs.)

A pre-flight check aborts with a clear per-table count if any row's
datasource_id doesn't match a live datasources.id — this migration will
never silently delete or reassign production data.

SECOND, SEPARATE CHANGE — soft table_annotation_id links
──────────────────────────────────────────────────────────
A much more ambitious version of this migration was drafted separately,
proposing NOT NULL, hierarchical `table_annotation_id` foreign keys from
column_annotations/table_relationships/m3_table_embeddings to
table_annotations.id, replacing the (datasource_id, schema_name, table_name)
composite-key convention CLAUDE.md documents as deliberate. That version was
rejected after auditing the actual write paths:

  - column_annotations legitimately exists with no parent table_annotations
    row — put_table_annotations() only creates a TableAnnotation when a
    table-level description is supplied; deviation_detector.py's new_column
    stubbing does the same independent of a new_table stub. Documented,
    handled behavior (schema drift detection, US 116892), not a bug.
  - table_relationships is written from three places that never resolve a
    table_annotation_id — create_relationship/sync_discovered_relationships
    (annotations/service.py) and approve_candidate (knowledge_graph/
    service.py). sync_discovered_relationships pulls straight from live-DB
    FK introspection with zero dependency on either endpoint table ever
    having been annotated. It's also two-sided (from_table/to_table), so a
    NOT NULL design can't require "both tables already annotated" without
    breaking FK sync.
  - m3_table_embeddings is written via raw-SQL ON CONFLICT upserts
    (context_builder.py) keyed by (datasource_id, tenant_id, schema_name,
    table_name) — no table_annotation_id in scope, and indexing isn't gated
    on a table having an annotation row.

This revision instead adds the same four columns as NULLABLE, non-enforced
soft links: ON DELETE SET NULL (never CASCADE — a convenience pointer, not a
structural dependency), backfilled best-effort where a match already
exists, left NULL everywhere else (a fully expected, valid state — not an
error). No unique constraint changes, no NOT NULL. The application-code
write sites (put_table_annotations, reconcile_deviations, create_relationship,
sync_discovered_relationships, approve_candidate, both context_builder.py
embedding upserts) were updated separately to populate these columns
opportunistically going forward — see their diffs.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0010_add_datasource_foreign_keys"
down_revision: Union[str, None] = "0009_token_usage_cost_accuracy"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Hardcoded, not user input — safe to interpolate directly into the
# pre-flight check's SQL.
_PART1_TABLES = (
    "table_annotations",
    "column_annotations",
    "table_relationships",
    "m3_table_embeddings",
    "nl_query_history",
    "nl_query_examples",
    "insights",
)


def _check_no_orphans(bind) -> None:
    issues = []
    for table_name in _PART1_TABLES:
        count = bind.execute(
            text(
                f"""
                SELECT COUNT(*) FROM {table_name} t
                WHERE t.datasource_id IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM datasources d WHERE d.id = t.datasource_id)
                """
            )
        ).scalar()
        if count:
            issues.append(f"{table_name}: {count} row(s) with an orphaned datasource_id")

    if issues:
        raise RuntimeError(
            "Cannot add datasource_id foreign keys — orphaned references found:\n"
            + "\n".join(f"  - {i}" for i in issues)
            + "\n\n"
            + _ORPHAN_REMEDIATION
        )


# NOT executed by this migration, on purpose: deleting or blanking rows is a
# data-loss decision that belongs to a human who can see what is actually
# there. The migration reports and stops instead of silently cleaning up.
#
# EXPECT THIS CHECK TO FIRE on any database where a datasource was ever
# deleted. Before this migration there was no FK, and delete_datasource()
# removed only table/column annotations and relationships — it never touched
# m3_table_embeddings, nl_query_history, nl_query_examples or insights, so
# those rows were left pointing at an id that no longer exists. Going forward
# the new FKs handle it themselves: CASCADE removes the embeddings, SET NULL
# blanks the other three.
_ORPHAN_REMEDIATION = """\
This is expected on any database where a datasource was ever deleted: before
this migration, nothing cleaned these tables up. Inspect what is orphaned:

    SELECT DISTINCT datasource_id FROM m3_table_embeddings
    WHERE datasource_id NOT IN (SELECT id FROM datasources);

Then choose per table. Embeddings and annotations for a dead datasource are
dead weight and safe to DELETE - re-indexing rebuilds them if that datasource
is ever re-registered. Query history and insights are audit/user data: keep
the row and clear only the dangling pointer.

    -- dead weight: safe to remove
    DELETE FROM m3_table_embeddings WHERE datasource_id NOT IN (SELECT id FROM datasources);
    DELETE FROM column_annotations  WHERE datasource_id NOT IN (SELECT id FROM datasources);
    DELETE FROM table_relationships WHERE datasource_id NOT IN (SELECT id FROM datasources);
    DELETE FROM table_annotations   WHERE datasource_id NOT IN (SELECT id FROM datasources);

    -- user/audit data: preserve the row, blank the pointer
    UPDATE nl_query_history  SET datasource_id = NULL WHERE datasource_id NOT IN (SELECT id FROM datasources);
    UPDATE nl_query_examples SET datasource_id = NULL WHERE datasource_id NOT IN (SELECT id FROM datasources);
    UPDATE insights          SET datasource_id = NULL WHERE datasource_id NOT IN (SELECT id FROM datasources);

Run these in one transaction, re-check, then re-run: alembic upgrade head"""


def upgrade() -> None:
    bind = op.get_bind()
    _check_no_orphans(bind)

    # ── Part 1a: relax the 3 SET-NULL columns to nullable first ────────────
    # See the module docstring — ON DELETE SET NULL cannot target a NOT NULL
    # column without failing the first real delete.
    op.execute("""
        ALTER TABLE nl_query_history  ALTER COLUMN datasource_id DROP NOT NULL;
        ALTER TABLE nl_query_examples ALTER COLUMN datasource_id DROP NOT NULL;
        ALTER TABLE insights          ALTER COLUMN datasource_id DROP NOT NULL;
    """)

    # ── Part 1b: real datasource_id foreign keys ────────────────────────────
    op.execute("""
        ALTER TABLE table_annotations
            ADD CONSTRAINT fk_table_annotations_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE CASCADE;

        ALTER TABLE column_annotations
            ADD CONSTRAINT fk_column_annotations_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE CASCADE;

        ALTER TABLE table_relationships
            ADD CONSTRAINT fk_table_relationships_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE CASCADE;

        ALTER TABLE m3_table_embeddings
            ADD CONSTRAINT fk_m3_table_embeddings_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE CASCADE;

        ALTER TABLE nl_query_history
            ADD CONSTRAINT fk_nl_query_history_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE SET NULL;

        ALTER TABLE nl_query_examples
            ADD CONSTRAINT fk_nl_query_examples_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE SET NULL;

        ALTER TABLE insights
            ADD CONSTRAINT fk_insights_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE SET NULL;
    """)

    # insights has no existing index with datasource_id as the leading
    # column (idx_insights_tenant_user leads with tenant_id/user_id) — add
    # one so the SET NULL cascade and any FK-aware query planning isn't a
    # full table scan. The other six tables already have one.
    op.execute("CREATE INDEX IF NOT EXISTS idx_insights_datasource ON insights (datasource_id);")

    # ── Part 2: soft, non-enforced table_annotation_id links ────────────────
    # Nullable everywhere, ON DELETE SET NULL, never CASCADE — a convenience
    # pointer, not a structural dependency. NULL is a valid, expected state
    # (orphan columns, unannotated-table relationships/embeddings) — see the
    # module docstring for why this is deliberately NOT the NOT NULL design
    # a separate draft proposed.
    op.execute("""
        ALTER TABLE column_annotations  ADD COLUMN table_annotation_id UUID;
        ALTER TABLE table_relationships ADD COLUMN from_table_annotation_id UUID;
        ALTER TABLE table_relationships ADD COLUMN to_table_annotation_id UUID;
        ALTER TABLE m3_table_embeddings ADD COLUMN table_annotation_id UUID;
    """)

    # Best-effort backfill, joined on (datasource_id, schema_name,
    # table_name) — rows with no match are left NULL, not aborted on.
    op.execute("""
        UPDATE column_annotations ca
        SET table_annotation_id = ta.id
        FROM table_annotations ta
        WHERE ca.datasource_id = ta.datasource_id
          AND ca.schema_name   = ta.schema_name
          AND ca.table_name    = ta.table_name;

        UPDATE table_relationships tr
        SET from_table_annotation_id = ta.id
        FROM table_annotations ta
        WHERE tr.datasource_id = ta.datasource_id
          AND tr.schema_name   = ta.schema_name
          AND tr.from_table    = ta.table_name;

        UPDATE table_relationships tr
        SET to_table_annotation_id = ta.id
        FROM table_annotations ta
        WHERE tr.datasource_id = ta.datasource_id
          AND tr.schema_name   = ta.schema_name
          AND tr.to_table      = ta.table_name;

        UPDATE m3_table_embeddings me
        SET table_annotation_id = ta.id
        FROM table_annotations ta
        WHERE me.datasource_id = ta.datasource_id
          AND me.schema_name   = ta.schema_name
          AND me.table_name    = ta.table_name;
    """)

    op.execute("""
        ALTER TABLE column_annotations
            ADD CONSTRAINT fk_column_annotations_table_annotation
            FOREIGN KEY (table_annotation_id) REFERENCES table_annotations(id) ON DELETE SET NULL;

        ALTER TABLE table_relationships
            ADD CONSTRAINT fk_table_relationships_from_table_annotation
            FOREIGN KEY (from_table_annotation_id) REFERENCES table_annotations(id) ON DELETE SET NULL;

        ALTER TABLE table_relationships
            ADD CONSTRAINT fk_table_relationships_to_table_annotation
            FOREIGN KEY (to_table_annotation_id) REFERENCES table_annotations(id) ON DELETE SET NULL;

        ALTER TABLE m3_table_embeddings
            ADD CONSTRAINT fk_m3_table_embeddings_table_annotation
            FOREIGN KEY (table_annotation_id) REFERENCES table_annotations(id) ON DELETE SET NULL;
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_cannot_table_annotation      ON column_annotations  (table_annotation_id);
        CREATE INDEX IF NOT EXISTS idx_trel_from_table_annotation   ON table_relationships (from_table_annotation_id);
        CREATE INDEX IF NOT EXISTS idx_trel_to_table_annotation     ON table_relationships (to_table_annotation_id);
        CREATE INDEX IF NOT EXISTS idx_m3_emb_table_annotation      ON m3_table_embeddings (table_annotation_id);
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX IF EXISTS idx_m3_emb_table_annotation;
        DROP INDEX IF EXISTS idx_trel_to_table_annotation;
        DROP INDEX IF EXISTS idx_trel_from_table_annotation;
        DROP INDEX IF EXISTS idx_cannot_table_annotation;

        ALTER TABLE m3_table_embeddings DROP CONSTRAINT IF EXISTS fk_m3_table_embeddings_table_annotation;
        ALTER TABLE table_relationships DROP CONSTRAINT IF EXISTS fk_table_relationships_to_table_annotation;
        ALTER TABLE table_relationships DROP CONSTRAINT IF EXISTS fk_table_relationships_from_table_annotation;
        ALTER TABLE column_annotations  DROP CONSTRAINT IF EXISTS fk_column_annotations_table_annotation;

        ALTER TABLE m3_table_embeddings DROP COLUMN IF EXISTS table_annotation_id;
        ALTER TABLE table_relationships DROP COLUMN IF EXISTS to_table_annotation_id;
        ALTER TABLE table_relationships DROP COLUMN IF EXISTS from_table_annotation_id;
        ALTER TABLE column_annotations  DROP COLUMN IF EXISTS table_annotation_id;
    """)

    op.execute("""
        DROP INDEX IF EXISTS idx_insights_datasource;

        ALTER TABLE insights            DROP CONSTRAINT IF EXISTS fk_insights_datasource;
        ALTER TABLE nl_query_examples   DROP CONSTRAINT IF EXISTS fk_nl_query_examples_datasource;
        ALTER TABLE nl_query_history    DROP CONSTRAINT IF EXISTS fk_nl_query_history_datasource;
        ALTER TABLE m3_table_embeddings DROP CONSTRAINT IF EXISTS fk_m3_table_embeddings_datasource;
        ALTER TABLE table_relationships DROP CONSTRAINT IF EXISTS fk_table_relationships_datasource;
        ALTER TABLE column_annotations  DROP CONSTRAINT IF EXISTS fk_column_annotations_datasource;
        ALTER TABLE table_annotations   DROP CONSTRAINT IF EXISTS fk_table_annotations_datasource;
    """)

    # Guard, don't silently corrupt data: only restore NOT NULL if nothing
    # written since upgrade() actually relies on being NULL.
    bind = op.get_bind()
    issues = []
    for table_name in ("nl_query_history", "nl_query_examples", "insights"):
        count = bind.execute(
            text(f"SELECT COUNT(*) FROM {table_name} WHERE datasource_id IS NULL")
        ).scalar()
        if count:
            issues.append(f"{table_name}: {count} row(s) with a NULL datasource_id")

    if issues:
        raise RuntimeError(
            "Cannot downgrade — rows exist with a NULL datasource_id (written "
            "after this migration's SET NULL FK started enforcing it):\n"
            + "\n".join(f"  - {i}" for i in issues)
            + "\nResolve these rows before restoring NOT NULL."
        )

    op.execute("""
        ALTER TABLE insights          ALTER COLUMN datasource_id SET NOT NULL;
        ALTER TABLE nl_query_examples ALTER COLUMN datasource_id SET NOT NULL;
        ALTER TABLE nl_query_history  ALTER COLUMN datasource_id SET NOT NULL;
    """)
