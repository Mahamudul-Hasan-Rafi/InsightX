"""app/modules/artifacts/schemas.py — "Shared files" sidebar (MinIO-backed chat artifacts)."""
from __future__ import annotations
from typing import Optional
from pydantic import BaseModel


class ArtifactSummary(BaseModel):
    id:               str
    artifact_type:    str            # 'csv' | 'chart_spec' | 'chart_image'
    title:            str
    filename:         str
    mime_type:        str
    size_bytes:       int
    conversation_id:  Optional[str] = None
    created_at:       str


class ArtifactListResponse(BaseModel):
    items:  list[ArtifactSummary]
    total:  int
    limit:  int
    offset: int


class ArtifactDownloadResponse(BaseModel):
    download_url:        str
    expires_in_seconds:  int
