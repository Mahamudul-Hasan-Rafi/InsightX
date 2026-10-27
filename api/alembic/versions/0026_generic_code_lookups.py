"""Generic code lookup tables: optional structure hints + row-level annotations.

Revision ID: 0026_generic_code_lookups
Revises: 0025_rule_required_tables

WHY
───
Value grounding (0019) assumed every lookup table looks like ORBHRM's PYCODMAS:
one discriminator column splitting the rows into domains, plus a code and a
label column, all mandatory. Real code tables are often FLAT (one code column,
no categories) or structured in ways that model cannot express (parent/child
trees whose top rows carry a marker such as '***', composite keys, several
row filters). The new default assumption is NO structure:

  * a table is declared on its own; every structure hint is optional;
  * any declared table can be browsed and annotated ROW BY ROW, and annotated
    rows feed NL-to-SQL retrieval (`m3_code_row_annotations`, new);
  * when a hint IS declared, the indexer still builds richer groups:
      - category  -> one domain per discriminator value (the 0019 behaviour)
      - hierarchy -> one group per parent node with its direct children

CHANGES
───────
m3_code_lookup_sources
  * discriminator_column / code_column / label_column become NULLABLE.
  * + key_columns  JSONB   — declared row key (composite allowed). NULL means
                             "use the table's primary key, else a whole-row
                             fingerprint".
  * + parent_column VARCHAR, root_markers JSONB — the hierarchy hint.
  * + row_filters  JSONB   — [{column, value}, ...] AND-ed. Replaces the single
                             (filter_column, filter_value) pair, which is
                             copied in here and kept read-only for one release
                             so the previous code keeps working.
  * reference_format gains 'parts' (a composite key stored column by column).
  * Uniqueness becomes ONE declaration per (datasource, tenant, schema, table):
    the old key included discriminator_column, which is now nullable, and
    PostgreSQL treats NULLs as distinct — two flat declarations of the same
    table would both be accepted.
  * CHECKs: a category needs discriminator+code+label; a hierarchy needs
    code+parent; a source is not both.

m3_code_domains
  * + domain_kind ('category' | 'hierarchy'), default 'category' so every
    existing row keeps its meaning.
  * label_column becomes NULLABLE (a hierarchy may have no label column).

m3_code_row_annotations (new) — one row per ANNOTATED source row, with its
key, a governance-filtered snapshot of the row, the human annotation and the
embedded document. Indexed for dense (HNSW) and lexical (GIN FTS) retrieval.

Idempotent throughout (IF [NOT] EXISTS, pg_constraint guards), so an operator
can run the DDL by hand on the shared dev DB (stamped with another branch's
revision) and this revision is then a no-op. Revision id is 25 characters
(alembic_version.version_num is VARCHAR(32)).
"""
from alembic import op

revision = "0026_generic_code_lookups"
down_revision = "0025_rule_required_tables"
branch_labels = depends_on = None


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

    # ── m3_code_lookup_sources ────────────────────────────────────────────
    for col in ("discriminator_column", "code_column", "label_column"):
        op.execute(f"ALTER TABLE m3_code_lookup_sources ALTER COLUMN {col} DROP NOT NULL;")
    op.execute("ALTER TABLE m3_code_lookup_sources ADD COLUMN IF NOT EXISTS key_columns JSONB;")
    op.execute("ALTER TABLE m3_code_lookup_sources ADD COLUMN IF NOT EXISTS parent_column VARCHAR(255);")
    op.execute("ALTER TABLE m3_code_lookup_sources ADD COLUMN IF NOT EXISTS root_markers JSONB;")
    op.execute("ALTER TABLE m3_code_lookup_sources ADD COLUMN IF NOT EXISTS row_filters JSONB;")

    # Carry the legacy single filter into the new list (only where the list is
    # still empty, so a re-run never overwrites an edit made since).
    op.execute("""
        UPDATE m3_code_lookup_sources
           SET row_filters = jsonb_build_array(
                   jsonb_build_object('column', filter_column, 'value', filter_value))
         WHERE filter_column IS NOT NULL AND filter_value IS NOT NULL
           AND row_filters IS NULL;
    """)

    # reference_format vocabulary: + 'parts'.
    op.execute("ALTER TABLE m3_code_lookup_sources DROP CONSTRAINT IF EXISTS chk_m3_code_src_reference_format;")
    _add_check(
        "m3_code_lookup_sources", "chk_m3_code_src_reference_format",
        "reference_format IN ('concatenated', 'code_only', 'parts')",
    )

    # One declaration per table. Refuse loudly (with the offending tables)
    # rather than silently deleting a declaration — a human decides cleanup.
    op.execute("""
        DO $$
        DECLARE dupes TEXT;
        BEGIN
            SELECT string_agg(schema_name || '.' || table_name, ', ') INTO dupes
              FROM (SELECT schema_name, table_name
                      FROM m3_code_lookup_sources
                     GROUP BY datasource_id, tenant_id, schema_name, table_name
                    HAVING COUNT(*) > 1) d;
            IF dupes IS NOT NULL THEN
                RAISE EXCEPTION 'm3_code_lookup_sources has more than one declaration for: %. '
                                'Delete the extra declarations, then re-run.', dupes;
            END IF;
        END $$;
    """)
    op.execute("ALTER TABLE m3_code_lookup_sources DROP CONSTRAINT IF EXISTS uq_m3_code_lookup_sources;")
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_m3_code_lookup_sources') THEN
                ALTER TABLE m3_code_lookup_sources ADD CONSTRAINT uq_m3_code_lookup_sources
                    UNIQUE (datasource_id, tenant_id, schema_name, table_name);
            END IF;
        END $$;
    """)

    # Structure-hint consistency. Mirrored by schemas.CodeLookupSourceCreate.
    _add_check(
        "m3_code_lookup_sources", "chk_m3_code_src_category",
        "discriminator_column IS NULL OR (code_column IS NOT NULL AND label_column IS NOT NULL)",
    )
    _add_check(
        "m3_code_lookup_sources", "chk_m3_code_src_hierarchy",
        "parent_column IS NULL OR code_column IS NOT NULL",
    )
    _add_check(
        "m3_code_lookup_sources", "chk_m3_code_src_one_structure",
        "discriminator_column IS NULL OR parent_column IS NULL",
    )

    # ── m3_code_domains ───────────────────────────────────────────────────
    op.execute("ALTER TABLE m3_code_domains ADD COLUMN IF NOT EXISTS domain_kind VARCHAR(20) NOT NULL DEFAULT 'category';")
    op.execute("ALTER TABLE m3_code_domains ALTER COLUMN label_column DROP NOT NULL;")
    _add_check("m3_code_domains", "chk_m3_code_domain_kind", "domain_kind IN ('category', 'hierarchy')")

    # ── m3_code_row_annotations ───────────────────────────────────────────
    #
    # `row_snapshot` holds ONLY ungoverned columns (no restricted, confidential
    # or PII values): the metadata DB must not become a copy of governed data.
    # `row_key_hash` is md5 of the canonical JSON of `row_key`; unique per
    # source so one source row has at most one annotation.
    op.execute("""
        CREATE TABLE IF NOT EXISTS m3_code_row_annotations (
            id             UUID         NOT NULL DEFAULT gen_random_uuid(),
            source_id      UUID         NOT NULL,
            datasource_id  UUID         NOT NULL,
            tenant_id      VARCHAR(100) NOT NULL,
            schema_name    VARCHAR(255) NOT NULL,
            table_name     VARCHAR(255) NOT NULL,
            row_key        JSONB        NOT NULL,
            row_key_hash   VARCHAR(32)  NOT NULL,
            key_kind       VARCHAR(20)  NOT NULL,
            row_snapshot   JSONB        NOT NULL DEFAULT '{}'::jsonb,
            annotation     TEXT         NOT NULL,
            synonyms       JSONB,
            is_stale       BOOLEAN      NOT NULL DEFAULT FALSE,
            embedded_text  TEXT,
            embedding      vector(1024),
            embed_model    VARCHAR(255),
            created_by     VARCHAR(100) NOT NULL,
            updated_by     VARCHAR(100) NOT NULL,
            created_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_m3_code_row_annotations PRIMARY KEY (id),
            CONSTRAINT uq_m3_code_row_annotations UNIQUE (source_id, row_key_hash),
            CONSTRAINT chk_m3_code_row_key_kind
                CHECK (key_kind IN ('pk', 'declared', 'fingerprint')),
            CONSTRAINT fk_m3_code_row_source
                FOREIGN KEY (source_id) REFERENCES m3_code_lookup_sources (id) ON DELETE CASCADE,
            CONSTRAINT fk_m3_code_row_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE
        );
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_m3_code_rows_scope
            ON m3_code_row_annotations (datasource_id, tenant_id, schema_name);
    """)
    # Same HNSW parameters as idx_m3_code_domains_hnsw.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_m3_code_rows_hnsw
            ON m3_code_row_annotations
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 128);
    """)
    # Lexical channel. 'simple' (no stemming) because the documents are mostly
    # codes and proper names, where English stemming does more harm than good.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_m3_code_rows_fts
            ON m3_code_row_annotations
            USING gin (to_tsvector('simple', coalesce(embedded_text, '')));
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS m3_code_row_annotations;")
    op.execute("ALTER TABLE m3_code_domains DROP CONSTRAINT IF EXISTS chk_m3_code_domain_kind;")
    op.execute("DELETE FROM m3_code_domains WHERE domain_kind = 'hierarchy';")
    op.execute("ALTER TABLE m3_code_domains DROP COLUMN IF EXISTS domain_kind;")
    for name in ("chk_m3_code_src_category", "chk_m3_code_src_hierarchy", "chk_m3_code_src_one_structure"):
        op.execute(f"ALTER TABLE m3_code_lookup_sources DROP CONSTRAINT IF EXISTS {name};")
    # Flat and hierarchy declarations cannot exist under the old NOT NULLs.
    op.execute("DELETE FROM m3_code_lookup_sources WHERE discriminator_column IS NULL;")
    op.execute("ALTER TABLE m3_code_lookup_sources DROP CONSTRAINT IF EXISTS uq_m3_code_lookup_sources;")
    op.execute("""
        ALTER TABLE m3_code_lookup_sources ADD CONSTRAINT uq_m3_code_lookup_sources
            UNIQUE (datasource_id, tenant_id, schema_name, table_name, discriminator_column);
    """)
    op.execute("ALTER TABLE m3_code_lookup_sources DROP CONSTRAINT IF EXISTS chk_m3_code_src_reference_format;")
    op.execute("UPDATE m3_code_lookup_sources SET reference_format = 'concatenated' WHERE reference_format = 'parts';")
    op.execute("""
        ALTER TABLE m3_code_lookup_sources ADD CONSTRAINT chk_m3_code_src_reference_format
            CHECK (reference_format IN ('concatenated', 'code_only'));
    """)
    for col in ("key_columns", "parent_column", "root_markers", "row_filters"):
        op.execute(f"ALTER TABLE m3_code_lookup_sources DROP COLUMN IF EXISTS {col};")
    for col in ("discriminator_column", "code_column", "label_column"):
        op.execute(f"ALTER TABLE m3_code_lookup_sources ALTER COLUMN {col} SET NOT NULL;")
    op.execute("UPDATE m3_code_domains SET label_column = code_column WHERE label_column IS NULL;")
    op.execute("ALTER TABLE m3_code_domains ALTER COLUMN label_column SET NOT NULL;")
