"""
app/modules/model_config/token_usage_service.py

M9 — Model Configuration, User Story 115263 (Token Usage Tracking & Budget
Alerts). Sits alongside the pre-existing `service.py` (config CRUD) so the
token-logging concern doesn't inflate that file.

TWO CALLERS
───────────
1. `app/core/llm_factory.py::get_chat` — writes ONE row per LLM call after
   the LangChain response completes. That call site uses `record_usage_safe`
   (background-task + own AsyncSession + swallow-all-errors), so a failed
   log write can never bring down a chat turn that has already produced a
   valid answer.
2. `app/modules/model_config/router.py::get_usage` — reads aggregated
   totals for the Settings modal (`GET /api/v1/model-config/usage`).

BUDGET STATUS
─────────────
`compute_budget_status(tenant_id, db)` returns a small struct describing:
  - the tenant's `monthly_budget_usd` (may be None → banner never shows)
  - the current-month running total (USD, cloud calls only — local Ollama
    is $0)
  - a status tier: 'ok' / 'warn' (≥80%) / 'over' (≥100%)

The frontend Settings modal renders a banner off those three fields.

WHY NO M7 NOTIFICATION HOOK YET
────────────────────────────────
Story 115263 says "reusing the M7 notification pattern where available, or a
simple banner if M7 isn't ready yet". M7 is documented as ⬜ Not started
(`CLAUDE.md`), so the in-modal banner IS the notification for now. The
banner logic reads the same `compute_budget_status` API — swapping it for a
real notification later means calling that function from a new NotificationS
producer, not rewriting this module.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.model_config import TenantModelConfig
from app.db.models.token_usage import TokenUsageLog

logger = logging.getLogger(__name__)


Period = Literal["today", "week", "month"]
BudgetStatusTier = Literal["ok", "warn", "over", "disabled"]


# ─────────────────────────────────────────────────────────────────────────
# OpenRouter catalog-price cache
#
# OpenRouter charges per-token, and its prices come from
# `openrouter_client.list_catalog`. We DO NOT want to hit that endpoint on
# every LLM call (LLM calls are already the slow path). Cache per-tenant
# with a short TTL so a price change in the catalog rolls in within one
# TTL window at most.
# ─────────────────────────────────────────────────────────────────────────

_CATALOG_TTL_SECONDS = 300  # 5 minutes — pricing rarely changes intra-day
_catalog_cache: dict[str, tuple[float, dict[str, tuple[Optional[float], Optional[float]]]]] = {}


async def _get_pricing_map(
    *, tenant_id: str, db: AsyncSession
) -> dict[str, tuple[Optional[float], Optional[float]]]:
    """
    Returns {model_id: (prompt_price_per_token, completion_price_per_token)}
    for the current tenant, cached for _CATALOG_TTL_SECONDS.

    Returns an empty dict on any failure — the caller treats "no known
    price" as $0.00, which is safe (a cost of 0 is honest for unknown
    models rather than blocking the log write).
    """
    now = time.monotonic()
    hit = _catalog_cache.get(tenant_id)
    if hit is not None and (now - hit[0]) < _CATALOG_TTL_SECONDS:
        return hit[1]

    # Lazy import to avoid a circular dep at module load: service.py imports
    # this file (from the /usage endpoint), and it also imports openrouter
    # helpers.
    from app.modules.model_config import service as model_cfg_service
    from app.modules.model_config import openrouter_client
    from app.modules.datasources.credential_encryptor import decrypt as decrypt_creds

    try:
        cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)
        if not cfg.openrouter_encrypted_api_key:
            # No key → no way to fetch pricing → treat everything as $0.
            _catalog_cache[tenant_id] = (now, {})
            return {}
        decrypted = decrypt_creds(cfg.openrouter_encrypted_api_key)
        api_key = str(decrypted.get("api_key") or "") if isinstance(decrypted, dict) else str(decrypted)
        if not api_key:
            _catalog_cache[tenant_id] = (now, {})
            return {}
        raw = await openrouter_client.list_catalog(api_key, cfg.openrouter_endpoint)
        if raw is None:
            # Non-fatal: reuse the previous cached map if we have one, else
            # empty. This means a temporary OpenRouter outage doesn't blank
            # out cost estimates.
            if hit is not None:
                return hit[1]
            _catalog_cache[tenant_id] = (now, {})
            return {}
    except Exception:  # pragma: no cover — belt-and-braces
        logger.exception("Failed to refresh OpenRouter catalog price cache for %s", tenant_id)
        if hit is not None:
            return hit[1]
        return {}

    pricing: dict[str, tuple[Optional[float], Optional[float]]] = {}
    for entry in raw:
        model_id = entry.get("id")
        if not model_id:
            continue
        p = entry.get("pricing") or {}
        pricing[model_id] = (_safe_float(p.get("prompt")), _safe_float(p.get("completion")))
    _catalog_cache[tenant_id] = (now, pricing)
    return pricing


def _safe_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _estimate_cost_usd(
    *,
    provider_name: str,
    model_name: str,
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    pricing_map: dict[str, tuple[Optional[float], Optional[float]]],
) -> Decimal:
    """
    Cost = (prompt_tokens × prompt_price) + (completion_tokens × completion_price).

    Local Ollama calls short-circuit to 0.00. Unknown OpenRouter models also
    yield 0.00 (honest: we can't estimate what we don't know), and are
    still logged so the token counts stay accurate.
    """
    if provider_name != "openrouter":
        return Decimal("0")
    if prompt_tokens is None and completion_tokens is None:
        return Decimal("0")
    prices = pricing_map.get(model_name)
    if prices is None:
        return Decimal("0")
    prompt_price, completion_price = prices
    total = 0.0
    if prompt_tokens and prompt_price is not None:
        total += prompt_tokens * prompt_price
    if completion_tokens and completion_price is not None:
        total += completion_tokens * completion_price
    # Six decimal places to match the NUMERIC(12,6) column. Anything shorter
    # would round pennies down for very-cheap models.
    return Decimal(f"{total:.6f}")


# ─────────────────────────────────────────────────────────────────────────
# Writer — called by llm_factory.get_chat's response tap
# ─────────────────────────────────────────────────────────────────────────


async def record_usage_safe(
    *,
    tenant_id: str,
    provider_name: str,
    use_case: str,
    model_name: str,
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    total_tokens: Optional[int],
) -> None:
    """
    Fire-and-forget insertion of one usage row.

    Runs in its OWN AsyncSessionLocal so it doesn't share (or block) the
    caller's request session — the LLM call may have been triggered from a
    request whose transaction is already committed by the time the streamed
    response finishes. Swallows every exception (logged as a warning): a
    failed log write must never surface as a user-visible chat error.
    """
    # Local import to sidestep a circular dep — this module is imported by
    # llm_factory, which is imported by app.main via router registration.
    from app.db.session import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            pricing = await _get_pricing_map(tenant_id=tenant_id, db=db)
            cost = _estimate_cost_usd(
                provider_name=provider_name,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                pricing_map=pricing,
            )
            db.add(TokenUsageLog(
                tenant_id=tenant_id,
                provider_name=provider_name,
                use_case=use_case,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                estimated_cost_usd=cost,
            ))
            await db.commit()
    except Exception:
        logger.warning(
            "Failed to record token usage for tenant=%s provider=%s use_case=%s (non-fatal)",
            tenant_id, provider_name, use_case, exc_info=True,
        )


# ─────────────────────────────────────────────────────────────────────────
# Readers — the GET /model-config/usage endpoint
# ─────────────────────────────────────────────────────────────────────────


def _period_start(period: Period, now: Optional[datetime] = None) -> datetime:
    """
    First-instant boundary for the requested aggregation window, in UTC.

    'today' = midnight of the current UTC day.
    'week'  = midnight of 6 days ago (rolling 7-day window ending today).
    'month' = midnight of the FIRST day of the current UTC month (calendar
              month, matches the budget which resets on month boundary).
    """
    now = now or datetime.now(timezone.utc)
    today = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    if period == "today":
        return today
    if period == "week":
        return today - timedelta(days=6)
    # month — calendar month, not "30 days ago"
    return datetime(now.year, now.month, 1, tzinfo=timezone.utc)


async def get_usage(
    *, tenant_id: str, period: Period, db: AsyncSession,
) -> dict[str, Any]:
    """
    Returns:
      {
        period,
        window_start:  ISO timestamp (UTC),
        totals: { total_tokens, total_cost_usd, call_count },
        by_provider: [{ provider_name, total_tokens, total_cost_usd, call_count }, ...],
        daily: [{ date: 'YYYY-MM-DD', total_tokens, total_cost_usd }, ...]
      }

    Every numeric field is a plain Python int/float (never Decimal) so the
    frontend JSON layer doesn't have to special-case it.
    """
    start = _period_start(period)

    where = [
        TokenUsageLog.tenant_id == tenant_id,
        TokenUsageLog.created_at >= start,
    ]

    # Totals
    total_row = (
        await db.execute(
            select(
                func.coalesce(func.sum(TokenUsageLog.total_tokens), 0),
                func.coalesce(func.sum(TokenUsageLog.estimated_cost_usd), 0),
                func.count(TokenUsageLog.id),
            ).where(*where)
        )
    ).one()

    # Per provider
    by_provider_rows = (
        await db.execute(
            select(
                TokenUsageLog.provider_name,
                func.coalesce(func.sum(TokenUsageLog.total_tokens), 0),
                func.coalesce(func.sum(TokenUsageLog.estimated_cost_usd), 0),
                func.count(TokenUsageLog.id),
            )
            .where(*where)
            .group_by(TokenUsageLog.provider_name)
            .order_by(TokenUsageLog.provider_name)
        )
    ).all()

    # Daily bucket — date_trunc for a clean per-day series the chart can render
    # without further client-side grouping. Cast to date to strip the timezone.
    daily_rows = (
        await db.execute(
            select(
                func.date_trunc("day", TokenUsageLog.created_at).label("day"),
                func.coalesce(func.sum(TokenUsageLog.total_tokens), 0),
                func.coalesce(func.sum(TokenUsageLog.estimated_cost_usd), 0),
            )
            .where(*where)
            .group_by("day")
            .order_by("day")
        )
    ).all()

    # Zero-fill the daily series so the bar chart has a bar for every day in
    # the window, even those with no calls — otherwise the axis skips days
    # and the visual comparison is broken.
    daily_index: dict[str, dict[str, float]] = {}
    for day, tokens, cost in daily_rows:
        key = day.date().isoformat() if hasattr(day, "date") else str(day)
        daily_index[key] = {"total_tokens": int(tokens or 0), "total_cost_usd": float(cost or 0)}

    filled: list[dict[str, Any]] = []
    cursor = start.date()
    today_date = datetime.now(timezone.utc).date()
    # Cap the loop at the current day — no point projecting into the future.
    while cursor <= today_date:
        key = cursor.isoformat()
        entry = daily_index.get(key, {"total_tokens": 0, "total_cost_usd": 0.0})
        filled.append({"date": key, **entry})
        cursor += timedelta(days=1)

    return {
        "period":       period,
        "window_start": start.isoformat(),
        "totals": {
            "total_tokens":   int(total_row[0] or 0),
            "total_cost_usd": float(total_row[1] or 0),
            "call_count":     int(total_row[2] or 0),
        },
        "by_provider": [
            {
                "provider_name":  provider,
                "total_tokens":   int(tokens or 0),
                "total_cost_usd": float(cost or 0),
                "call_count":     int(calls or 0),
            }
            for provider, tokens, cost, calls in by_provider_rows
        ],
        "daily": filled,
    }


async def compute_budget_status(
    *, tenant_id: str, db: AsyncSession,
) -> dict[str, Any]:
    """
    Returns the small struct the Settings modal reads to decide whether to
    render its budget banner.

    Uses the CALENDAR-MONTH boundary (same as `get_usage(period='month')`)
    so the banner disappears on the 1st of every month.
    """
    cfg = (
        await db.execute(
            select(TenantModelConfig.monthly_budget_usd).where(
                TenantModelConfig.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()

    budget = cfg  # may be None
    start = _period_start("month")
    spent = (
        await db.execute(
            select(func.coalesce(func.sum(TokenUsageLog.estimated_cost_usd), 0))
            .where(
                TokenUsageLog.tenant_id == tenant_id,
                TokenUsageLog.created_at >= start,
            )
        )
    ).scalar_one()

    spent_f = float(spent or 0)
    budget_f = float(budget) if budget is not None else None

    tier: BudgetStatusTier
    fraction: Optional[float]
    if budget_f is None or budget_f <= 0:
        tier = "disabled"
        fraction = None
    else:
        fraction = spent_f / budget_f
        if fraction >= 1.0:
            tier = "over"
        elif fraction >= 0.8:
            tier = "warn"
        else:
            tier = "ok"

    return {
        "monthly_budget_usd":       budget_f,
        "current_month_spend_usd":  spent_f,
        "fraction_used":            fraction,
        "tier":                     tier,
        "window_start":             start.isoformat(),
    }
