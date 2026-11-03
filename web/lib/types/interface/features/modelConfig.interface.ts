// web/lib/types/interface/features/modelConfig.interface.ts
//
// M9 — TypeScript types mirroring api/app/modules/model_config/schemas.py.
// Keep in sync when Pydantic models change.

/** Provider a task is routed to today. Mirrors backend Literal["ollama","openrouter"]. */
export type ModelProvider = "ollama" | "openrouter";

/**
 * The four LLM tasks the codebase uses. Embedding CAN be switched to
 * OpenRouter (unlike earlier), but only to a model reporting exactly 1024
 * output dimensions in OpenRouter's live embeddings catalog — see
 * `provider_embed`/`openrouter_embed_model` below and
 * `getModelConfigAvailableCloudEmbed` in url.config.ts.
 */
export type ModelPurpose = "sql" | "narrative" | "annotation" | "embed";

/**
 * Effective model configuration for the caller's tenant.
 * Response of `GET /api/v1/model-config/`.
 *
 * IMPORTANT: `has_api_key` is a boolean presence flag — the raw or encrypted
 * OpenRouter API key is NEVER returned. Mirrors the datasource-response
 * `has_credentials` pattern.
 */
export interface ModelConfig {
  // Local (Ollama) — always populated
  ollama_base_url:         string;
  ollama_sql_model:        string;
  ollama_narrative_model:  string;
  ollama_annotation_model: string;
  ollama_embed_model:      string;

  // Cloud (OpenRouter) — meaningful when use_cloud=true and has_api_key=true
  use_cloud:                   boolean;
  openrouter_endpoint:         string | null;
  has_api_key:                 boolean;
  openrouter_sql_model:        string | null;
  openrouter_narrative_model:  string | null;
  openrouter_annotation_model: string | null;
  openrouter_embed_model:      string | null;

  // Per-task provider switches
  provider_sql:        ModelProvider;
  provider_narrative:  ModelProvider;
  provider_annotation: ModelProvider;
  /** Unlike the three above, an 'openrouter' pick here is verified against
   *  OpenRouter's live embeddings catalog dimensions at save time. */
  provider_embed:      ModelProvider;

  /**
   * M9 Story 115263 — tenant-wide monthly cloud-spend budget in USD.
   * `null` = no budget set (banner never fires). PUT accepts `0` to CLEAR
   * an existing budget; positive numbers set / replace it.
   */
  monthly_budget_usd:  number | null;

  /**
   * Live rollup embedded in the response so the Settings modal can render
   * its banner without a second round trip. See BudgetStatus below.
   */
  budget_status:       BudgetStatus | null;

  /** Per-stage choices that are stored; a stage absent here uses its Default. */
  stage_models:           Record<string, StageModelChoice>;
  /** Every configurable pipeline stage, with what its Default resolves to now. */
  stages:                 StageInfo[];
  /** false = the database lacks migration 0032; choices cannot be saved yet. */
  stage_models_available: boolean;

  updated_at: string;
}

// ── Per-stage model choices (backend app/core/llm_stages.py) ─────────────

export interface StageModelChoice {
  provider: ModelProvider;
  model:    string;
}

export interface StageDefault {
  provider:      ModelProvider;
  model:         string;
  /** The Settings slot the stage borrows: "sql" | "narrative" | "annotation". */
  follows:       string;
  follows_label: string;
  /** "server_setting" = a model named in the server's .env decides;
   *  "slot" = the borrowed slot decides (and changes with it). */
  source:        "server_setting" | "slot";
}

export interface StageInfo {
  id:          string;
  label:       string;
  description: string;
  default:     StageDefault;
}

/** Tier drives the Settings-modal budget banner colour + visibility. */
export type BudgetTier = "ok" | "warn" | "over" | "disabled";

export interface BudgetStatus {
  /** null when the admin hasn't set a budget yet. */
  monthly_budget_usd:      number | null;
  /** Sum of estimated_cost_usd in `token_usage_log` for the current calendar month. */
  current_month_spend_usd: number;
  /** null when budget is unset. Otherwise spend / budget (may exceed 1.0). */
  fraction_used:           number | null;
  /**
   * 'disabled' → hide the banner.
   * 'ok'       → hide the banner (< 80%).
   * 'warn'     → amber banner (≥ 80%).
   * 'over'     → red banner (≥ 100%).
   */
  tier:                    BudgetTier;
  /** ISO timestamp of the first-of-month boundary this rollup covers. */
  window_start:            string;
}

/**
 * Partial update payload for `PUT /api/v1/model-config/`.
 * Every field optional — send only what changed.
 *
 * `openrouter_api_key` special semantics:
 *   - undefined  → keep the existing key
 *   - ""         → wipe the key (also sets use_cloud=false server-side)
 *   - non-empty  → replace with this new key (encrypted before write)
 */
export interface ModelConfigUpsert {
  ollama_base_url?:         string;
  ollama_sql_model?:        string;
  ollama_narrative_model?:  string;
  ollama_annotation_model?: string;
  ollama_embed_model?:      string;

  use_cloud?:                   boolean;
  openrouter_endpoint?:         string;
  openrouter_api_key?:          string;
  openrouter_sql_model?:        string;
  openrouter_narrative_model?:  string;
  openrouter_annotation_model?: string;
  openrouter_embed_model?:      string;

  provider_sql?:        ModelProvider;
  provider_narrative?:  ModelProvider;
  provider_annotation?: ModelProvider;
  provider_embed?:      ModelProvider;

  /**
   * M9 Story 115263 — set/clear the tenant's monthly cloud-spend budget.
   *   undefined → keep the existing value
   *   0         → clear the budget (banner disabled)
   *   positive  → set / replace
   */
  monthly_budget_usd?:  number;

  /** Partial: a stage id absent = unchanged; null = back to Default. */
  stage_models?: Record<string, StageModelChoice | null>;
}

// ── Available-models catalogs ────────────────────────────────────────────

export interface AvailableLocalModel {
  name:   string;
  size?:  number | null;
  family?: string | null;
}

export interface AvailableLocalModelsResponse {
  all_models:       AvailableLocalModel[];
  /** Filtered subset — only 1024-dim embed candidates from the allow-list. */
  embed_candidates: AvailableLocalModel[];
  ollama_reachable: boolean;
  error_message?:   string | null;
}

export interface AvailableCloudModel {
  id:              string;
  name:            string;
  context_length?: number | null;
  prompt_price?:   number | null;
  completion_price?: number | null;
  /** True if this model is on the tool-calling capability allow-list. */
  supports_tools:  boolean;
}

export interface AvailableCloudModelsResponse {
  models:        AvailableCloudModel[];
  error_message?: string | null;
}

/**
 * One OpenRouter EMBEDDING catalog entry (`GET /api/v1/embeddings/models`
 * — a separate endpoint from the chat catalog above, which doesn't list
 * embedding models at all). Deliberately a separate type from
 * `AvailableCloudModel`: no `context_length`/`completion_price`/
 * `supports_tools`, but a `dimensions` field the picker filters on.
 */
export interface AvailableCloudEmbedModel {
  id:          string;
  name:        string;
  /**
   * Best-effort dimension(s) this model can produce, parsed server-side
   * from OpenRouter's free-text model description — the live catalog has
   * NO structured dimensions field at all. A list because some models
   * (e.g. voyageai/voyage-4) support several selectable output sizes.
   * Empty = unconfirmed by this heuristic, NOT proof of incompatibility —
   * the picker shows such models rather than hiding them; the real
   * authority is the live embed-and-measure check the backend runs at
   * save time.
   */
  dimensions:  number[];
  prompt_price?: number | null;
}

export interface AvailableCloudEmbedModelsResponse {
  models:        AvailableCloudEmbedModel[];
  error_message?: string | null;
}

// ── Test OpenRouter key ──────────────────────────────────────────────────

export interface TestOpenRouterKeyRequest {
  api_key:  string;
  endpoint?: string;
}

export interface TestOpenRouterKeyResponse {
  ok:            boolean;
  label?:        string | null;
  is_free_tier?: boolean | null;
  usage?:        number | null;
  limit?:        number | null;
  message?:      string | null;
}

// ── Token usage (M9 Story 115263) ────────────────────────────────────────

/** Aggregation window for `GET /api/v1/model-config/usage`. */
export type UsagePeriod = "today" | "week" | "month";

export interface UsageTotals {
  total_tokens:   number;
  total_cost_usd: number;
  call_count:     number;
}

export interface UsageProviderRow {
  provider_name:  string;
  total_tokens:   number;
  total_cost_usd: number;
  call_count:     number;
}

export interface UsageDailyRow {
  /** ISO date, 'YYYY-MM-DD'. Zero-filled across the whole window. */
  date:           string;
  total_tokens:   number;
  total_cost_usd: number;
}

export interface UsageResponse {
  period:       UsagePeriod;
  window_start: string;
  totals:       UsageTotals;
  by_provider:  UsageProviderRow[];
  daily:        UsageDailyRow[];
}

// ── GET /usage/activity — OpenRouter-style activity from the app's log ────

export interface ActivityTotals {
  spend_usd:              number;
  requests:               number;
  tokens:                 number;
  prompt_tokens:          number;
  completion_tokens:      number;
  cached_tokens:          number;
  /** cached / prompt tokens; null when no prompt tokens were recorded. */
  cache_hit_rate:         number | null;
  /** Blended USD per 1M tokens; null when no tokens. */
  usd_per_million_tokens: number | null;
  /** Share of spend estimated from list prices rather than billed by OpenRouter. */
  estimated_spend_share:  number;
}

export interface ActivityDay {
  date:           string;   // local YYYY-MM-DD
  spend_usd:      number;
  requests:       number;
  tokens:         number;
  /** Aligned with UsageActivityResponse.chart_models. */
  spend_by_model: number[];
}

export interface ActivityModel {
  model:     string;
  spend_usd: number;
  requests:  number;
  tokens:    number;
}

export interface UsageActivityResponse {
  days:                  number;
  time_zone:             string;
  window_start:          string;
  previous_window_start: string;
  provider:              string;
  totals:                ActivityTotals;
  previous_totals:       ActivityTotals;
  /** Series of the stacked chart; may end with "Other". */
  chart_models:          string[];
  daily:                 ActivityDay[];
  models:                ActivityModel[];
  /** Local (Ollama) calls in the same window — free and not on the key. */
  local:                 { requests: number; tokens: number };
}
