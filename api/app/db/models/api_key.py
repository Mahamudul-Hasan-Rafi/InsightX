"""
app/db/models/api_key.py

M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).

Long-lived credentials for third-party applications calling the external
NL-to-SQL surface. An external integrator has no InsightX session, so
`app/modules/external_api/` authenticates on an `X-API-Key` header validated
against this table rather than a Keycloak bearer token.

Only the SHA-256 hash of a key is stored — the raw value is returned exactly
once, by the endpoint that mints it, and is unrecoverable afterwards. See
database/migrations/022_create_api_keys.sql for why SHA-256 rather than
bcrypt, and why key_prefix/last_four exist despite not being in the story's
column list.

See database/migrations/022_create_api_keys.sql — the canonical DDL.
"""
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import DateTime, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base

# ─────────────────────────────────────────────────────────────────────────────
# Scope vocabulary
#
# Single source of truth, so the admin endpoint validates against the same
# tuple the external guard checks and the frontend's picker renders. There is
# deliberately no DB CHECK constraint on `scopes` — it is a JSONB array, and a
# constraint over array contents would have to be rewritten every time a scope
# is added. Validation lives in external_api/service.py::create_api_key.
#
# Scopes are additive capabilities, NOT a role hierarchy: holding
# 'nl_query:execute' does not imply 'datasource:read'.
# ─────────────────────────────────────────────────────────────────────────────

SCOPE_NL_QUERY_EXECUTE = "nl_query:execute"
SCOPE_DATASOURCE_READ  = "datasource:read"

API_KEY_SCOPES: tuple[str, ...] = (
    SCOPE_NL_QUERY_EXECUTE,  # POST /external/nl-query/{ds}/query
    SCOPE_DATASOURCE_READ,   # GET  /external/nl-query/datasources
)

# Human-readable labels for the Developers page. Kept next to the vocabulary
# so a new scope can't be added without someone deciding how it reads.
API_KEY_SCOPE_LABELS: dict[str, str] = {
    SCOPE_NL_QUERY_EXECUTE: "Run queries",
    SCOPE_DATASOURCE_READ:  "List sources",
}

# Environment markers. The prefix is the only visible difference between a key
# pointed at production data and one used from a staging app, so it is worth
# having the vocabulary in one place rather than as string literals.
KEY_PREFIX_LIVE = "ix_live_"
KEY_PREFIX_TEST = "ix_test_"
API_KEY_PREFIXES: tuple[str, ...] = (KEY_PREFIX_LIVE, KEY_PREFIX_TEST)


class ApiKey(Base):
    __tablename__ = "api_keys"

    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_api_keys_hash"),
        Index("idx_api_keys_tenant_time", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)

    name: Mapped[str] = mapped_column(String(255), nullable=False)

    # SHA-256 hex digest of the raw key — exactly 64 chars.
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    # Non-secret display fragments, so the UI can render ix_live_••••••••8Kd2
    # without ever holding the key. See the migration header.
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    last_four:  Mapped[str] = mapped_column(String(8),  nullable=False)

    # e.g. ["nl_query:execute"] — validated against API_KEY_SCOPES on write.
    scopes: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default="[]")

    created_by:      Mapped[str]           = mapped_column(String(100), nullable=False)
    created_by_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # DateTime(timezone=True) is MANDATORY here — this and revoked_at are the
    # only columns on this model written from Python with timezone-aware
    # datetimes (external_api/service.py uses datetime.now(timezone.utc)), and
    # asyncpg rejects an aware value bound to a naive column ("can't subtract
    # offset-naive and offset-aware datetimes"). Same trap and the same fix as
    # app/db/models/insight_share.py's expires_at/revoked_at and
    # app/db/models/glossary.py's last_applied_at.
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Non-NULL = revoked. Soft, so the audit record of the key survives.
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
