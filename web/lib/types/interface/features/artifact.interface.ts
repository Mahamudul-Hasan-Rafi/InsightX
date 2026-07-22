/**
 * lib/types/interface/features/artifact.interface.ts
 *
 * "Shared files" sidebar — mirrors api/app/modules/artifacts/schemas.py.
 */

/**
 * 'pdf_report' and 'excel_export' are produced by the NL-query agent's
 * report-export tool loop (api/app/modules/nl_query/agent/nodes/
 * export_tool_node.py) — a PDF insight report (narrative + chart, see
 * chart_renderer.py's server-side matplotlib rendering) and an Excel
 * workbook of the raw result rows, respectively. Both are archived via the
 * SAME chat_artifacts table/MinIO bucket as csv/chart_spec/chart_image.
 */
export type ArtifactType =
  | "csv"
  | "chart_spec"
  | "chart_image"
  | "pdf_report"
  | "excel_export";

export interface ArtifactSummary {
  id: string;
  artifact_type: ArtifactType;
  title: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  conversation_id: string | null;
  created_at: string;
}

export interface ArtifactListResult {
  items: ArtifactSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface ArtifactDownloadResult {
  download_url: string;
  expires_in_seconds: number;
}

/** POST /api/v1/artifacts/csv — explicit "save this table to Shared files" action. */
export interface CsvArtifactPayload {
  title: string;
  columns: string[];
  rows: unknown[][];
  message_id: string;
  conversation_id?: string | null;
}
