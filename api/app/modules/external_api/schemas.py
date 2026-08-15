"""app/modules/external_api/schemas.py — M11 API keys + external NL-to-SQL."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

# Mirrors API_KEY_PREFIXES in app/db/models/api_key.py.
KeyEnvironment = Literal["live", "test"]


# ─────────────────────────────────────────────────────────────────────────────
# Admin key management (internal, Keycloak-protected)
# ─────────────────────────────────────────────────────────────────────────────

class ApiKeyCreateRequest(BaseModel):
    name:        str            = Field(..., min_length=1, max_length=255)
    scopes:      list[str]      = Field(..., min_length=1)
    environment: KeyEnvironment = "live"


class ApiKeyResponse(BaseModel):
    """A key as listed. Never contains the secret."""
    id:              str
    name:            str
    # e.g. "ix_live_" — the environment marker, safe to display.
    key_prefix:      str
    last_four:       str
    scopes:          list[str]
    created_by:      str
    created_by_name: Optional[str] = None
    last_used_at:    Optional[str] = None
    revoked_at:      Optional[str] = None
    created_at:      str
    # Derived server-side rather than recomputed in the UI, so "is this key
    # usable right now" has exactly one definition.
    is_active:       bool


class ApiKeyCreatedResponse(ApiKeyResponse):
    """
    The 201 response, and the ONLY place the raw secret ever appears.

    It is not stored — see app/db/models/api_key.py. If the caller loses it,
    the key must be revoked and replaced; there is no recovery path, and that
    is the intended property.
    """
    api_key: str


class ApiKeyListResponse(BaseModel):
    items: list[ApiKeyResponse]
    total: int


class ApiKeyScopeOption(BaseModel):
    """One selectable capability, for the create-key form."""
    scope: str
    label: str


class ApiKeyScopesResponse(BaseModel):
    """
    Served from API_KEY_SCOPES so the frontend picker can't drift from the
    vocabulary the backend actually validates against.
    """
    scopes: list[ApiKeyScopeOption] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# External surface (X-API-Key authenticated)
# ─────────────────────────────────────────────────────────────────────────────

class ExternalQueryRequest(BaseModel):
    question:    str = Field(..., min_length=1, max_length=2000,
                             description="A plain-English question about the data.")
    schema_name: str = Field(..., min_length=1, max_length=255,
                             description="Schema within the datasource to query.")


class ExternalQueryColumn(BaseModel):
    name: str
    type: Optional[str] = None


class ExternalQueryResponse(BaseModel):
    """
    Deliberately narrower than the internal NLQueryResponse.

    Story 116901 specifies `{sql, columns, rows, narrative}`. Internal-only
    fields the pipeline also returns — query_id, model_used, tables_used,
    exec_ms, visualization — are withheld: they describe how InsightX is
    configured internally (which LLM, which tables were selected), and an
    external contract that exposed them would be far harder to change later.
    """
    sql:       str
    columns:   list[ExternalQueryColumn] = Field(default_factory=list)
    rows:      list[dict[str, Any]]      = Field(default_factory=list)
    row_count: int = 0
    narrative: str = ""


class ExternalDatasource(BaseModel):
    """One datasource a key may query. Connection details are never included."""
    id:             str
    name:           str
    engine:         str
    default_schema: Optional[str] = None


class ExternalDatasourceListResponse(BaseModel):
    items: list[ExternalDatasource]
    total: int
