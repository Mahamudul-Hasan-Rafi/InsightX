/**
 * lib/types/interface/features/artifact.interface.ts
 *
 * "Shared files" sidebar — mirrors api/app/modules/artifacts/schemas.py.
 */

/** All three are actually produced now: 'csv' and 'chart_image' via the
 * explicit per-item download-or-share popup (see DownloadOrSharePopup.tsx),
 * 'chart_spec' only exists on any older rows saved before that popup
 * replaced the previous automatic archiving. */
export type ArtifactType = 'csv' | 'chart_spec' | 'chart_image';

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
