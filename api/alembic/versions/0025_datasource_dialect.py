"""Per-datasource SQL dialect: curated syntax notes and business rules

Revision ID: 0025_datasource_dialect
Revises: 0024_datasource_profile
Create Date: 2026-10-18

WHY THIS EXISTS
───────────────
`build_sql_prompt` renders ONE hardcoded "SQL Dialect Notes" block per ENGINE.
Every Oracle datasource therefore receives identical instructions, and those
instructions were written against a banking schema: they name `account`,
`customerId`, `productType` and the literal `'conventional'`, and they assert
that "tables in this schema were created with lowercase quoted names".

Measured against ORBHRM on 2026-10-18: 0 of 239 tables and views carry a
lowercase name. The casing premise is false for that datasource, and the
examples name objects that do not exist in it. A prompt that states a false
fact about the schema in the same breath as the real DDL is worse than one
that says nothing.

The deeper gap is that an engine has syntax, but a DATASOURCE has semantics,
and only the second kind of knowledge answers questions like these correctly:

  - PYCODMAS is a discriminated lookup table. The join is
    `PYHDRCDE || PYSOFCDE = <code column>`; the plain column pair that the
    relationship graph renders today matches ZERO rows (measured: 0 against
    511 employees, where the concatenated form matches 511).
  - Not every referencing column uses that form. `PYEMPSEX` stores the bare
    code and matches 0 rows concatenated, so a blanket rule breaks it.
  - `PYEMPMAS` is a historical master: 336 of its 511 rows are resigned
    (`PYSTATUS = 'ST004'`), so unqualified "how many employees" is 164, not 511.
  - "Sick leave" is `LV003 MEDICAL LEAVE` here. The two codes literally named
    "SICK LEAVE" hold no rows, so text similarity lands on an empty code.

None of that is derivable from column names, from the data, or from an engine
default. It is curated knowledge, it belongs to one datasource, and until this
table existed there was nowhere to put it.

WHAT THIS IS NOT
────────────────
Not `datasource_profiles` (0024). That holds an auto-GENERATED domain blurb
consumed by the conversational gate to decide whether a question is in scope.
This holds HUMAN-CURATED instructions consumed by SQL generation. Different
author, different reader, different lifecycle — a regenerated profile must
never be able to overwrite a reviewed dialect.

Not a replacement for `table_relationships.join_condition`. The dialect TELLS
the model a join rule in prose; `join_condition` is what the retrieval layer
DERIVES code-domain grounding from. Both are needed and they are populated
separately.

ZERO-EFFECT GUARANTEE
─────────────────────
The table starts empty and every text column is nullable. A datasource with no
row renders exactly the prompt it renders today, minus the corrected Oracle
block. Loading is fail-open: any error returns no dialect and the pipeline
continues.

CONVENTIONS
───────────
Idempotent DDL throughout. The CHECK constraint is guarded by a pg_constraint
lookup because PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS. No colon-word
tokens in these SQL strings — `op.execute` routes through `text()`, which would
parse them as bind parameters.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0025_datasource_dialect"
down_revision: Union[str, None] = "0024_datasource_profile"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_check(table: str, name: str, expr: str) -> None:
    """Add a CHECK constraint only if it isn't there yet (idempotent)."""
    op.execute(f"""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
                ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expr});
            END IF;
        END $$;
    """)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS datasource_dialects (
            id             UUID         NOT NULL DEFAULT gen_random_uuid(),
            datasource_id  UUID         NOT NULL,
            tenant_id      VARCHAR(100) NOT NULL,
            schema_name    VARCHAR(255) NOT NULL,

            -- Appended to the engine's own syntax notes. Use ONLY for facts
            -- that are true of this database and not of the engine in general
            -- (identifier casing, a site-specific quoting convention).
            syntax_notes   TEXT,

            -- The semantic layer: lookup-join rules, status vocabularies,
            -- column-meaning corrections, tables that must not be answered
            -- from. This is the field that carries the accuracy.
            business_rules TEXT,

            -- Reserved for a future structured form of the same knowledge
            -- (code domain -> reference_format map), so a validator and the
            -- retrieval layer can read it without parsing prose. Nothing
            -- reads it yet; prose is the source of truth today.
            code_domain_map JSONB,

            -- Bumped by hand on every reviewed edit. Rendered nowhere; it
            -- exists so a prompt capture can be tied back to the exact text
            -- that produced it.
            version        INTEGER      NOT NULL DEFAULT 1,
            updated_by     VARCHAR(255),

            -- Off switch that does not require deleting reviewed content.
            is_active      BOOLEAN      NOT NULL DEFAULT TRUE,

            created_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_datasource_dialects PRIMARY KEY (id),
            CONSTRAINT fk_datasource_dialects_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE,
            CONSTRAINT uq_datasource_dialect
                UNIQUE (datasource_id, schema_name)
        );
    """)

    # One dialect per (datasource, schema) per tenant. The unique constraint
    # above deliberately omits tenant_id: a datasource already belongs to one
    # tenant, so including it would permit two dialects for the same schema.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_dsdialect_lookup
            ON datasource_dialects (datasource_id, schema_name, is_active);
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_dsdialect_tenant
            ON datasource_dialects (tenant_id);
    """)

    # A row with neither text is indistinguishable from no row at all, and
    # would cost a query per question for nothing.
    _add_check(
        "datasource_dialects",
        "ck_datasource_dialects_has_content",
        "syntax_notes IS NOT NULL OR business_rules IS NOT NULL",
    )

    op.execute("""
        COMMENT ON TABLE datasource_dialects IS
        'Curated, per-datasource SQL generation instructions: engine-syntax '
        'corrections plus business rules (lookup joins, status vocabularies, '
        'unusable columns). Human-authored; never auto-generated. Rendered '
        'into the SQL prompt by context_builder.build_sql_prompt.';
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_dsdialect_tenant;")
    op.execute("DROP INDEX IF EXISTS idx_dsdialect_lookup;")
    op.execute("DROP TABLE IF EXISTS datasource_dialects;")
