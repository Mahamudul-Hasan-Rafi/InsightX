# Legacy SQL migrations — historical / baseline source

> **These files are frozen. Do NOT add new `.sql` files here.**
> Schema changes now go through **Alembic** — see `api/alembic/README.md`.


These hand-numbered `.sql` files (`001`…`018`) built the InsightX metadata
schema **before Alembic was adopted**. They are retained for two reasons:

1. **They are the source of the Alembic baseline.** Revision
   `0001_baseline` (`api/alembic/versions/0001_baseline_metadata_schema.py`)
   executes these files in order to reproduce the full pre-Alembic schema on a
   fresh database — including the objects the ORM cannot express (pgvector
   extension + HNSW index, the Apache AGE graph, CHECK constraints, grants).
   **Deleting these files will break `alembic upgrade head` on a fresh DB.**

2. **Historical provenance** of how the schema evolved.

Notes:
- `011_insights_become_reports.sql` is a near-duplicate of
  `011_insights_pdf_export.sql`; the baseline executes only the latter.
- The column additions that used to live in `main.py`'s startup (default_schema,
  is_active, is_discovered, narrative_summary, visualization, pii_flag,
  sensitivity_tag) are folded into the baseline as idempotent shims.

To make a schema change, edit the ORM models and run
`alembic revision --autogenerate -m "…"` (see `api/alembic/README.md`).
