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
from typing import Any, Literal, NamedTuple, Optional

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

class ModelPricing(NamedTuple):
    """
    Per-token USD prices for one catalog model.

    A NamedTuple rather than the bare 2-tuple this used to be, because
    `cache_read` was the third rate that needed adding and positional
    unpacking of a growing tuple is exactly how a prompt price ends up being
    multiplied by a completion count.
    """
    prompt:     Optional[float]
    completion: Optional[float]
    cache_read: Optional[float]


_CATALOG_TTL_SECONDS = 300  # 5 minutes — pricing rarely changes intra-day
_catalog_cache: dict[str, tuple[float, dict[str, ModelPricing]]] = {}


async def _get_pricing_map(
    *, tenant_id: str, db: AsyncSession
) -> dict[str, ModelPricing]:
    """
    Returns {model_id: ModelPricing} for the current tenant, cached for
    _CATALOG_TTL_SECONDS.

    Merges TWO OpenRouter catalogs into one map: the chat catalog
    (`list_catalog`, `GET /models`) and the embedding catalog
    (`list_embed_catalog`, `GET /embeddings/models` — a genuinely separate
    endpoint; the chat catalog doesn't list embedding models at all, so
    without this an OpenRouter embed call would always price at $0). Model
    ids are unique across OpenRouter's whole catalog, so merging into one
    dict is safe — a chat id like `openai/gpt-4o` cannot collide with an
    embed id like `baai/bge-m3`. Embedding entries carry `completion=None`
    and `cache_read=None` because embeddings have no output-token side and
    no prompt cache; `_estimate_cost_usd` already skips both terms when they
    are None, so it needed no change.

    Each fetch is guarded independently so a temporary failure in one
    doesn't blank out pricing for the other. Only if BOTH produce nothing
    does this fall back to the stale cached map — stale-but-real pricing
    beats silently costing every call at $0.

    Returns an empty dict when there is no key to fetch with — the caller
    treats "no known price" as $0.00, which is honest for an unknown model
    rather than blocking the log write.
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
    except Exception:  # pragma: no cover — belt-and-braces
        logger.exception(
            "Failed to resolve OpenRouter credentials for the pricing cache for %s",
            tenant_id,
        )
        if hit is not None:
            return hit[1]
        return {}

    pricing: dict[str, ModelPricing] = {}

    # ── Chat catalog ────────────────────────────────────────────────────
    try:
        raw_chat = await openrouter_client.list_catalog(api_key, cfg.openrouter_endpoint)
        for entry in (raw_chat or []):
            model_id = entry.get("id")
            if not model_id:
                continue
            p = entry.get("pricing") or {}
            pricing[model_id] = ModelPricing(
                prompt     = _safe_float(p.get("prompt")),
                completion = _safe_float(p.get("completion")),
                # Cache reads are billed at a steep discount (often ~10% of the
                # prompt rate, sometimes free). Ignoring this field meant every
                # cached input token was charged at full price — a systematic
                # OVER-estimate, and the account this was measured against runs
                # a cache hit rate in the tens of percent.
                cache_read = _safe_float(p.get("input_cache_read")),
            )
    except Exception:  # pragma: no cover — belt-and-braces
        logger.warning(
            "Failed to refresh OpenRouter CHAT catalog pricing for %s", tenant_id,
            exc_info=True,
        )

    # ── Embedding catalog ───────────────────────────────────────────────
    # Separate endpoint, merged into the SAME map (see the docstring for why
    # that's safe). completion/cache_read stay None: an embedding call has no
    # output tokens and no prompt cache, and _estimate_cost_usd drops both
    # terms when they're None.
    try:
        raw_embed = await openrouter_client.list_embed_catalog(api_key, cfg.openrouter_endpoint)
        for entry in (raw_embed or []):
            model_id = entry.get("id")
            if not model_id:
                continue
            p = entry.get("pricing") or {}
            pricing[model_id] = ModelPricing(
                prompt     = _safe_float(p.get("prompt")),
                completion = None,
                cache_read = None,
            )
    except Exception:  # pragma: no cover — belt-and-braces
        logger.warning(
            "Failed to refresh OpenRouter EMBED catalog pricing for %s", tenant_id,
            exc_info=True,
        )

    if not pricing and hit is not None:
        # Both fetches came back empty or failed — prefer stale-but-real
        # pricing over blanking every cost estimate to zero. Deliberately does
        # NOT overwrite the cache, so the next call retries rather than
        # locking the empty result in for a full TTL window.
        return hit[1]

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
    cached_tokens: Optional[int],
    pricing_map: dict[str, ModelPricing],
) -> Decimal:
    """
    Cost = (uncached prompt × prompt_price)
         + (cached prompt   × cache_read_price)
         + (completion      × completion_price)

    Local Ollama calls short-circuit to 0.00. Unknown OpenRouter models also
    yield 0.00 (honest: we can't estimate what we don't know), and are
    still logged so the token counts stay accurate.

    Only ever used when the provider did NOT report its own cost — see
    record_usage_safe, which prefers the reported figure.
    """
    if provider_name != "openrouter":
        return Decimal("0")
    if prompt_tokens is None and completion_tokens is None:
        return Decimal("0")

    prices = pricing_map.get(model_name)
    if prices is None:
        # Previously a silent $0 — the single most confusing failure mode
        # here, because usage looked free rather than untracked. A model id
        # that isn't a literal key in the catalog (a typo, a slug that has
        # been retired, or a :variant suffix) would zero out every call.
        logger.warning(
            "No catalog pricing for OpenRouter model %r — recording this call at "
            "$0. The cost total will under-report until the model id is "
            "corrected in Settings.",
            model_name,
        )
        return Decimal("0")

    total = 0.0

    # Cached input tokens are a SUBSET of prompt_tokens, not an addition —
    # billing them on top would double-count the input.
    cached = min(cached_tokens or 0, prompt_tokens or 0)
    uncached = (prompt_tokens or 0) - cached

    if uncached and prices.prompt is not None:
        total += uncached * prices.prompt
    if cached:
        # Fall back to the full prompt rate when the catalog doesn't publish
        # a cache rate — over-estimating is safer than under-estimating for
        # something that drives a budget alert.
        rate = prices.cache_read if prices.cache_read is not None else prices.prompt
        if rate is not None:
            total += cached * rate
    if completion_tokens and prices.completion is not None:
        total += completion_tokens * prices.completion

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
    cached_tokens: Optional[int] = None,
    reported_cost_usd: Optional[float] = None,
    is_estimated: Optional[bool] = None,
) -> None:
    """
    Fire-and-forget insertion of one usage row.

    Runs in its OWN AsyncSessionLocal so it doesn't share (or block) the
    caller's request session — the LLM call may have been triggered from a
    request whose transaction is already committed by the time the streamed
    response finishes. Swallows every exception (logged as a warning): a
    failed log write must never surface as a user-visible chat error.

    COST PRECEDENCE: a provider-reported cost always wins over our own
    estimate. OpenRouter returns `usage.cost` for the exact call it just
    billed — that figure accounts for per-request fees, which upstream
    provider actually served the request, and any cache discount, none of
    which a per-token estimate from the catalog can see. `is_estimated`
    records which of the two produced the stored number, so the two can be
    compared later instead of being silently conflated.
    """
    # Local import to sidestep a circular dep — this module is imported by
    # llm_factory, which is imported by app.main via router registration.
    from app.db.session import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            if reported_cost_usd is not None:
                cost = Decimal(f"{reported_cost_usd:.6f}")
                estimated = False
            else:
                pricing = await _get_pricing_map(tenant_id=tenant_id, db=db)
                cost = _estimate_cost_usd(
                    provider_name=provider_name,
                    model_name=model_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached_tokens=cached_tokens,
                    pricing_map=pricing,
                )
                estimated = True

            # An explicit is_estimated from the caller (the embedding tap,
            # whose TOKEN COUNT is approximated) takes precedence.
            if is_estimated is not None:
                estimated = is_estimated

            db.add(TokenUsageLog(
                tenant_id=tenant_id,
                provider_name=provider_name,
                use_case=use_case,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                cached_tokens=cached_tokens,
                estimated_cost_usd=cost,
                is_estimated=estimated,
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


# ─────────────────────────────────────────────────────────────────────────
# GET /model-config/usage/activity — the OpenRouter-style activity view
# ─────────────────────────────────────────────────────────────────────────
#
# WHY A SECOND READER (2026-11-01)
# ────────────────────────────────
# The panel above counted from the 1st of the CALENDAR month, so on the 1st
# it showed one day ($1.92) while OpenRouter's dashboard showed $50.08 for the
# past month — the tracking was right (the log measured $50.32 over the same
# 30 days), the window was misleading. It also mixed providers: cost was
# cloud-only while tokens and calls counted local Ollama too.
#
# This reader answers the way OpenRouter's Activity page does, from the app's
# own log and for the app's OWN key only: every row with
# provider_name = 'openrouter' is a call made with the tenant's saved key
# (llm_factory writes it at the single seam every call passes through). Rolling
# windows (1 / 7 / 30 days), days bucketed in the VIEWER's time zone,
# spend / requests / tokens / cache-hit rate / blended $ per 1M with change
# against the previous window of the same length, and spend per day stacked by
# model. No OpenRouter call is made: account-wide activity needs a management
# key, and the user chose the app's own log instead.
#
# The budget banner keeps the calendar month (budgets reset on the 1st).

ACTIVITY_PROVIDER = "openrouter"
# Models drawn as their own series; the rest are summed into "Other" so the
# legend and the palette (7 chart colours) stay readable.
ACTIVITY_CHART_MODELS = 6
ACTIVITY_MAX_DAYS = 90


def _activity_window(days: int, tz_name: str, now: Optional[datetime] = None):
    """(start, previous_start, local dates of the window) for a rolling window
    of `days` whole local days ending today in `tz_name`."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(tz_name)
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    today = now.date()
    first = today - timedelta(days=days - 1)
    start = datetime(first.year, first.month, first.day, tzinfo=tz)
    previous_start = start - timedelta(days=days)
    dates = [first + timedelta(days=i) for i in range(days)]
    return start, previous_start, dates


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    spend = sum(r["spend"] for r in rows)
    prompt = sum(r["prompt"] for r in rows)
    tokens = sum(r["tokens"] for r in rows)
    cached = sum(r["cached"] for r in rows)
    return {
        "spend_usd": round(spend, 6),
        "requests": sum(r["requests"] for r in rows),
        "tokens": tokens,
        "prompt_tokens": prompt,
        "completion_tokens": sum(r["completion"] for r in rows),
        "cached_tokens": cached,
        # Cached prompt tokens are a SUBSET of prompt tokens (see the cost
        # notes above), so this is the share of prompt tokens served from
        # the provider's cache — what OpenRouter calls the cache hit rate.
        "cache_hit_rate": (cached / prompt) if prompt else None,
        "usd_per_million_tokens": (spend / tokens * 1_000_000) if tokens else None,
        # Share of spend that is our own estimate rather than OpenRouter's
        # billed `usage.cost` (token_usage_log.is_estimated).
        "estimated_spend_share": (sum(r["estimated_spend"] for r in rows) / spend) if spend else 0.0,
    }


async def get_activity(
    *, tenant_id: str, days: int, tz_name: str, db: AsyncSession,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """
    Activity of the tenant's OpenRouter key over the last `days` local days.

    Raises ValueError for an unknown time zone or an out-of-range window.
    """
    from zoneinfo import ZoneInfoNotFoundError
    from sqlalchemy import text

    if not 1 <= days <= ACTIVITY_MAX_DAYS:
        raise ValueError(f"days must be between 1 and {ACTIVITY_MAX_DAYS}.")
    try:
        start, previous_start, dates = _activity_window(days, tz_name, now)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ValueError(f"Unknown time zone {tz_name!r}.") from None

    # One grouped read covers both windows: per local day x model, plus the
    # local-provider totals as one line. Postgres resolves the same IANA zone
    # names as zoneinfo, so the day boundaries agree with `dates`.
    result = await db.execute(text("""
        SELECT (created_at AT TIME ZONE :tz)::date            AS day,
               provider_name = :provider                      AS cloud,
               model_name,
               count(*)                                       AS requests,
               coalesce(sum(prompt_tokens), 0)                AS prompt,
               coalesce(sum(completion_tokens), 0)            AS completion,
               coalesce(sum(total_tokens), 0)                 AS tokens,
               coalesce(sum(cached_tokens), 0)                AS cached,
               coalesce(sum(estimated_cost_usd), 0)           AS spend,
               coalesce(sum(estimated_cost_usd) FILTER (WHERE is_estimated), 0) AS estimated_spend
        FROM token_usage_log
        WHERE tenant_id = :tid AND created_at >= :since
        GROUP BY 1, 2, 3
    """), {"tz": tz_name, "provider": ACTIVITY_PROVIDER, "tid": tenant_id, "since": previous_start})

    first_day = dates[0]
    current: list[dict[str, Any]] = []
    previous: list[dict[str, Any]] = []
    local_requests = local_tokens = 0
    for row in result.mappings().all():
        rec = {
            "day": row["day"], "model": row["model_name"],
            "requests": int(row["requests"]), "prompt": int(row["prompt"]),
            "completion": int(row["completion"]), "tokens": int(row["tokens"]),
            "cached": int(row["cached"]), "spend": float(row["spend"]),
            "estimated_spend": float(row["estimated_spend"]),
        }
        in_window = rec["day"] >= first_day
        if not row["cloud"]:
            # Local Ollama calls are free and not on the key; reported apart.
            if in_window:
                local_requests += rec["requests"]
                local_tokens += rec["tokens"]
            continue
        (current if in_window else previous).append(rec)

    # Per model, current window, most spend first.
    by_model: dict[str, list[dict[str, Any]]] = {}
    for rec in current:
        by_model.setdefault(rec["model"], []).append(rec)
    models = sorted(
        ({"model": m, **{k: v for k, v in _summary(rs).items()
                         if k in ("spend_usd", "requests", "tokens")}}
         for m, rs in by_model.items()),
        key=lambda m: (-m["spend_usd"], -m["tokens"], m["model"]),
    )
    chart_models = [m["model"] for m in models[:ACTIVITY_CHART_MODELS]]
    has_other = len(models) > ACTIVITY_CHART_MODELS

    daily = []
    for d in dates:
        day_rows = [r for r in current if r["day"] == d]
        spend_by_model = [round(sum(r["spend"] for r in day_rows if r["model"] == m), 6) for m in chart_models]
        if has_other:
            spend_by_model.append(round(sum(r["spend"] for r in day_rows if r["model"] not in chart_models), 6))
        daily.append({
            "date": d.isoformat(),
            "spend_usd": round(sum(r["spend"] for r in day_rows), 6),
            "requests": sum(r["requests"] for r in day_rows),
            "tokens": sum(r["tokens"] for r in day_rows),
            "spend_by_model": spend_by_model,
        })

    return {
        "days": days,
        "time_zone": tz_name,
        "window_start": start.isoformat(),
        "previous_window_start": previous_start.isoformat(),
        "provider": ACTIVITY_PROVIDER,
        "totals": _summary(current),
        "previous_totals": _summary(previous),
        "chart_models": chart_models + (["Other"] if has_other else []),
        "daily": daily,
        "models": models,
        "local": {"requests": local_requests, "tokens": local_tokens},
    }
