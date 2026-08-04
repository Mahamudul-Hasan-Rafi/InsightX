-- ─────────────────────────────────────────────────────────────────────────────
-- 015_create_insight_versions.sql
--
-- M5 — Insight History & Versioning (Feature 107129, User Story 115255).
--
-- One row per saved version of a REPORT insight. Each row carries its own PDF
-- pointer, so `insight_versions` is not just history metadata — every version
-- is a self-contained, downloadable artifact.
--
-- WHY EACH VERSION HAS ITS OWN PDF
-- ────────────────────────────────
-- A "version" of a report is a re-render of the whole conversation as it
-- looked at save time. The conversation may have grown or been edited between
-- versions, and the LLM synthesis is non-deterministic — regenerating the PDF
-- from just the version's metadata would give a different document than what
-- the user saved. So we store the bytes.
--
-- The mapping between `insights.pdf_object_key` and the versions table:
--   • insights.pdf_object_key ALWAYS points at the head version's object.
--   • insight_versions.pdf_object_key points at THAT version's object.
--   • On restore, the new head row and the restored-from version share the
--     same object key — we do not duplicate PDF bytes for a restore.
--
-- ORDER OF WRITES ON CREATE / NEW-VERSION / RESTORE
-- ─────────────────────────────────────────────────
--   create insight →  1) upload PDF to MinIO under a fresh key
--                     2) INSERT insight (pdf_object_key = key, current_version = 1)
--                     3) INSERT insight_versions v1 (pdf_object_key = key)
--                     4) INSERT insight_audit_log (action = 'create')
--   new version    →  1) upload NEW PDF under a new key
--                     2) INSERT insight_versions v{n+1} (pdf_object_key = new key)
--                     3) UPDATE insights SET pdf_object_key = new key,
--                        pdf_filename = new name, pdf_size_bytes = new size,
--                        current_version = n+1
--                     4) INSERT insight_audit_log (action = 'new_version')
--   restore v{k}   →  1) INSERT insight_versions v{n+1} (pdf_object_key =
--                        v{k}.pdf_object_key)  ← same object, no re-upload
--                     2) UPDATE insights SET pdf_object_key = v{k}.pdf_object_key,
--                        pdf_filename = v{k}.pdf_filename, ...,
--                        current_version = n+1
--                     3) INSERT insight_audit_log (action = 'restore',
--                        restored_version = k)
--
-- Old versions are NEVER deleted or overwritten. That is what makes the
-- history tamper-evident and satisfies Story 115257's "never destructively
-- rewritten" requirement.
--
-- NO tenant_id COLUMN — deliberate. Every access path reaches a version
-- through its parent insight, which is already scoped by tenant_id AND user_id
-- (app/modules/insights/service.py::_get_owned_insight). Duplicating tenant_id
-- here would be a second source of truth that could drift.
--
-- Written idempotently, matching 013_create_tenant_model_config.sql's style.
-- Mirrored by app/db/models/insight_version.py — this file is the canonical,
-- reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE insight_versions TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS insight_versions (
    id             UUID         NOT NULL DEFAULT gen_random_uuid(),

    -- CASCADE: a version has no meaning without its insight. Deleting the
    -- insight takes its whole history with it — same reasoning as the M4
    -- artifact model, and correct for a personal per-user artifact system with
    -- no legal-hold requirement.
    insight_id     UUID         NOT NULL,

    -- Monotonic per insight, starting at 1. Allocated as MAX(version_number)+1
    -- inside the same transaction as the insert; the UNIQUE constraint below
    -- is the real guard against two concurrent saves landing on one number.
    version_number INTEGER      NOT NULL,

    -- The title AT THIS VERSION. Copied from insights.title at write time.
    -- Renaming an insight (PATCH /insights/{id}) does NOT bump the version and
    -- does NOT rewrite past rows — the timeline shows the historical title.
    title          VARCHAR(255) NOT NULL,

    -- ── Per-version PDF pointer ─────────────────────────────────────────────
    -- MinIO object key + filename + size. On restore, `pdf_object_key` on the
    -- new head version points at the SAME object as the version being
    -- restored — we do not duplicate bytes.
    pdf_object_key TEXT         NOT NULL,
    pdf_filename   VARCHAR(255) NOT NULL,
    pdf_size_bytes BIGINT       NOT NULL DEFAULT 0,

    -- ── Diff & summary payload ─────────────────────────────────────────────
    -- The LLM-generated narrative synthesis for this version, kept as plain
    -- text so the compare view can do a line-level diff between two versions
    -- WITHOUT re-running the LLM (Story 115256's diff would otherwise be
    -- prohibitively expensive and non-deterministic).
    synthesis      TEXT,

    -- How many assistant turns this version's report was built from — the
    -- other half of "what changed": v2 covering 15 turns vs v1 covering 12
    -- immediately explains the size-of-change without diffing text.
    turn_count     INTEGER      NOT NULL DEFAULT 0,

    -- Which conversation this version was generated from. Nullable + no FK
    -- because a conversation may be deleted after a version was saved from it
    -- (same reasoning as insights.conversation_id's ON DELETE SET NULL); the
    -- version itself is self-contained via its PDF pointer.
    source_conversation_id UUID,

    -- Keycloak `sub` of whoever saved this version, plus their display name
    -- captured at write time. The name is DENORMALISED on purpose — an audit
    -- record must keep showing who acted, even after the user is renamed or
    -- removed from Keycloak entirely.
    created_by      VARCHAR(100) NOT NULL,
    created_by_name VARCHAR(255),

    -- One-line human summary shown in the timeline, e.g.
    --   "Initial version — 12 turns"
    --   "Regenerated — 15 turns (+3)"
    --   "Restored from v2"
    -- Computed deterministically in Python by comparing turn counts — NOT an
    -- LLM call, so restore stays comfortably inside Story 115257's 30-second
    -- performance ceiling.
    change_summary  TEXT,

    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_insight_versions                PRIMARY KEY (id),
    CONSTRAINT uq_insight_versions_insight_version UNIQUE (insight_id, version_number),
    CONSTRAINT fk_insight_versions_insight        FOREIGN KEY (insight_id)
        REFERENCES insights (id) ON DELETE CASCADE
);

-- Covers the primary access pattern: "all versions for this insight, newest
-- first, paginated 20 at a time" (Story 115256).
CREATE INDEX IF NOT EXISTS idx_insight_versions_insight
    ON insight_versions (insight_id, version_number DESC);