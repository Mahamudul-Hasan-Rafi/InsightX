"""
app/db/models/model_config.py

M9 — Model Configuration (Ollama + OpenRouter).

TenantModelConfig — a single row per tenant that describes:
  - Which local (Ollama) models to use for each of the four LLM tasks
    the codebase performs (sql, narrative, annotation, embed),
    plus the Ollama base URL to talk to.
  - Optional cloud (OpenRouter) picks for the three non-embedding tasks,
    plus an encrypted OpenRouter API key, an optional custom endpoint,
    and per-task provider switches (`provider_sql` / `provider_narrative`
    / `provider_annotation` — 'ollama' or 'openrouter').

Embedding is dimension-locked to 1024 (the `m3_table_embeddings.embedding`
column is `vector(1024)`, and the knowledge graph's kg_column_embeddings
index is also fixed at 1024), but — unlike the three chat/narrative/
annotation tasks — it is NOT single-provider: `provider_embed` lets a
tenant pick OpenRouter for embedding too, as long as the chosen model
reports `dimensions=1024` in OpenRouter's live `GET /embeddings/models`
catalog. The Ollama side still uses a static allow-list
(`app/core/model_allowlist.OLLAMA_EMBED_MODELS_1024D`) because Ollama's
`/api/tags` exposes no dimension metadata to check against; OpenRouter's
pick is verified dynamically instead. Both paths are enforced in
`app/modules/model_config/service.py::upsert_config` (see
`alembic/versions/0011_openrouter_embed_provider.py` for the migration that added this).

The OpenRouter API key is stored using the SAME AES-256-GCM encryptor
already used for datasource credentials (see
`app/modules/datasources/credential_encryptor.py`) — same
`CREDENTIAL_ENCRYPTION_KEY` env var. NEVER surfaced through the API;
`GET /api/v1/model-config/` returns only a boolean `has_api_key`.

See:
  - `database/migrations/013_create_tenant_model_config.sql` — canonical DDL.
  - `app/core/llm_factory.py` — the single call site every LLM invocation
    in the codebase now uses, which reads this table per-request.
"""
import uuid
from datetime import datetime
from typing import Optional

from decimal import Decimal

from sqlalchemy import Boolean, Index, Numeric, String, Text, UniqueConstraint, CheckConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class TenantModelConfig(Base):
    __tablename__ = "tenant_model_config"

    __table_args__ = (
        # One row per tenant — enforced both here (for create_all()) and by
        # the SQL migration's uq_tenant_model_config_tenant constraint.
        UniqueConstraint("tenant_id", name="uq_tenant_model_config_tenant"),
        Index("idx_tenant_model_config_tenant", "tenant_id"),
        # These mirror the migration's CHECK constraints so tools that read
        # metadata off the ORM (e.g. Alembic autogenerate, one day) see the
        # same guardrails the raw SQL has.
        CheckConstraint("provider_sql        IN ('ollama','openrouter')", name="chk_tmc_provider_sql"),
        CheckConstraint("provider_narrative  IN ('ollama','openrouter')", name="chk_tmc_provider_narrative"),
        CheckConstraint("provider_annotation IN ('ollama','openrouter')", name="chk_tmc_provider_annotation"),
        CheckConstraint("provider_embed      IN ('ollama','openrouter')", name="chk_tmc_provider_embed"),
    )

    id:        Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str]       = mapped_column(String(100), nullable=False)

    # ── Local (Ollama) picks — always required ──
    ollama_base_url:          Mapped[str] = mapped_column(String(500), nullable=False)
    ollama_sql_model:         Mapped[str] = mapped_column(String(200), nullable=False)
    ollama_narrative_model:   Mapped[str] = mapped_column(String(200), nullable=False)
    ollama_annotation_model:  Mapped[str] = mapped_column(String(200), nullable=False)
    ollama_embed_model:       Mapped[str] = mapped_column(String(200), nullable=False,
                                                          comment="Must be in app/core/model_allowlist.OLLAMA_EMBED_MODELS_1024D (pgvector dim lock).")

    # ── Cloud (OpenRouter) picks — nullable; only meaningful when use_cloud=TRUE ──
    use_cloud:                     Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    openrouter_endpoint:           Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # AES-256-GCM ciphertext ("iv_hex:tag_hex:ciphertext_hex") — reuses
    # app/modules/datasources/credential_encryptor.py's encrypt/decrypt.
    openrouter_encrypted_api_key:  Mapped[Optional[str]] = mapped_column(Text, nullable=True,
                                                                         comment="AES-256-GCM ciphertext — see credential_encryptor.py.")
    openrouter_sql_model:          Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    openrouter_narrative_model:    Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    openrouter_annotation_model:   Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # Must report dimensions=1024 in OpenRouter's live GET /embeddings/models
    # catalog — verified at save time in upsert_config, not just a static
    # allow-list (see alembic/versions/0011_openrouter_embed_provider.py).
    openrouter_embed_model:        Mapped[Optional[str]] = mapped_column(String(200), nullable=True)

    # ── Per-task provider switch ──
    # Explicit VARCHAR strings rather than an ENUM/Literal so a future third
    # provider can be added by a migration + one CHECK-constraint edit,
    # without needing a schema-wide enum ALTER.
    provider_sql:        Mapped[str] = mapped_column(String(20), nullable=False, default="ollama")
    provider_narrative:  Mapped[str] = mapped_column(String(20), nullable=False, default="ollama")
    provider_annotation: Mapped[str] = mapped_column(String(20), nullable=False, default="ollama")
    provider_embed:      Mapped[str] = mapped_column(String(20), nullable=False, default="ollama")

    # ── M9 Story 115263 — monthly cloud-spend budget threshold ──
    # NULL = no budget set; the Settings modal's alert banner never fires.
    # A positive value is compared against the running total of the current
    # calendar month (`token_usage_log` sum of `estimated_cost_usd`). At 80%
    # of this value the banner turns amber; at 100% it turns red. See
    # `token_usage_service.compute_budget_status`.
    #
    # NUMERIC(10,2), not FLOAT — accounting math, and matches the migration.
    monthly_budget_usd:  Mapped[Optional[Decimal]] = mapped_column(
        Numeric(10, 2), nullable=True,
        comment="Tenant-wide monthly cloud LLM budget in USD. NULL = disabled.",
    )

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
