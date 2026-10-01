"""
app/db/models/auth_session.py

Server-side store for BFF login sessions (M10 — Auth).

WHY THIS TABLE EXISTS
─────────────────────
The BFF used to hand the browser the three raw Keycloak tokens as HttpOnly
cookies (access_token / id_token / refresh_token). That silently breaks once a
token gets big: browsers DROP any cookie whose name + value exceeds 4096 bytes
— no error, no console warning in most browsers, the Set-Cookie is simply
ignored.

A Keycloak access token grows with every role the user holds, because
Keycloak stamps each assigned client role into `resource_access`. InsightX
provisions one client role PER TABLE ({datasource}:table:{table}:read — see
app/core/keycloak_roles.py), ~40 bytes each, so a user granted a whole schema
(a "dba" user, typically) crosses 4 KB at roughly 40–50 table grants. The
`insightx-admin` user carries a handful of roles and fit, which is why only
newly-provisioned, table-scoped users were affected.

The failure was an infinite redirect loop:
  callback sets cookies → browser drops the oversized access_token →
  /api/auth/me sees no access_token → 401 → /refresh "succeeds" but its new
  access_token cookie is dropped too → redirect to /login → Keycloak's own SSO
  session is still alive, so it skips the login form and sends a fresh code
  straight back to /callback → repeat forever.

Now the tokens live in THIS table and the browser holds only an opaque,
fixed-size session id (cookie `insightx_session`), so the number of roles a
user holds can no longer affect whether they can sign in.

SECURITY SHAPE
──────────────
* `id` is the SHA-256 hex digest of the cookie value, never the value itself —
  the same reasoning as api_keys.key_hash: a leaked row or DB backup cannot be
  replayed as a cookie. The raw id is 256 bits of secrets.token_urlsafe output,
  so a plain hash (no salt / work factor) is sufficient.
* `tokens` is AES-256-GCM ciphertext produced by credential_encryptor (same
  CREDENTIAL_ENCRYPTION_KEY and "iv:tag:ciphertext" format datasource
  credentials use). The tokens are bearer credentials and must never sit in
  the metadata DB in plaintext.

See alembic/versions/0020_auth_sessions.py — the canonical DDL.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    __table_args__ = (
        # Sweep of dead sessions: DELETE ... WHERE expires_at < now().
        Index("idx_auth_sessions_expires_at", "expires_at"),
        # Operator lookup: "which sessions does this Keycloak user have?"
        Index("idx_auth_sessions_user_sub", "user_sub"),
    )

    # SHA-256 hex of the raw session-id cookie value — exactly 64 chars.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)

    # Keycloak `sub` of the signed-in user. Non-secret; kept only so an
    # operator can find (or later bulk-revoke) one user's sessions. Nullable
    # because it is best-effort decoded from the token at sign-in.
    user_sub: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Encrypted JSON {access_token, refresh_token, id_token}. TEXT, not
    # VARCHAR(n): the whole point of this table is that token size is
    # unbounded (it scales with the user's role count).
    tokens: Mapped[str] = mapped_column(Text, nullable=False)

    # When the session dies — mirrors Keycloak's refresh_expires_in, pushed
    # forward on every successful /api/auth/refresh. A row past this is
    # treated as absent even before the sweep deletes it.
    #
    # DateTime(timezone=True) is MANDATORY: written from Python with aware
    # datetimes, and asyncpg rejects an aware value bound to a naive column
    # (same trap as api_keys.revoked_at / insight_shares.expires_at).
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
