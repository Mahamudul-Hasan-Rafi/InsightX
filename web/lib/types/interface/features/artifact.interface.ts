/**
 * lib/types/interface/features/artifact.interface.ts
 *
 * "Shared files" sidebar — mirrors api/app/modules/artifacts/schemas.py.
 */

export type ArtifactType = "csv" | "chart_spec" | "chart_image";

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
