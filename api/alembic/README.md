# Database Migrations (Alembic)

Alembic is the **single source of truth** for the InsightX **metadata database**
schema (PostgreSQL: `insightx_meta`). It replaces the previous ad-hoc approach
(hand-numbered `.sql` files + `create_all()` on startup + `ALTER TABLE` shims in
`main.py`), none of which tracked what had been applied.

> **Scope:** Alembic migrates **only** the InsightX metadata DB. The customer /
> target datasources InsightX queries at runtime (Oracle / PostgreSQL / MSSQL)
> are **never** migrated — they are introspected read-only elsewhere in the app.

---

## TL;DR

```bash
cd api
# apply all pending migrations (also run automatically by the container entrypoint)
alembic upgrade head
# create a new migration after changing ORM models
alembic revision --autogenerate -m "add foo to bar"   # then REVIEW the file
alembic upgrade head
# where is the DB now?
alembic current
```

Migrations run **automatically on deploy** via `api/entrypoint.sh`
(`alembic upgrade head` → `uvicorn`). You rarely run them by hand in production.

---

## ⚠️ One-time adoption on the EXISTING database (do this once)

Your production/dev metadata DB **already has the full schema** (built by the
legacy `.sql` files). You must tell Alembic the DB is *already at the baseline*
so it does **not** try to recreate everything.

```bash
cd api
pip install -r requirements.txt          # installs alembic

# 1) Mark the existing DB as baselined — this ONLY writes the alembic_version
#    row; it does NOT execute revision 0001. Never run `upgrade` first here.
alembic stamp 0001_baseline

# 2) Verify
alembic current                          # -> 0001_baseline (head)

# 3) Prove the baseline matches the live DB: autogenerate must be EMPTY.
alembic revision --autogenerate -m "verify baseline"
#    Open the generated file — upgrade()/downgrade() should be empty (`pass`).
#    If so, DELETE it (it was only a check). If it is NOT empty, the ORM models
#    have drifted from the DB — reconcile before proceeding.
```

A **fresh** database (new environment, CI, a teammate's laptop) is different —
there you just run `alembic upgrade head`, which executes `0001_baseline` and
builds the whole schema from the proven legacy SQL.

---

## Everyday workflow — adding a schema change

1. Edit the ORM models under `app/db/models/` (and add the module to
   `app/db/models/__init__.py` if it's new — Alembic only sees imported models).
2. Generate a migration:
   ```bash
   cd api && alembic revision --autogenerate -m "short description"
   ```
3. **Review the generated file** in `alembic/versions/`. Autogenerate is a
   draft, not gospel — check for accidental drops, and add anything Alembic
   can't infer (data migrations, pgvector/AGE objects, custom indexes) using
   `op.execute(...)`.
4. Apply locally: `alembic upgrade head`. Commit the migration file.
5. Deploy — the entrypoint applies it automatically.

---

## Design notes / guardrails

* **Sync driver at migration time.** `env.py` swaps the app's `asyncpg` URL for
  `psycopg2` (already a dependency). Migrations are a one-shot step and psycopg2
  handles multi-statement scripts, `DO $$…$$` blocks, Apache AGE session
  commands and `CREATE EXTENSION` cleanly. The running app still uses asyncpg.
* **Autogenerate safety** (`env.py`) — so a stray `--autogenerate` can never
  propose a destructive change:
  * Only the `public` schema is reflected → Apache AGE's `ag_catalog` is ignored.
  * Raw objects that exist in the DB but not in the ORM (e.g. the pgvector HNSW
    index) are **never dropped**.
  * `m3_table_embeddings.embedding` is `vector(1024)` in the DB but mapped as
    `Text` in the ORM → its type is **never diffed** (no accidental
    `ALTER … TYPE TEXT`, which would destroy embeddings).
* **The baseline (`0001_baseline`)** replays the legacy files in
  `api/database/migrations/` (skipping the duplicate `011_insights_become_reports.sql`)
  plus the former lifespan column shims. **Do not delete** those `.sql` files —
  they are the baseline's source. New changes go through Alembic, not new `.sql`.
* **Downgrade of the baseline is intentionally blocked.** To reset a dev DB,
  drop and recreate it; to revert production, restore from backup.

## CI drift check (recommended)

Add to CI to catch models changed without a migration:

```bash
cd api && alembic check     # exits non-zero if models and migrations disagree
```

## Restored migration chain (2026-10-11)

The original `0021_normalized_annotations` and `0022_m3_column_identity_index`
files are now present. `0023_intent_provenance` follows `0022` as its original
deployment note intended; `0024_datasource_profile` follows `0023`. There is one
head, with no merge or fabricated placeholder revisions. The shared metadata
database was upgraded from its existing `0022` stamp to `0024`; Alembic did not
reapply the supplied migrations there.

From `api/`, verify deployment using the repository interpreter:

```powershell
.venv/Scripts/python.exe -m alembic heads
.venv/Scripts/python.exe -m alembic current
.venv/Scripts/python.exe -m alembic upgrade head
```

Profiles are generated by schema indexing, then persisted in `datasource_profiles`.
Applying the migration alone does not generate a profile. The affected ORBHRM
profile was explicitly generated and committed from all 118 annotated tables
during this repair. See `NL_QUERY_PIPELINE.md` for the domain-coverage policy and
live follow-up verification. These commands migrate only metadata, not target
datasources.

## Code lookup branch merge (2026-10-27)

The generic lookup migration (`0026_generic_code_lookups`) and the historical
rule-assertion migration (`0027_rule_assertions`) were authored on different
branches. The latter had been applied to the shared metadata DB but its source
file was absent from this checkout. Its original file was restored from Git
history, then the no-op `0028_merge_code_branches` revision was added with both
as parents. This preserves existing revision stamps instead of reparenting an
already-applied migration. The on-disk graph now has one head; `alembic current`
reported `0027_rule_assertions` on the shared DB during this repair. No upgrade
was run as part of the merge-conflict fix. Check the target DB's stamp before
deploying, then let the normal deployment migration apply the missing branch.

## Context refinement and schema exploration merge (2026-11-02)

Merging `main` into `feat/context-refinement` brought two valid heads together:
`0033_drop_public_internal` and `0029_chat_schema_exploration`. The no-op
`0034_merge_context_schema` revision joins both without reparenting deployed
revisions. A deployment on either history applies the missing branch before
recording the merge head. No database migration was executed during this repair;
revision-graph tests and `alembic heads` validate the local chain only.
