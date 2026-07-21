/**
 * lib/types/interface/features/artifact.interface.ts
 *
 * "Shared files" sidebar — mirrors api/app/modules/artifacts/schemas.py.
 */

/**
 * 'chart_image' is included here so Modals.tsx's icon/label lookup tables
 * type-check even though nothing in the current backend
 * (api/app/modules/artifacts/service.py) ever creates this artifact_type —
 * only 'csv' and 'chart_spec' are actually produced today. Rendering real
 * chart images (PNG/SVG) was explicitly out of scope for this pass (no
 * server-side rendering pipeline exists) — see the M4 implementation notes.
 * If that ever gets built, this type is already wired up to receive it.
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
