"""
app/db/models/token_usage.py

M9 — Model Configuration (Feature 107133, User Story 115263).

TokenUsageLog — one row per LLM call, written by the logging tap inside
`app/core/llm_factory.py::get_chat` after each LangChain response completes.

WHY A DEDICATED TABLE RATHER THAN A COLUMN ON `insights` / `chat_messages`
─────────────────────────────────────────────────────────────────────────
LLM calls happen from a LOT of places — intent classifier, table selector,
SQL generator, narrative writer, annotation generator, export tool, and any
future node. Piggybacking on the domain tables would force every one of them
to know how to compute + attach usage, and make cross-cutting aggregation
(the monthly-total banner in the Settings modal) into an N-way join. A tiny
append-only log lets the tap in `llm_factory` be the SINGLE writer, and
`token_usage_service.get_usage` a single reader.

Reader stays fast even at millions of rows thanks to the two indexes in
`018_token_usage_tracking.sql`: `(tenant_id, created_at DESC)` for the
"totals for this month" range scan, `(tenant_id, provider_name, created_at)`
for the per-provider daily bucket.

SEE:
  - `database/migrations/018_token_usage_tracking.sql` — canonical DDL,
    plus the migration note on why `estimated_cost_usd` is stored at
    write time (catalog prices drift).
  - `app/modules/model_config/token_usage_service.py` — the readers.
"""
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Boolean, DateTime, Index, Integer, Numeric, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class TokenUsageLog(Base):
    __tablename__ = "token_usage_log"

    __table_args__ = (
        Index("idx_token_usage_tenant_time", "tenant_id", "created_at"),
        Index("idx_token_usage_tenant_provider_time", "tenant_id", "provider_name", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)

    # Free-text (no CHECK constraint) so adding a third provider later
    # doesn't need a migration on this table.
    provider_name: Mapped[str] = mapped_column(String(50), nullable=False)
    use_case:      Mapped[str] = mapped_column(String(30), nullable=False)
    model_name:    Mapped[str] = mapped_column(String(200), nullable=False)

    # All three nullable because some streaming call paths never produce a
    # final usage report — the row is still worth writing as "one call
    # happened", but a missing count must not inflate the total.
    prompt_tokens:     Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    total_tokens:      Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Prompt-cache HITS, a SUBSET of prompt_tokens (not an addition). Billed
    # far below the normal prompt rate, so pricing every input token at the
    # full rate systematically over-estimated the bill.
    cached_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # USD. Either the provider's OWN reported cost for this exact call (see
    # is_estimated below) or, failing that, catalog price × tokens.
    # 0.00 for local Ollama calls. NUMERIC not FLOAT — accounting math.
    estimated_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal("0"),
    )

    # False when estimated_cost_usd came straight from the provider
    # (OpenRouter's `usage.cost`), True when this app computed it. Without
    # this the two were indistinguishable once stored, so there was no way to
    # tell a drift from OpenRouter's dashboard from a pricing bug on our side
    # — which is precisely the question that prompted adding it.
    is_estimated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true"), default=True,
    )

    # DateTime(timezone=True) is mandatory: token_usage_service compares this
    # column against timezone-aware period boundaries (`_period_start` returns
    # UTC-aware datetimes for month-to-date budget rollups). Binding an aware
    # value to a naive column raises "can't subtract offset-naive and
    # offset-aware datetimes" inside asyncpg — same trap that bit
    # insight_shares.expires_at (see glossary.py's last_applied_at write-up
    # for the reference case).
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
