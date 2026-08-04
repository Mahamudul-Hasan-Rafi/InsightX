/**
 * lib/types/interface/features/insightShare.interface.ts
 *
 * M6 — Export Insight (Feature 107130), Stories 115259 + 115260.
 * Mirrors the share models in api/app/modules/insights/schemas.py.
 *
 * ONE share record backs BOTH the shareable link and the embed widget —
 * `share_url` and `embed_url` are two renderings of the same token, and
 * revoking it kills both at once.
 *
 * A report share carries no refresh interval — an insight is a PDF, not a
 * re-runnable query. The embed picks up new versions on host-page reloads.
 */

/**
 * 'public'  — anyone with the URL, no InsightX session required.
 * 'private' — the viewer must be signed in AND their email must appear in
 *             `allowed_emails`.
 */
export type ShareVisibility = "public" | "private";

export interface CreateSharePayload {
  visibility: ShareVisibility;
  /** Required (and only meaningful) when visibility is 'private'. */
  allowed_emails?: string[];
  /** ISO-8601. Must be in the future; the backend rejects a past date. */
  expires_at?: string | null;
  /** Toggles the "Powered by InsightX" badge on the embed. */
  watermark?: boolean;
}

export interface InsightShare {
  id: string;
  insight_id: string;
  share_token: string;
  visibility: ShareVisibility;
  allowed_emails: string[] | null;
  watermark: boolean;
  expires_at: string | null;
  /** Set once revoked. Revocation is soft — the row is kept for the audit trail. */
  revoked_at: string | null;
  /** Server-computed: not revoked AND not past its expiry. */
  is_active: boolean;
  /** Assembled server-side from FRONTEND_URL, so deployments behind a different host stay correct. */
  share_url: string;
  embed_url: string;
  created_by: string;
  created_at: string;
}

export interface ShareListResult {
  items: InsightShare[];
  total: number;
}

/**
 * What GET /api/v1/public/insights/{token} returns.
 *
 * Deliberately NARROW — no `datasource_id`, `datasource_name`,
 * `conversation_id`, `current_version`, `tenant_id`, `user_id`. A share link
 * grants "look at this report", not "learn what workspace it came from or
 * what else exists in that workspace". `pdf_download_url` is the CURRENT
 * head PDF, minted per request, so a new version replaces it on next visit.
 */
export interface PublicInsightView {
  title: string;
  watermark: boolean;
  pdf_download_url: string;
  created_at: string;
}
