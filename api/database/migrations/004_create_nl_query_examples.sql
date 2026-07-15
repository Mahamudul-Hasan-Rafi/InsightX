-- =============================================================================
-- 004_create_nl_query_examples.sql  —  M3: curated few-shot examples
-- =============================================================================
-- Run order: after 003_create_nl_query.sql
--
-- Creates:
--   nl_query_examples — hand-picked, known-correct NL→SQL pairs.
--
-- Why this table exists (as opposed to only nl_query_history)
-- ──────────────────────────────────────────────────────────────
-- fetch_few_shot_examples() (knowledge_base/few_shot.py) previously only
-- drew from nl_query_history rows marked is_correct=TRUE — which starts
-- empty for every new datasource/schema and only fills in as analysts
-- thumbs-up results over time. This table lets a domain expert (or a
-- training-data export) seed proven examples up front, scoped to one
-- datasource + schema exactly like nl_query_history, so few-shot prompting
-- has good examples from the very first query.
-- =============================================================================

CREATE TABLE IF NOT EXISTS nl_query_examples (
    id              UUID         NOT NULL DEFAULT gen_random_uuid(),
    datasource_id   UUID         NOT NULL,
    tenant_id       VARCHAR(100) NOT NULL,
    schema_name     VARCHAR(255) NOT NULL,

    -- The natural-language question this example answers.
    question        TEXT         NOT NULL,

    -- The known-correct SQL for that question.
    example_sql     TEXT         NOT NULL,

    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_nlq_examples PRIMARY KEY (id)
);

-- Fast lookup scoped to one datasource + schema (mirrors idx_nlq_datasource).
CREATE INDEX IF NOT EXISTS idx_nlq_examples_datasource
    ON nl_query_examples (datasource_id, tenant_id, schema_name);
