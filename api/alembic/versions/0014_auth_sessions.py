"""M10: auth_sessions table (server-side BFF login sessions)

Revision ID: 0014_auth_sessions
Revises: 0013_repair_age_join_graph
Create Date: 2026-09-27

THE BUG THIS FIXES
──────────────────
Users holding many per-table client roles (e.g. a "dba" user granted a whole
schema) could never sign in — they looped between /api/auth/me (401) and the
Keycloak login endpoint forever, while insightx-admin worked fine.

Cause: the BFF stored the raw Keycloak tokens in browser cookies, and the
access token carries every client role the user holds. Past ~40–50 table
grants it exceeds the 4096-byte per-cookie limit, and browsers silently drop
an oversized Set-Cookie. /me never saw an access_token, and Keycloak's still
live SSO session bounced every /login straight back to the same failure.

The fix moves the tokens server-side into this table; the browser keeps only a
fixed-size opaque session id. See app/db/models/auth_session.py (column
rationale) and app/core/session_store.py (read/write path).

Idempotent (CREATE ... IF NOT EXISTS), matching every other revision here.
Nothing to backfill: existing browser sessions simply re-authenticate once
(silently, via Keycloak SSO) after deploy.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0014_auth_sessions"
down_revision: Union[str, None] = "0013_repair_age_join_graph"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS auth_sessions (
            -- SHA-256 hex of the session-id cookie value; the raw value is
            -- never stored, so a leaked row cannot be replayed as a cookie.
            id          VARCHAR(64)  NOT NULL,

            -- Keycloak `sub` — non-secret, for operator lookup only.
            user_sub    VARCHAR(100),

            -- AES-256-GCM ciphertext (credential_encryptor format) of the
            -- JSON {access_token, refresh_token, id_token}. TEXT because token
            -- size scales with the user's role count — the reason this table
            -- exists at all.
            tokens      TEXT         NOT NULL,

            -- Session end = Keycloak refresh_expires_in, extended on refresh.
            expires_at  TIMESTAMPTZ  NOT NULL,

            created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_auth_sessions PRIMARY KEY (id)
        );

        CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires_at
            ON auth_sessions (expires_at);

        CREATE INDEX IF NOT EXISTS idx_auth_sessions_user_sub
            ON auth_sessions (user_sub);
    """)


def downgrade() -> None:
    # Dropping the table signs every user out (their session ids no longer
    # resolve) — harmless, they re-authenticate via Keycloak SSO.
    op.execute("DROP TABLE IF EXISTS auth_sessions;")
