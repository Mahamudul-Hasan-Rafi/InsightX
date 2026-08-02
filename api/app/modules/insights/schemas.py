"""
app/modules/insights/schemas.py

M4 — Create Insight. "Save as Insight" now generates a whole-conversation
PDF report — see app/db/models/insight.py's module docstring.
"""
from __future__ import annotations
from pydantic import BaseModel, Field
from typing import Optional


class InsightGenerateRequest(BaseModel):
    """POST /api/v1/insights/ — generates a report PDF for an ENTIRE conversation."""
    conversation_id: str = Field(..., min_length=1)
    title:            str = Field(..., min_length=1, max_length=255)


class InsightSummary(BaseModel):
    """List-item shape for GET /api/v1/insights/ — deliberately lightweight."""
    id:               str
    title:            str
    datasource_id:    str
    datasource_name:  Optional[str] = None
    conversation_id:  Optional[str] = None
    created_at:       str


class InsightListResponse(BaseModel):
    items:  list[InsightSummary]
    total:  int
    limit:  int
    offset: int


class InsightDetail(BaseModel):
    """Full shape for GET /api/v1/insights/{id} — everything the PDF viewer needs."""
    id:                str
    title:             str
    datasource_id:     str
    datasource_name:   Optional[str] = None
    conversation_id:   Optional[str] = None
    pdf_filename:      str
    pdf_size_bytes:    int
    pdf_download_url:  str
    created_at:        str
    updated_at:        str


class InsightDownloadResponse(BaseModel):
    """Response for GET /api/v1/insights/{id}/download — mirrors ArtifactDownloadResponse."""
    download_url:        str
    expires_in_seconds:  int
