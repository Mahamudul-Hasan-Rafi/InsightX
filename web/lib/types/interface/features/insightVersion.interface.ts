/**
 * lib/types/interface/features/insightVersion.interface.ts
 *
 * M5 — Insight History & Versioning (Feature 107129).
 * Mirrors the version/audit models in api/app/modules/insights/schemas.py.
 *
 * `insight_versions` is a COMPLETE append-only log. Each row is a
 * self-contained downloadable artifact: it carries its own PDF pointer plus
 * the synthesis text (for the compare view) and the turn count at that
 * point. Restoring an old version APPENDS a new row rather than deleting
 * anything, so `version_number` only ever grows.
 */

/**
 * One timeline entry — the full PDF pointer + synthesis + turn_count come
 * with the list response, so the compare view can render entirely from what's
 * already loaded and the Download button on a row needs no follow-up fetch.
 */
export interface InsightVersionSummary {
  id: string;
  insight_id: string;
  version_number: number;
  title: string;
  pdf_filename: string;
  pdf_size_bytes: number;
  /** A fresh pre-signed URL for THIS version's PDF, minted at list time. */
  pdf_download_url: string;
  /** LLM synthesis snapshot — word-level diffed in the compare view (see VersionDiff.tsx). */
  synthesis: string | null;
  turn_count: number;
  /** Keycloak `sub` of whoever saved this version. */
  created_by: string;
  /** Display name captured at write time, so it survives a rename in Keycloak. */
  created_by_name: string | null;
  /** Deterministic one-liner, e.g. "Regenerated — 15 turns (+3)". */
  change_summary: string | null;
  created_at: string;
}

export interface InsightVersionListResult {
  items: InsightVersionSummary[];
  total: number;
  limit: number;
  offset: number;
}

/** Matches the CHECK constraint on insight_audit_log.action. */
export type InsightAuditAction =
  | "create"
  | "update"        // metadata-only, currently just title rename
  | "new_version"   // fresh PDF became the head
  | "restore"
  | "share"
  | "revoke_share"
  | "export"
  | "delete";

export interface InsightAuditEntry {
  id: string;
  insight_id: string;
  action: InsightAuditAction;
  /** Only set for action === 'restore' — the version restored FROM. */
  restored_version: number | null;
  /** Per-action context, e.g. { version_number: 3 } or { format: 'pdf' }. */
  details: Record<string, unknown> | null;
  performed_by: string;
  performed_by_name: string | null;
  created_at: string;
}

export interface InsightAuditListResult {
  items: InsightAuditEntry[];
  total: number;
  limit: number;
  offset: number;
}
