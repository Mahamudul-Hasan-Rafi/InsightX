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
  `app/core/model_allowlist.OLLAMA_EMBED_MODELS_1024D` — not here, because
  the allow-list is a runtime-configurable list and we want the error to
  come back as a 400 with a helpful message ("model X isn't 1024-dim,
  which would break the vector index"). `openrouter_embed_model` is
  validated the same way but against OpenRouter's live
  `GET /embeddings/models` catalog instead of a static list — see
  `upsert_config` in `service.py`.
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
    openrouter_embed_model:      Optional[str] = None

    # ── Per-task provider switches ──
    provider_sql:        Provider
    provider_narrative:  Provider
    provider_annotation: Provider
    # Unlike the three above, an 'openrouter' pick here is verified against
    # OpenRouter's live GET /embeddings/models catalog at save time (the
    # dimensions field), not just a static allow-list — see upsert_config.
    provider_embed:      Provider

    # ── M9 Story 115263 — monthly cloud-spend budget + live status ──
    # `monthly_budget_usd` is the admin-set threshold (NULL = no budget /
    # banner never fires). `budget_status` is a live rollup that combines
    # that threshold with the running total for the current month, so the
    # Settings modal can render its banner without a second round trip.
    monthly_budget_usd: Optional[float] = None
    budget_status:      Optional["BudgetStatus"] = None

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
    openrouter_embed_model:      Optional[str]  = Field(None, max_length=200)

    provider_sql:        Optional[Provider] = None
    provider_narrative:  Optional[Provider] = None
    provider_annotation: Optional[Provider] = None
    provider_embed:      Optional[Provider] = None

    # ── M9 Story 115263 — the admin's monthly cloud-spend budget in USD ──
    # None = leave alone. A number ≥ 0 = set/replace. To CLEAR a budget
    # (turn the banner off), pass 0 — the service maps 0 to NULL. Choosing
    # 0-as-null rather than an explicit `None` because the frontend input
    # can't send "None" from a plain <input type=number> without extra
    # wiring, and 0 is a semantically obvious "no budget" value here.
    monthly_budget_usd: Optional[float] = Field(None, ge=0)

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
    # Filtered subset — only models in `OLLAMA_EMBED_MODELS_1024D`. Used to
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


class AvailableCloudEmbedModel(BaseModel):
    """
    One OpenRouter EMBEDDING catalog entry (`GET /api/v1/embeddings/models`
    — a separate endpoint from the chat catalog `GET /api/v1/models`, which
    doesn't list embedding models at all). Deliberately a separate schema
    from `AvailableCloudModel` rather than a bolt-on field: the two
    catalogs describe genuinely different things (a chat model has
    `context_length`/`completion_price`/tool-support; an embedding model
    has `dimensions` and no completion side at all).
    """
    id:            str
    name:          str
    # Best-effort dimension(s) this model can produce, parsed from
    # OpenRouter's free-text model `description` — the live catalog has NO
    # structured dimensions field at all (confirmed by inspecting the raw
    # response directly; earlier design assumed one existed and was wrong).
    # A list because some models (e.g. voyageai/voyage-4) support several
    # selectable output sizes. Empty list = the description didn't mention
    # a parseable dimension count — NOT proof of incompatibility, just
    # unconfirmed by this heuristic. The frontend picker shows a model
    # unless its dimensions are CONFIRMED to exclude 1024; the real
    # authority is the live embed-and-measure check at save time (see
    # service._verify_openrouter_embed_dimension).
    dimensions:    list[int]       = []
    prompt_price:  Optional[float] = None


class AvailableCloudEmbedModelsResponse(BaseModel):
    models:        list[AvailableCloudEmbedModel]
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


# ─────────────────────────────────────────────────────────────────────────
# M9 Story 115263 — Token usage & budget alerts
# ─────────────────────────────────────────────────────────────────────────


BudgetStatusTier = Literal["ok", "warn", "over", "disabled"]


class BudgetStatus(BaseModel):
    """
    Live rollup embedded in ModelConfigResponse so the Settings modal can
    render its banner without a second round trip. `tier` drives the
    banner colour: `disabled` hides it, `ok` hides it, `warn` shows amber,
    `over` shows red.
    """
    monthly_budget_usd:      Optional[float] = None
    current_month_spend_usd: float
    fraction_used:           Optional[float] = None
    tier:                    BudgetStatusTier
    window_start:            str


# Deferred-reference from `ModelConfigResponse.budget_status` — bind here.
# In Pydantic v2 the forward-ref resolves at first use, but calling this
# explicitly makes the error site obvious if BudgetStatus ever moves.
ModelConfigResponse.model_rebuild()


UsagePeriod = Literal["today", "week", "month"]


class UsageProviderRow(BaseModel):
    provider_name:  str
    total_tokens:   int
    total_cost_usd: float
    call_count:     int


class UsageDailyRow(BaseModel):
    date:           str  # 'YYYY-MM-DD'
    total_tokens:   int
    total_cost_usd: float


class UsageTotals(BaseModel):
    total_tokens:   int
    total_cost_usd: float
    call_count:     int


class UsageResponse(BaseModel):
    """
    GET /api/v1/model-config/usage?period=today|week|month.

    The daily series is ZERO-FILLED across the whole window (see
    `token_usage_service.get_usage`) so the frontend can draw a bar chart
    with a bar per day without further grouping.
    """
    period:       UsagePeriod
    window_start: str
    totals:       UsageTotals
    by_provider:  list[UsageProviderRow]
    daily:        list[UsageDailyRow]
