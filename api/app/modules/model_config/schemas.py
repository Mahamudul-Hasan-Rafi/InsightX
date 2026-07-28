"""
app/modules/model_config/schemas.py

M9 — Pydantic request/response models for the Model Configuration API.

DESIGN NOTES
────────────
- The response `ModelConfigResponse` NEVER carries the OpenRouter API key
  in any form. Instead it exposes a boolean `has_api_key`. This mirrors
  `datasources/schemas.py::DatasourceResponse.has_credentials` — same
  "presence flag, never the value" pattern.
- On `PUT /api/v1/model-config/`, the `openrouter_api_key` field is
  optional: absent = keep the existing key; empty string = wipe the key;
  non-empty string = replace the key.
- `ollama_embed_model` is validated at the service layer against
  `app/core/model_allowlist.EMBED_MODELS_1024D` — not here, because the
  allow-list is a runtime-configurable list and we want the error to
  come back as a 400 with a helpful message ("model X isn't 1024-dim,
  which would break the vector index").
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


# ─────────────────────────────────────────────────────────────────────────
# Effective configuration — what GET returns and PUT accepts.
# ─────────────────────────────────────────────────────────────────────────


Provider = Literal["ollama", "openrouter"]


class ModelConfigResponse(BaseModel):
    """Effective model config for the caller's tenant."""

    # ── Local (Ollama) — always populated ──
    ollama_base_url:         str
    ollama_sql_model:        str
    ollama_narrative_model:  str
    ollama_annotation_model: str
    ollama_embed_model:      str

    # ── Cloud (OpenRouter) — populated when `use_cloud=True` and a key is saved ──
    use_cloud:                  bool
    openrouter_endpoint:        Optional[str] = None
    has_api_key:                bool = False
    openrouter_sql_model:        Optional[str] = None
    openrouter_narrative_model:  Optional[str] = None
    openrouter_annotation_model: Optional[str] = None

    # ── Per-task provider switches ──
    provider_sql:        Provider
    provider_narrative:  Provider
    provider_annotation: Provider

    updated_at: str


class ModelConfigUpsert(BaseModel):
    """
    PUT body. Every field optional so the frontend can send only what
    changed — an unset field means "leave whatever's currently saved
    alone." Deliberately mirrors GlossaryTermUpdate's partial-update
    convention.
    """
    ollama_base_url:         Optional[str] = Field(None, min_length=1, max_length=500)
    ollama_sql_model:        Optional[str] = Field(None, min_length=1, max_length=200)
    ollama_narrative_model:  Optional[str] = Field(None, min_length=1, max_length=200)
    ollama_annotation_model: Optional[str] = Field(None, min_length=1, max_length=200)
    ollama_embed_model:      Optional[str] = Field(None, min_length=1, max_length=200)

    use_cloud:                   Optional[bool] = None
    openrouter_endpoint:         Optional[str]  = Field(None, max_length=500)
    # None = keep the existing key. Empty string = wipe. Any other value
    # = replace with this new key (encrypted before write). Never returned
    # by the GET path — see ModelConfigResponse.has_api_key above.
    openrouter_api_key:          Optional[str]  = None
    openrouter_sql_model:        Optional[str]  = Field(None, max_length=200)
    openrouter_narrative_model:  Optional[str]  = Field(None, max_length=200)
    openrouter_annotation_model: Optional[str]  = Field(None, max_length=200)

    provider_sql:        Optional[Provider] = None
    provider_narrative:  Optional[Provider] = None
    provider_annotation: Optional[Provider] = None

    @field_validator("openrouter_endpoint")
    @classmethod
    def _strip_trailing_slash(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v:
            return None
        return v.rstrip("/")


# ─────────────────────────────────────────────────────────────────────────
# Available-models catalogs — populate the picker dropdowns.
# ─────────────────────────────────────────────────────────────────────────


class AvailableLocalModel(BaseModel):
    """One installed Ollama model tag returned by `/api/tags`."""
    name:      str
    size:      Optional[int] = None
    family:    Optional[str] = None


class AvailableLocalModelsResponse(BaseModel):
    all_models:       list[AvailableLocalModel]
    # Filtered subset — only models in `EMBED_MODELS_1024D`. Used to
    # populate the embedding-model dropdown.
    embed_candidates: list[AvailableLocalModel]
    # `None` when the Ollama server didn't answer — the frontend renders
    # a warning banner instead of an empty dropdown.
    ollama_reachable: bool
    error_message:    Optional[str] = None


class AvailableCloudModel(BaseModel):
    """One OpenRouter catalog entry (`GET /api/v1/models`)."""
    id:              str
    name:            str
    context_length:  Optional[int]   = None
    prompt_price:    Optional[float] = None
    completion_price: Optional[float] = None
    # Advisory hint from `app/core/model_allowlist.EXPORT_TOOL_CAPABLE_HINTS`.
    supports_tools:  bool = False


class AvailableCloudModelsResponse(BaseModel):
    models:        list[AvailableCloudModel]
    # `None` when the caller has no saved key (400 instead) or the
    # OpenRouter server didn't answer.
    error_message: Optional[str] = None


# ─────────────────────────────────────────────────────────────────────────
# OpenRouter key test — `POST /test-openrouter`
# ─────────────────────────────────────────────────────────────────────────


class TestOpenRouterKeyRequest(BaseModel):
    api_key:  str = Field(..., min_length=1)
    endpoint: Optional[str] = Field(None, max_length=500)


class TestOpenRouterKeyResponse(BaseModel):
    ok:           bool
    label:        Optional[str] = None
    is_free_tier: Optional[bool] = None
    usage:        Optional[float] = None
    limit:        Optional[float] = None
    # Human-readable failure message when `ok=False` — surfaced verbatim
    # to the frontend "Verify key" pill.
    message:      Optional[str] = None
