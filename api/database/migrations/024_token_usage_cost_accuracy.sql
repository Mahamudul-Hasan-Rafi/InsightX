-- =============================================================================
-- 024_token_usage_cost_accuracy.sql
--
-- M9 — Token Usage Tracking. Closes the gap between this app's "estimated
-- cost" tile and OpenRouter's actual billed spend.
--
-- WHAT WAS WRONG (three independent causes, all fixed in code; these two
-- columns are what the fix needs to persist):
--
--   1. Streamed calls recorded NO tokens at all. langchain-openai only
--      auto-enables `stream_usage` when no custom base_url is set, and the
--      OpenRouter client always sets one — so `stream_options.include_usage`
--      was never sent. Most of the NL-to-SQL pipeline streams, so most cloud
--      calls landed here with NULL tokens and $0.00 cost. (Fixed in
--      app/core/llm_factory.py; no schema change needed.)
--
--   2. Cache hits were billed at the full prompt rate. OpenRouter reports a
--      substantial cache hit rate for this workload and prices cached input
--      far below fresh input, so charging every input token at
--      `pricing.prompt` systematically OVER-estimated. `cached_tokens`
--      records the hit count so the split can be priced correctly.
--      NOTE: cached_tokens is a SUBSET of prompt_tokens, never an addition —
--      summing the two would double-count the input.
--
--   3. Cost was always ESTIMATED, never the provider's own number.
--      OpenRouter returns an authoritative `usage.cost` per call when the
--      request opts in, and that figure accounts for per-request fees, BYOK
--      fees and which upstream provider actually served the request — none
--      of which a per-token estimate can see. `is_estimated` records which
--      of the two produced `estimated_cost_usd`, so a future discrepancy can
--      be attributed rather than guessed at.
--
-- `is_estimated` defaults TRUE, which is the correct reading of every row
-- written before this migration: all of them were computed locally.
--
-- The column name `estimated_cost_usd` is deliberately NOT renamed. It is
-- read by app/modules/model_config/token_usage_service.py's aggregation and
-- by the Settings modal; renaming buys nothing and breaks both. `is_estimated`
-- carries the distinction instead.
--
-- Idempotent (ADD COLUMN IF NOT EXISTS), matching every other migration here.
-- =============================================================================

ALTER TABLE token_usage_log
    ADD COLUMN IF NOT EXISTS cached_tokens INTEGER;

ALTER TABLE token_usage_log
    ADD COLUMN IF NOT EXISTS is_estimated BOOLEAN NOT NULL DEFAULT TRUE;

COMMENT ON COLUMN token_usage_log.cached_tokens IS
    'Prompt-cache hits. A SUBSET of prompt_tokens, billed at the cache rate.';

COMMENT ON COLUMN token_usage_log.is_estimated IS
    'FALSE when estimated_cost_usd is the provider''s own reported cost; '
    'TRUE when this application computed it from catalog prices.';
