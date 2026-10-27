# Legacy SQL migrations — historical / baseline source

> **These files are frozen. Do NOT add new `.sql` files here.**
> Schema changes now go through **Alembic** — see `api/alembic/README.md`.

These hand-numbered `.sql` files currently run `001`…`028`, not just `001`…`018`
as an earlier version of this note claimed — **check the directory listing,
don't trust a number written here.** `001`-`018` genuinely predate Alembic.
`019`-`028` were added for a transitional period AFTER Alembic was adopted:
each one was paired with a mirrored, idempotency-guarded Alembic revision
(e.g. `026_hybrid_retrieval.sql` ↔ `api/alembic/versions/0016_hybrid_retrieval.py`)
so the DDL was a no-op on a fresh DB (the baseline's own glob, below, already
applied it) but still applied on an existing DB that predated that `.sql`
file. **That transitional pairing ended at Alembic
`0019_orbhrm_value_grounding.py`** — every revision from `0019` on has no
`.sql` counterpart here at all, which is the current and correct pattern.
The rule above (don't add new files here) has therefore been true since then;
it just wasn't always true before then, and this file didn't say so.

They are retained for two reasons:

1. **They are the source of the Alembic baseline.** Revision
   `0001_baseline` (`api/alembic/versions/0001_baseline_metadata_schema.py`)
   globs and executes every `.sql` file present in this directory, in order,
   to reproduce the full schema on a fresh database — including objects the
   ORM cannot express (pgvector extension + HNSW index, the Apache AGE graph,
   CHECK constraints, grants). **Deleting these files will break
   `alembic upgrade head` on a fresh DB.**

2. **Historical provenance** of how the schema evolved.

Notes:
- `011_insights_become_reports.sql` is a near-duplicate of
  `011_insights_pdf_export.sql`; the baseline executes only the latter.
- `014_add_discovery_method.sql` physically contains a SECOND, unrelated
  migration appended after the first — its internal header still reads
  `-- 014_insight_query_snapshot.sql` even though no file by that name exists
  on disk (an earlier draft split it out, then it was merged back in without
  the header being updated). Don't go looking for that filename.
- There are two different files both prefixed `020`
  (`020_create_activity_log.sql` and `020_datasource_context_version.sql`) —
  unrelated to each other, and unrelated to Alembic's OWN, independently
  numbered `0020_auth_sessions.py`. The two directories' numbers are separate
  sequences; a matching prefix between them means nothing.
- The column additions that used to live in `main.py`'s startup (default_schema,
  is_active, is_discovered, narrative_summary, visualization, pii_flag,
  sensitivity_tag) are folded into the baseline as idempotent shims.

To make a schema change, edit the ORM models and run
`alembic revision --autogenerate -m "…"` (see `api/alembic/README.md`). Do
not add a new file to this directory.
