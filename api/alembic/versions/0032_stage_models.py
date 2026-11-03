"""M9 model configuration: per-stage model choices

Revision ID: 0032_stage_models
Revises: 0031_feedback_review
Create Date: 2026-11-01

WHY THIS EXISTS
───────────────
The Settings modal offered four model slots (SQL generation, Narrative
writing, Column annotation, Embeddings). Pipeline stages added later (intent
classifier and verifier, conversational/domain gate, question resolver, table
reranker, query requirements planner, semantic critic) each borrowed one of
those slots or read a model name from `.env`, so an admin could not see or
change them without editing the server's environment and restarting it.

COLUMN on tenant_model_config
──────
  stage_models  JSONB NOT NULL DEFAULT '{}'
                {"<stage id>": {"provider": "ollama" | "openrouter",
                                "model": "<tag or OpenRouter id>"}}
                A stage with no key keeps exactly its earlier behaviour.
                Stage ids and validation: app/core/llm_stages.py and
                model_config.service.

Not mapped on the TenantModelConfig ORM model. Every LLM call reads that
model, so a mapped column would make every call fail on a database without
this revision; it is read through to_jsonb(row) (valid before and after) and
written with Core SQL. alembic/env.py::_CORE_ONLY_COLUMNS keeps autogenerate
from proposing to drop it.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0032_stage_models"
down_revision: Union[str, None] = "0031_feedback_review"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE tenant_model_config
            ADD COLUMN IF NOT EXISTS stage_models JSONB NOT NULL DEFAULT '{}'::jsonb
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE tenant_model_config DROP COLUMN IF EXISTS stage_models")
