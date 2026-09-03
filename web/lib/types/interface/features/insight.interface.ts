/**
 * lib/types/interface/features/insight.interface.ts
 *
 * Mirrors api/app/modules/insights/schemas.py — keep the two in sync.
 *
 * An insight is a whole-conversation PDF REPORT. Versioning applies to
 * reports: saving from chat can either create a NEW report (v1) or bump an
 * existing report to a new version (v2, v3, …) by regenerating its PDF from
 * the now-longer conversation.
 *
 * `pdf_*` fields are ALWAYS the current head version's PDF — every insight
 * has one. Per-version PDFs live behind
 * GET /insights/{id}/versions/{n}/download.
 */

/** POST /api/v1/insights/ — create a NEW report (version 1). */
export interface InsightGeneratePayload {
  conversation_id: string;
  title: string;
}

/** POST /api/v1/insights/{id}/versions — add another version to an existing report. */
export interface NewVersionPayload {
  conversation_id: string;
}

/** PATCH /api/v1/insights/{id} — rename only. */
export interface InsightRenamePayload {
  title: string;
}

export interface InsightSummary {
  id: string;
  title: string;
  // A report outlives its source datasource being deleted (backend FK is
  // ON DELETE SET NULL) — never assume this is present.
  datasource_id: string | null;
  datasource_name: string | null;
  conversation_id: string | null;
  current_version: number;
  created_at: string;
}

export interface InsightListResult {
  items: InsightSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface InsightDetail {
  id: string;
  title: string;
  // A report outlives its source datasource being deleted (backend FK is
  // ON DELETE SET NULL) — never assume this is present.
  datasource_id: string | null;
  datasource_name: string | null;
  conversation_id: string | null;
  current_version: number;
  pdf_filename: string;
  pdf_size_bytes: number;
  pdf_download_url: string;
  created_at: string;
  updated_at: string;
}

export interface InsightDownloadResult {
  download_url: string;
  expires_in_seconds: number;
}
