/**
 * lib/types/interface/features/insight.interface.ts
 *
 * M4 — Create Insight. "Save as Insight" now generates a whole-conversation
 * PDF report (mirrors api/app/modules/insights/schemas.py) instead of
 * snapshotting a single query result.
 */

export interface InsightGeneratePayload {
  conversation_id: string;
  title: string;
}

export interface InsightSummary {
  id: string;
  title: string;
  datasource_id: string;
  datasource_name: string | null;
  conversation_id: string | null;
  pdf_filename: string;
  pdf_size_bytes: number;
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
  datasource_id: string;
  datasource_name: string | null;
  conversation_id: string | null;
  pdf_filename: string;
  pdf_size_bytes: number;
  pdf_download_url: string;
  created_at: string;
  updated_at: string;
}

export interface InsightDownloadResult {
  download_url: string;
  expires_in_seconds: number;
  pdf_download_url: string;
  created_at: string;
  updated_at: string;
}
