"""Add provider_embed + openrouter_embed_model to tenant_model_config

Revision ID: 0011_openrouter_embed_provider
Revises: 0010_add_datasource_foreign_keys
Create Date: 2026-09-06

M9 — OpenRouter embedding support (1024-dim only).

WHAT THIS REVERSES
──────────────────
`013_create_tenant_model_config.sql` deliberately shipped WITHOUT a
`provider_embed` column, and its block comment says so: "Embedding is
intentionally NOT switchable... so there is no provider_embed column." That
was the right call at the time — Ollama's `/api/tags` exposes no dimension
metadata, so the only defensible embed-model list was a hand-curated,
Ollama-specific allow-list (`app/core/model_allowlist.OLLAMA_EMBED_MODELS_1024D`).

OpenRouter changes the calculus because it exposes a SEPARATE catalog
endpoint (`GET /embeddings/models` — not the `GET /models` chat catalog,
which does not list embedding models at all). That lets a tenant's chosen
OpenRouter embedding model be verified against LIVE metadata at save time,
and then confirmed outright by a real one-off embedding call that measures
the returned vector — see `model_config/service.py::upsert_config` and
`_verify_openrouter_embed_dimension`. A measured 1024 is a stronger
guarantee than membership in a static list, which is what makes it safe to
let embedding become switchable at all.

THE DIMENSION LOCK IS STILL ABSOLUTE. `m3_table_embeddings.embedding` is
`vector(1024)` and the knowledge-graph column embeddings are too; a
differently-sized producer invalidates every stored row. This migration adds
a provider switch, NOT a dimension switch.

WHY ALEMBIC AND NOT A .sql FILE
───────────────────────────────
`api/database/migrations/` is frozen — it is the replay source for the
`0001_baseline` revision, and `tests/test_alembic_migrations.py` fails on any
unexpected file there. The feature branch this was ported from predates that
freeze and carried a `019_openrouter_embed_provider.sql`, which would also
have collided with two existing `019_` prefixes. It was discarded in favour
of this revision.

Existing rows backfill via the column DEFAULT — no data migration needed.
Idempotent (`ADD COLUMN IF NOT EXISTS` + a DO-block guard for the CHECK,
since Postgres has no native `ADD CONSTRAINT IF NOT EXISTS`), matching
013/014's discipline. Mirrored by `app/db/models/model_config.py`.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0011_openrouter_embed_provider"
down_revision: Union[str, None] = "0010_add_datasource_foreign_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE tenant_model_config
            ADD COLUMN IF NOT EXISTS provider_embed         VARCHAR(20) NOT NULL DEFAULT 'ollama',
            ADD COLUMN IF NOT EXISTS openrouter_embed_model VARCHAR(200);
    """)

    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'chk_tmc_provider_embed'
            ) THEN
                ALTER TABLE tenant_model_config
                    ADD CONSTRAINT chk_tmc_provider_embed
                    CHECK (provider_embed IN ('ollama','openrouter'));
            END IF;
        END $$;
    """)

    op.execute("""
        COMMENT ON COLUMN tenant_model_config.provider_embed IS
            'ollama | openrouter — which side get_embeddings() resolves to for this tenant. Unlike the other three provider_* switches, an OpenRouter pick here is verified against the live GET /embeddings/models catalog''s dimensions field AND a real measured embedding call at save time (upsert_config), not just a static allow-list.';
    """)
    op.execute("""
        COMMENT ON COLUMN tenant_model_config.openrouter_embed_model IS
            'OpenRouter embedding model id (e.g. baai/bge-m3). Must produce exactly 1024 dimensions, verified at save time. NULL unless provider_embed=''openrouter''.';
    """)


def downgrade() -> None:
    # Constraint first: dropping the column it guards would fail otherwise on
    # some Postgres versions, and DROP CONSTRAINT IF EXISTS is unconditionally
    # safe when the column is already gone.
    op.execute("ALTER TABLE tenant_model_config DROP CONSTRAINT IF EXISTS chk_tmc_provider_embed;")
    op.execute("""
        ALTER TABLE tenant_model_config
            DROP COLUMN IF EXISTS openrouter_embed_model,
            DROP COLUMN IF EXISTS provider_embed;
    """)
