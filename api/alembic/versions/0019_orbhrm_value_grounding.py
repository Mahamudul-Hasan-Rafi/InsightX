"""Value grounding, data-quality guard rails and persisted critic findings

Revision ID: 0019_orbhrm_value_grounding
Revises: 0018_display_label_column
Create Date: 2026-09-17

WHY THIS EXISTS
───────────────
ORBHRM (a legacy Oracle HR schema) fails NL-to-SQL mostly because information
the model needs is ABSENT from the prompt, not because retrieval ranks it
badly. Four distinct gaps, one schema addition each:

  1. CODE VALUES (Phase B1). `PYCODMAS` is a discriminated lookup table: 76
     code domains (`PYHDRCDE`) holding ~10k (code, label) rows. Nothing in the
     pipeline ever read those rows, so "sick leave" could not be grounded to
     a code at all. -> `m3_code_lookup_sources` (what an admin DECLARED as a
     lookup table) and `m3_code_domains` (one embedded row per domain).

  2. ORG VOCABULARY (Phase B2). Which code a business phrase means is
     organisational convention ("sick leave" = LV/003 MEDICAL LEAVE, not the
     literally-named 004/005) and cannot be recovered from data. It is
     curated on the existing glossary. -> `glossary_terms.resolves_to`.

  3. MASKED / STALE DATA (Phase C1). Some columns are masked to a constant
     (PYBASPAY = 1 for every row) and some tables stopped receiving data
     (PYLATDTL after 2023-11). A confident answer over them is the worst
     outcome in the suite. -> `data_quality_flag` + `coverage_note` on BOTH
     `column_annotations` and `table_annotations` (stale/deprecated are
     usually table-level facts, so a column-only flag could not express the
     two table traps).

  4. TRANSFORMED JOINS (Phase C2). `table_relationships` stores one column
     per side, which cannot express `cm.PYHDRCDE || cm.PYSOFCDE = e.PYCATCDE`
     or the PYCOMCDE 999-vs-200 trap. This revision was originally going to
     add `table_relationships.join_rule` for it, but migration 0015
     (`relationship_join_condition`, built independently on the branch this
     one is now chained after) already added a column for the identical
     need — `join_condition` — so this revision does NOT add a second one.
     See that revision's docstring for the column itself; every consumer
     here (code_grounding.py, table_reranker.py, context_builder.py) was
     updated to read `join_condition`, METADATA ONLY, rendered into the
     prompt, never executed as SQL.

Plus one for the semantic critic (Phase B3): `m3_known_mistakes`, recurring
reviewer findings that were CONFIRMED by a re-verification pass, so habits
such as an unrequested `status = 'A'` filter are suppressed across
conversations instead of re-caught every time.

ZERO-EFFECT GUARANTEE FOR EXISTING DATASOURCES
──────────────────────────────────────────────
Every column added here is nullable with no default, and every new table
starts empty. A datasource that never declares a lookup source, never binds a
glossary term, never flags a column and never writes a join rule (EKYC today)
therefore produces a byte-identical generation prompt after this migration.

CONVENTIONS (same as 0012/0013)
───────────────────────────────
Idempotent DDL throughout; CHECK constraints are guarded by a pg_constraint
lookup because PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS. No colon-word
tokens anywhere in these SQL strings — `op.execute` routes through `text()`,
which would parse them as bind parameters.

RE-PARENTED ONTO THIS BRANCH'S CHAIN (0018), ORIGINALLY 0014 OFF 0013
─────────────────────────────────────────────────────────────────────
This revision was authored on a branch that forked from
0013_repair_age_join_graph, as did this branch's own 0014. The two chains then
diverged, and the metadata database ended up physically carrying BOTH while
alembic_version recorded only "0014_orbhrm_value_grounding" — so `alembic
upgrade head` on this branch could not run, and, worse, code here already read
columns nothing here created: table_reranker.py renders
table_relationships.join_rule, added below and by no other revision in this
tree.

Re-parenting rather than authoring a merge revision is safe for THIS revision
specifically, on two grounds that are worth checking before copying the trick:
every statement is IF NOT EXISTS / ADD COLUMN IF NOT EXISTS, so replaying it
against a database that already has the objects is a no-op; and the objects it
touches are disjoint from everything 0014-0018 added (those cover chat routing,
hybrid retrieval, index integrity and display labels) — WITH ONE EXCEPTION,
below.

THE ONE OVERLAP: join_rule vs join_condition (found and consolidated during
the eventual branch merge, not at re-parent time)
──────────────────────────────────────────────────────────────────────────
0015_relationship_join_condition (this branch, chained right after 0014) and
this revision each independently added a column for the exact same need — a
human-authored override for a transformed join, rendered into the SQL prompt
in place of the naive column-equality line. This revision originally called
it `join_rule`; 0015 calls it `join_condition`. Both existed in the merged
tree for a time (confirmed via code_grounding.py's defensive
`r["join_condition"] or r["join_rule"]`, written by whoever built 0015,
anticipating exactly this collision), until consolidated onto `join_condition`
— the name every later consumer (context_builder.py, sql_generator.py,
code_grounding.py) had already standardized on. This revision therefore does
NOT create `table_relationships.join_rule` (see point 4 above); every
consumer that read it (table_reranker.py was the one straggler) now reads
`join_condition` from 0015 instead.

CONSEQUENCE FOR A DATABASE THAT ALREADY RAN THE OLD VERSION OF THIS REVISION
(the shared dev DB — 10.11.200.99 — does, per the join-rule seed script never
having been `--apply`'d, that column is 100% NULL there): it now carries an
orphaned `table_relationships.join_rule` column nothing reads or writes.
Harmless to leave, since NULL everywhere and no code touches it; drop it by
hand if tidiness matters more than another manual DDL step:
`ALTER TABLE table_relationships DROP COLUMN IF EXISTS join_rule;`

The DATABASE STAMP IS NOT REPAIRED HERE. alembic_version is shared with the
other branch's checkout, and restamping it from this side would strand that
branch instead. Repairing it is a deployment decision, not a migration's
business; the schema this revision describes is reproducible from scratch
either way, which is the hole that actually mattered.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0019_orbhrm_value_grounding"
down_revision: Union[str, None] = "0018_display_label_column"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The vocabulary for data_quality_flag. Mirrored in
# app/db/models/annotation.py::DATA_QUALITY_FLAGS — keep the two in sync.
_DQ_FLAGS_SQL = "('masked_constant', 'stale', 'deprecated')"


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
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    # ── B1a. m3_code_lookup_sources — admin-DECLARED lookup tables ────────
    #
    # Declared, never auto-detected: ORBHRM has exactly one such table, and a
    # declared config is deterministic and reviewable. The optional
    # (filter_column, filter_value) pair is STRUCTURED on purpose — it is
    # applied as a quoted identifier plus a validated literal, never spliced
    # in as raw SQL, so this table cannot become an injection vector.
    op.execute("""
        CREATE TABLE IF NOT EXISTS m3_code_lookup_sources (
            id                   UUID         NOT NULL DEFAULT gen_random_uuid(),
            datasource_id        UUID         NOT NULL,
            tenant_id            VARCHAR(100) NOT NULL,
            schema_name          VARCHAR(255) NOT NULL,
            table_name           VARCHAR(255) NOT NULL,
            discriminator_column VARCHAR(255) NOT NULL,
            code_column          VARCHAR(255) NOT NULL,
            label_column         VARCHAR(255) NOT NULL,
            filter_column        VARCHAR(255),
            filter_value         VARCHAR(255),
            reference_format     VARCHAR(20)  NOT NULL DEFAULT 'concatenated',
            created_by           VARCHAR(100) NOT NULL,
            created_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_m3_code_lookup_sources PRIMARY KEY (id),
            CONSTRAINT uq_m3_code_lookup_sources
                UNIQUE (datasource_id, tenant_id, schema_name, table_name, discriminator_column),
            -- How OTHER tables store a reference to a code in this lookup:
            -- 'concatenated' = discriminator || code (ORBHRM stores 'CT002'),
            -- 'code_only'    = the bare code. Drives the join idiom shown to
            -- the model, which would otherwise be wrong for one of the two.
            CONSTRAINT chk_m3_code_src_reference_format
                CHECK (reference_format IN ('concatenated', 'code_only')),
            CONSTRAINT fk_m3_code_src_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE
        );
    """)

    # ── B1b. m3_code_domains — one embedded row per discriminator value ──
    #
    # `domain_label` holds ONLY a human-approved label. The LLM's suggestion
    # lives in `proposed_label` and never reaches the prompt or the embedding
    # until a reviewer approves it: the label feeds a hard constraint into
    # generation, and a wrong label is worse than an absent one.
    op.execute("""
        CREATE TABLE IF NOT EXISTS m3_code_domains (
            id                   UUID         NOT NULL DEFAULT gen_random_uuid(),
            source_id            UUID         NOT NULL,
            datasource_id        UUID         NOT NULL,
            tenant_id            VARCHAR(100) NOT NULL,
            schema_name          VARCHAR(255) NOT NULL,
            table_name           VARCHAR(255) NOT NULL,
            discriminator_column VARCHAR(255) NOT NULL,
            discriminator_value  VARCHAR(255) NOT NULL,
            code_column          VARCHAR(255) NOT NULL,
            label_column         VARCHAR(255) NOT NULL,
            proposed_label       VARCHAR(255),
            label_status         VARCHAR(20)  NOT NULL DEFAULT 'unlabelled',
            domain_label         VARCHAR(255),
            join_idiom           TEXT,
            value_count          INTEGER      NOT NULL,
            values_json          JSONB        NOT NULL,
            embedded_text        TEXT         NOT NULL,
            embedding            vector(1024) NOT NULL,
            indexed_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_m3_code_domains PRIMARY KEY (id),
            CONSTRAINT uq_m3_code_domains
                UNIQUE (datasource_id, tenant_id, schema_name, table_name,
                        discriminator_column, discriminator_value),
            CONSTRAINT chk_m3_code_domain_label_status
                CHECK (label_status IN ('unlabelled', 'proposed', 'approved', 'rejected')),
            CONSTRAINT fk_m3_code_domain_source
                FOREIGN KEY (source_id) REFERENCES m3_code_lookup_sources (id) ON DELETE CASCADE,
            CONSTRAINT fk_m3_code_domain_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE
        );
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_m3_code_domains_scope
            ON m3_code_domains (datasource_id, tenant_id, schema_name);
    """)
    # Same HNSW parameters as idx_m3_emb_hnsw / idx_kg_col_emb_hnsw.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_m3_code_domains_hnsw
            ON m3_code_domains
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 128);
    """)

    # ── B2. glossary_terms.resolves_to ────────────────────────────────────
    op.execute("ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS resolves_to JSONB;")
    op.execute("""
        COMMENT ON COLUMN glossary_terms.resolves_to IS
        'Optional structured binding of this business term to exact lookup codes (table, discriminator, discriminator_value, code_column, codes, note). Injected into SQL generation as a hard constraint.';
    """)

    # ── B3. m3_known_mistakes — confirmed recurring critic findings ──────
    #
    # `issue_hash` (md5 of the normalised issue text, computed in Python) is a
    # plain column so the dedup key is an ordinary UNIQUE constraint that
    # ON CONFLICT can target directly — an expression index would work too but
    # makes every upsert repeat the expression verbatim.
    op.execute("""
        CREATE TABLE IF NOT EXISTS m3_known_mistakes (
            id             UUID         NOT NULL DEFAULT gen_random_uuid(),
            datasource_id  UUID         NOT NULL,
            tenant_id      VARCHAR(100) NOT NULL,
            schema_name    VARCHAR(255) NOT NULL,
            question       TEXT         NOT NULL,
            bad_sql        TEXT         NOT NULL,
            issue          TEXT         NOT NULL,
            issue_category VARCHAR(100) NOT NULL,
            issue_hash     VARCHAR(32)  NOT NULL,
            tables         TEXT[]       NOT NULL DEFAULT '{}',
            occurrences    INTEGER      NOT NULL DEFAULT 1,
            first_seen     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            last_seen      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_m3_known_mistakes PRIMARY KEY (id),
            CONSTRAINT uq_m3_known_mistakes
                UNIQUE (datasource_id, tenant_id, schema_name, issue_category, issue_hash),
            CONSTRAINT fk_m3_known_mistakes_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE
        );
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_m3_known_mistakes_scope
            ON m3_known_mistakes (datasource_id, tenant_id, schema_name);
    """)

    # ── C1. data-quality flags on column AND table annotations ────────────
    for table, prefix in (("column_annotations", "column"), ("table_annotations", "table")):
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS data_quality_flag VARCHAR(30);")
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS coverage_note TEXT;")
        _add_check(table, f"chk_{prefix}_data_quality_flag", f"data_quality_flag IN {_DQ_FLAGS_SQL}")

    # ── C2. table_relationships join condition ──────────────────────────────
    # Deliberately NOT adding a column here — migration 0015
    # (relationship_join_condition) already added `join_condition` for this
    # exact need. See the docstring's "ONE OVERLAP" section.


def downgrade() -> None:
    for table, prefix in (("table_annotations", "table"), ("column_annotations", "column")):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS chk_{prefix}_data_quality_flag;")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS coverage_note;")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS data_quality_flag;")
    op.execute("DROP TABLE IF EXISTS m3_known_mistakes;")
    op.execute("ALTER TABLE glossary_terms DROP COLUMN IF EXISTS resolves_to;")
    op.execute("DROP TABLE IF EXISTS m3_code_domains;")
    op.execute("DROP TABLE IF EXISTS m3_code_lookup_sources;")
