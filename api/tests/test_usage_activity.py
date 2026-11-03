"""GET /model-config/usage/activity — OpenRouter-style activity from the app's log.

The SQL is grouped by local day x provider x model; these tests feed that
grouped shape through a fake session and pin what the panel shows.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from app.modules.model_config import token_usage_service as svc
from app.modules.model_config.schemas import UsageActivityResponse

# 2026-11-01 05:00 UTC = 11:00 in Dhaka (UTC+6).
NOW = datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc)


def row(day, model, *, cloud=True, requests=1, prompt=100, completion=50, cached=0, spend=0.01, estimated=0.0):
    return {"day": day, "cloud": cloud, "model_name": model, "requests": requests, "prompt": prompt,
            "completion": completion, "tokens": prompt + completion, "cached": cached,
            "spend": spend, "estimated_spend": estimated}


class FakeDB:
    def __init__(self, rows):
        self.rows, self.params = rows, None

    async def execute(self, stmt, params=None):
        self.params = params
        rows = self.rows

        class R:
            def mappings(self):
                return self

            def all(self):
                return rows
        return R()


async def activity(rows, days=7, tz="Asia/Dhaka"):
    db = FakeDB(rows)
    out = await svc.get_activity(tenant_id="t1", days=days, tz_name=tz, db=db, now=NOW)
    return UsageActivityResponse(**out), db.params


@pytest.mark.asyncio
async def test_window_is_whole_local_days_and_the_query_covers_the_previous_window():
    a, params = await activity([], days=7)
    assert [d.date for d in a.daily][0] == "2026-10-26" and a.daily[-1].date == "2026-11-01"
    assert len(a.daily) == 7                                   # zero-filled
    assert a.window_start.startswith("2026-10-26T00:00:00+06:00")
    assert a.previous_window_start.startswith("2026-10-19T00:00:00+06:00")
    assert params["since"].isoformat().startswith("2026-10-19T00:00:00+06:00")
    assert params["tz"] == "Asia/Dhaka" and params["provider"] == "openrouter"


@pytest.mark.asyncio
async def test_totals_previous_window_and_local_calls_are_kept_apart():
    a, _ = await activity([
        row(date(2026, 11, 1), "openai/gpt-oss-120b", requests=10, prompt=1000, completion=500, cached=250, spend=2.0),
        row(date(2026, 10, 27), "z-ai/glm-5.3-flash", requests=5, prompt=400, completion=100, spend=1.0, estimated=1.0),
        row(date(2026, 10, 20), "openai/gpt-oss-120b", requests=4, spend=1.5),      # previous window
        row(date(2026, 11, 1), "llama3.1:8b", cloud=False, requests=7, prompt=70, completion=30, spend=0),
    ])
    t = a.totals
    assert (t.spend_usd, t.requests, t.tokens) == (3.0, 15, 2000)
    assert t.cache_hit_rate == pytest.approx(250 / 1400)
    assert t.usd_per_million_tokens == pytest.approx(3.0 / 2000 * 1_000_000)
    assert t.estimated_spend_share == pytest.approx(1 / 3)
    assert (a.previous_totals.spend_usd, a.previous_totals.requests) == (1.5, 4)
    assert (a.local.requests, a.local.tokens) == (7, 100)        # never in the key's figures


@pytest.mark.asyncio
async def test_daily_spend_is_stacked_by_model_with_the_tail_as_other():
    models = [f"m/{i}" for i in range(8)]
    rows = [row(date(2026, 11, 1), m, spend=8 - i) for i, m in enumerate(models)]
    a, _ = await activity(rows, days=1)
    assert a.chart_models == models[:6] + ["Other"]
    [today] = a.daily
    assert today.spend_by_model == [8, 7, 6, 5, 4, 3, 2 + 1]
    assert today.spend_usd == sum(range(1, 9))
    assert [m.model for m in a.models] == models               # most spend first


@pytest.mark.asyncio
async def test_no_other_series_when_six_models_or_fewer():
    a, _ = await activity([row(date(2026, 11, 1), "a/x"), row(date(2026, 11, 1), "b/y")], days=1)
    assert a.chart_models == ["a/x", "b/y"]


@pytest.mark.asyncio
async def test_empty_window_has_no_rates():
    a, _ = await activity([], days=30)
    assert a.totals.spend_usd == 0 and a.totals.cache_hit_rate is None
    assert a.totals.usd_per_million_tokens is None and len(a.daily) == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("days,tz", [(0, "UTC"), (91, "UTC"), (7, "Mars/Olympus")])
async def test_bad_window_or_zone_is_refused(days, tz):
    with pytest.raises(ValueError):
        await svc.get_activity(tenant_id="t1", days=days, tz_name=tz, db=FakeDB([]), now=NOW)


def test_the_route_maps_a_bad_request_to_400():
    import inspect
    from app.modules.model_config import router
    src = inspect.getsource(router.get_usage_activity)
    assert "HTTP_400_BAD_REQUEST" in src and "le=token_usage_service.ACTIVITY_MAX_DAYS" in src
