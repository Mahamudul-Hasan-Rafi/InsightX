// web/lib/types/interface/features/modelConfig.interface.ts
//
// M9 — TypeScript types mirroring api/app/modules/model_config/schemas.py.
// Keep in sync when Pydantic models change.

/** Provider a task is routed to today. Mirrors backend Literal["ollama","openrouter"]. */
export type ModelProvider = "ollama" | "openrouter";

/** The four LLM tasks the codebase uses. Embedding is intentionally not switchable to cloud. */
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

  // Per-task provider switches
  provider_sql:        ModelProvider;
  provider_narrative:  ModelProvider;
  provider_annotation: ModelProvider;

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

  updated_at: string;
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

  provider_sql?:        ModelProvider;
  provider_narrative?:  ModelProvider;
  provider_annotation?: ModelProvider;

  /**
   * M9 Story 115263 — set/clear the tenant's monthly cloud-spend budget.
   *   undefined → keep the existing value
   *   0         → clear the budget (banner disabled)
   *   positive  → set / replace
   */
  monthly_budget_usd?:  number;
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
