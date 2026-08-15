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
