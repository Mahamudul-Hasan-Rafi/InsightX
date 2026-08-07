-- ─────────────────────────────────────────────────────────────────────────────
-- 006_create_chat_artifacts.sql
--
-- "Shared files" sidebar — a per-user index over MinIO-backed chat
-- artifacts (CSV exports of query results, JSON chart specs). The actual
-- bytes live in MinIO (see api/app/core/object_storage.py and
-- docs/MINIO_SETUP.md); this table is only the metadata index —
-- `object_key` points at the MinIO object.
--
-- Written idempotently, matching 001_create_datasources.sql's style. Also
-- mirrored by app/main.py's startup create_all() from
-- app/db/models/artifact.py.
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS chat_artifacts (
    id               UUID         NOT NULL DEFAULT gen_random_uuid(),
    tenant_id        VARCHAR(100) NOT NULL,
    user_id          VARCHAR(100) NOT NULL,

    -- SET NULL (not CASCADE): deleting a conversation must not delete the
    -- artifact out from under the user — see app/db/models/artifact.py's
    -- docstring for the Teams/Slack "files outlive the channel history"
    -- analogy this is modeled on.
    conversation_id  UUID REFERENCES chat_conversations(id) ON DELETE SET NULL,
    message_id       UUID,

    artifact_type    VARCHAR(20)  NOT NULL,
    title            VARCHAR(255) NOT NULL,
    filename         VARCHAR(255) NOT NULL,
    object_key       TEXT         NOT NULL,
    mime_type        VARCHAR(100) NOT NULL,
    size_bytes       BIGINT       NOT NULL DEFAULT 0,

    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_chat_artifacts PRIMARY KEY (id),
    CONSTRAINT chk_artifact_type CHECK (artifact_type IN ('csv', 'chart_spec', 'chart_image'))
);

CREATE INDEX IF NOT EXISTS idx_artifacts_tenant_user ON chat_artifacts (tenant_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_artifacts_conversation ON chat_artifacts (conversation_id);
