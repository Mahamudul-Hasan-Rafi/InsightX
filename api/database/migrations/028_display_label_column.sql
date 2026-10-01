-- 028_display_label_column.sql
-- ────────────────────────────
-- Declare which column holds a table's HUMAN-READABLE LABEL.
--
-- WHY
-- ───
-- Migration 0014 added m3_code_lookup_sources.label_column so a discriminated
-- lookup's code can be turned into the name a question asked for. Ordinary
-- tables have exactly the same need and no way to express it.
--
-- Measured, in eval/phase3_shadow.py: a column pruner that keeps primary keys,
-- foreign keys, join columns and dates, then lexically matches the rest,
-- correctly keeps 18 of 19 golden cases' required columns and drops PYEMPNAM on
-- the nineteenth. The question there is "which employees who joined in 2021 had
-- more than 100 present days" — it never says "name", so nothing matches, and
-- PYEMPNAM is not a key, a join column or a date. It is simply what a human
-- means by "which employees".
--
-- No amount of selector cleverness recovers that: the question contains no
-- token pointing at the column. It has to be declared, exactly as
-- label_column is for lookups.
--
-- ALSO USEFUL BEYOND PRUNING: the same fact answers "ask for names, not codes"
-- at generation time, which this pipeline already has a prompt rule for
-- (commit 3695365) but no data behind.
--
-- Nullable with no default and no backfill: a table that never declares one
-- behaves exactly as before. Idempotent.

ALTER TABLE table_annotations
    ADD COLUMN IF NOT EXISTS display_label_column VARCHAR(255);

COMMENT ON COLUMN table_annotations.display_label_column IS
    'Column holding this table''s human-readable label (PYEMPMAS -> PYEMPNAM). The ordinary-table equivalent of m3_code_lookup_sources.label_column. Needed because a question saying "which employees" points at no token in PYEMPNAM, so the column can only be known by declaration.';
