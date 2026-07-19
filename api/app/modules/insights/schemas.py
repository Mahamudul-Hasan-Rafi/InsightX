"""
app/modules/insights/schemas.py

M4 — Create Insight / US 111863 + US 111864.
"""
from __future__ import annotations
from typing import Any, Optional
from pydantic import BaseModel, Field


class ResultSnapshot(BaseModel):
    """
    Point-in-time copy of a query result, captured at save time so the
    insight can be viewed instantly without re-running the SQL first.
    Mirrors the shape app/modules/chat/schemas.py's MessageResponse already
    uses for columns/rows, plus the same `visualization` envelope shape
    (see visualization.interface.ts's `Visualization` on the frontend).
    """
    columns:       list[str]                 = Field(default_factory=list)
    rows:          list[list[Any]]            = Field(default_factory=list)
    row_count:     int                        = 0
    visualization: Optional[dict[str, Any]]   = None


class InsightCreatePayload(BaseModel):
    """Body for POST /api/v1/insights/ — 'Save as Insight' from a chat result bubble."""
    title:         str = Field(..., min_length=1, max_length=255)
    nl_query:      str = Field(..., min_length=1)
    sql:           str = Field(..., min_length=1)
    datasource_id: str
    schema_name:   Optional[str] = None
    chart_type:    str = Field(default="data_table", max_length=50)
    result_schema: ResultSnapshot

    # Optional traceability back to the chat turn this was saved from.
    source_conversation_id: Optional[str] = None
    source_message_id:      Optional[str] = None


class InsightSummary(BaseModel):
    """List-item shape for GET /api/v1/insights/ — deliberately lightweight (no result rows)."""
    id:               str
    title:            str
    chart_type:       str
    datasource_id:    str
    datasource_name:  Optional[str] = None
    created_at:        str


class InsightListResponse(BaseModel):
    items:       list[InsightSummary]
    total:       int
    limit:       int
    offset:      int


class InsightDetail(BaseModel):
    """Full shape for GET /api/v1/insights/{id} — everything the viewer (US 111864) needs."""
    id:                str
    tenant_id:         str
    user_id:           str
    title:             str
    nl_query:          str
    sql:               str
    datasource_id:     str
    datasource_name:   Optional[str] = None
    schema_name:       Optional[str] = None
    chart_type:        str
    result_schema:     ResultSnapshot
    created_at:        str
    updated_at:        str


class InsightRerunResponse(BaseModel):
    """
    Response for POST /api/v1/insights/{id}/rerun — re-executes the saved
    SQL against the live datasource and returns a FRESH snapshot (the
    insight's stored result_schema is also updated to this fresh copy, so
    the "last known good" snapshot always reflects the most recent
    successful re-run).
    """
    id:            str
    result_schema: ResultSnapshot
    exec_ms:       int
