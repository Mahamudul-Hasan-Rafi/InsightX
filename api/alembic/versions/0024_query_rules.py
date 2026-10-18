"""m3_query_rules — per-datasource, per-schema curated query rules.

Revision ID: 0024_query_rules
Revises: 0023_error_kind_companions

WHAT AND WHY
────────────
One table holding short conventions the data team writes for a datasource +
schema ("a current employee is …", "attendance counts only employees inside
their employment window"). table_selector renders the applicable ones into a
"### DATA SOURCE RULES" block of the SQL prompt and the semantic critic.

Measured motivation: two different SQL models built almost-right SQL for
multi-clause business definitions and dropped one or two clauses, a different
one each time — each missing clause moved the answer by hundreds. Such
conventions previously lived only inside one table's annotation, so they
vanished whenever that table was not selected, drowned in long schema text,
and were cut from the critic's capped schema context.

A rule applies ALWAYS, or when ANY trigger table is selected — never by
similarity — and it only adds text: no tables, no SQL rewriting. It replaces
the withdrawn companion-tables idea (see 0023's docstring).

Columns are documented on app/db/models/query_rule.py::QueryRule.
`datasource_id` is ON DELETE CASCADE, like annotations and code domains.

IDEMPOTENT ON PURPOSE
─────────────────────
`CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS`, and the
constraints are declared inline (they are only created together with the
table). The shared dev metadata DB is stamped with another branch's revision
(`0024_datasource_profile` — a DIFFERENT id with the same numeric prefix, so
Alembic itself does not collide; the prefix only looks alike), so Alembic
cannot run there until the branches are merged. An operator can run this DDL
by hand meanwhile (it is reproduced in the change report); this revision is
then a no-op when it finally runs.

Downgrade drops the table — the rules are human-authored content, so only
downgrade where losing them is acceptable (export the schema's annotations
first: the export file carries the rules).

Revision id is 16 characters (alembic_version.version_num is VARCHAR(32)).
"""
from alembic import op

revision = "0024_query_rules"
down_revision = "0023_error_kind_companions"
branch_labels = depends_on = None


def upgrade() -> None:
    # gen_random_uuid() is core in PostgreSQL 13+; the baseline already uses it.
    op.execute("""
        CREATE TABLE IF NOT EXISTS m3_query_rules (
            id              UUID         NOT NULL DEFAULT gen_random_uuid(),
            datasource_id   UUID         NOT NULL,
            tenant_id       TEXT         NOT NULL,
            schema_name     TEXT         NOT NULL,
            title           TEXT         NOT NULL,
            rule_text       TEXT         NOT NULL,
            example_sql     TEXT,
            scope           TEXT         NOT NULL,
            trigger_tables  JSONB,
            enabled         BOOLEAN      NOT NULL DEFAULT true,
            priority        INTEGER      NOT NULL DEFAULT 100,
            created_by      TEXT,
            updated_by      TEXT,
            created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_m3_query_rules PRIMARY KEY (id),
            -- Title is the human identifier AND the import upsert key.
            CONSTRAINT uq_m3_query_rules_title
                UNIQUE (datasource_id, tenant_id, schema_name, title),
            CONSTRAINT chk_m3_query_rules_scope
                CHECK (scope IN ('always', 'tables')),
            -- Same limits the API validator enforces, as a backstop for any
            -- other writer.
            CONSTRAINT chk_m3_query_rules_title_len
                CHECK (char_length(title) <= 120),
            CONSTRAINT chk_m3_query_rules_text_len
                CHECK (char_length(rule_text) <= 2000),
            CONSTRAINT chk_m3_query_rules_example_len
                CHECK (example_sql IS NULL OR char_length(example_sql) <= 4000),
            CONSTRAINT fk_m3_query_rules_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE
        );
    """)
    # The generation-time read filters on exactly these four columns.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_m3_query_rules_scope
            ON m3_query_rules (datasource_id, tenant_id, schema_name, enabled);
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_m3_query_rules_scope;")
    op.execute("DROP TABLE IF EXISTS m3_query_rules;")
