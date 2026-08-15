"""
tests/test_result_cache.py
───────────────────────────
Tests for C1 — the semantic result cache.

The implementation spec calls this "a correctness boundary, not just a latency
lever", and these tests are weighted accordingly: most of them assert that
something is NOT served from cache. In a financial reporting product a stale or
cross-scope hit is a wrong number delivered with full confidence — strictly
worse than a slow correct one.
"""
from __future__ import annotations

import time

import pytest

from app.modules.nl_query.result_cache import (
    DEFAULT_TTL_SECONDS, ResultCache, make_key, normalize_question, should_cache,
)


# ── Key construction: the security-relevant part ─────────────────────────────
def test_rbac_scope_is_part_of_the_key():
    """
    SECURITY. Two users with different table permissions asking the identical
    question must not share an entry — that would serve one user rows the other
    was scoped out of.
    """
    common = dict(question="how many accounts", datasource_id="ds1", schema_name="EKYC")
    a = make_key(**common, allowed_tables={"account"})
    b = make_key(**common, allowed_tables={"account", "applicant"})
    assert a != b


def test_unrestricted_is_distinct_from_no_access():
    """
    None means "admin, unrestricted"; the empty set means "may see nothing".
    Collapsing them would be exactly backwards.
    """
    common = dict(question="q", datasource_id="ds1", schema_name="EKYC")
    assert make_key(**common, allowed_tables=None) != make_key(**common, allowed_tables=set())


def test_datasource_and_schema_are_part_of_the_key():
    q = dict(question="how many accounts", allowed_tables=None)
    assert make_key(**q, datasource_id="ds1", schema_name="EKYC") != \
           make_key(**q, datasource_id="ds2", schema_name="EKYC")
    assert make_key(**q, datasource_id="ds1", schema_name="EKYC") != \
           make_key(**q, datasource_id="ds1", schema_name="HR")


def test_scope_key_is_order_independent():
    """The same permission set must key identically regardless of iteration order."""
    common = dict(question="q", datasource_id="ds1", schema_name="EKYC")
    assert make_key(**common, allowed_tables={"a", "b"}) == \
           make_key(**common, allowed_tables={"b", "a"})


# ── Normalisation: cosmetic only ─────────────────────────────────────────────
@pytest.mark.parametrize("a,b", [
    ("How many accounts?", "how many accounts"),
    ("  how   many accounts  ", "how many accounts"),
    ("How many accounts!", "How many accounts"),
])
def test_cosmetic_differences_collapse(a, b):
    assert normalize_question(a) == normalize_question(b)


def test_semantic_differences_never_collapse():
    """
    Only whitespace/case/trailing punctuation are normalised. Anything that can
    change the answer must produce a different key — no stemming, no synonyms.
    """
    pairs = [
        ("accounts last month", "accounts last quarter"),
        ("count of applicants", "count of accounts"),
        ("branches with pending applicants", "branches without pending applicants"),
        ("top 10 customers", "top 20 customers"),
    ]
    for a, b in pairs:
        assert normalize_question(a) != normalize_question(b), f"{a!r} collapsed into {b!r}"


# ── TTL / staleness ──────────────────────────────────────────────────────────
def test_expired_entry_is_not_served():
    c = ResultCache(ttl_seconds=0.05)
    c.put("k", {"rows": [[1]]})
    assert c.get("k") is not None
    time.sleep(0.08)
    assert c.get("k") is None, "an expired answer must never be served"


def test_expired_entry_is_evicted_on_read():
    c = ResultCache(ttl_seconds=0.05)
    c.put("k", {"rows": [[1]]})
    time.sleep(0.08)
    c.get("k")
    assert len(c._store) == 0


def test_default_ttl_is_short():
    """
    The TTL is the ONLY bound on staleness — no key can observe a row being
    inserted in the customer's database. Pinned so it cannot be quietly raised
    into "serves hour-old figures" territory.
    """
    assert 0 < DEFAULT_TTL_SECONDS <= 900


def test_entry_reports_its_age():
    c = ResultCache(ttl_seconds=60)
    c.put("k", {"rows": []})
    assert c.get("k").age_seconds() < 1.0


# ── Eligibility: what must never be cached ───────────────────────────────────
@pytest.mark.parametrize("q", [
    "how many accounts were opened today",
    "accounts created in the last 7 days",
    "what is the current total balance",
    "show me the latest applicants",
    "applications received this month",
    "how many accounts opened yesterday",
    "most recent transactions",
])
def test_time_relative_questions_are_never_cached(q):
    """
    The answer is a function of the clock. Serving the morning figure in the
    afternoon is the silent wrong number this product cannot afford — and the
    TTL alone does not protect against it.
    """
    assert should_cache(q, row_count=10, error="") is False


def test_errors_are_never_cached():
    """Pinning a transient failure would serve it to everyone for the whole TTL."""
    assert should_cache("how many accounts", 10, "ORA-00942") is False


def test_empty_results_are_never_cached():
    """Zero rows is often a transient or permission state, not a stable answer."""
    assert should_cache("how many accounts", 0, "") is False


def test_stable_question_with_rows_is_cacheable():
    assert should_cache("applicant count per district", 42, "") is True


@pytest.mark.parametrize("q", ["", "   ", None])
def test_blank_question_is_not_cacheable(q):
    assert should_cache(q, 5, "") is False


# ── Invalidation ─────────────────────────────────────────────────────────────
def test_invalidate_all_clears_every_entry():
    """
    Called when annotations/schema change: the DDL the model saw no longer
    matches the database, so every cached answer came from stale context.
    """
    c = ResultCache()
    for i in range(5):
        c.put(f"k{i}", {"rows": [[i]]})
    assert c.invalidate_all() == 5
    assert c.get("k0") is None


# ── Bounds and bookkeeping ───────────────────────────────────────────────────
def test_cache_is_bounded():
    c = ResultCache(max_entries=10)
    for i in range(25):
        c.put(f"k{i}", {"rows": [[i]]})
    assert len(c._store) <= 10


def test_stats_track_hits_and_misses():
    c = ResultCache(ttl_seconds=60)
    c.get("absent")
    c.put("k", {"rows": [[1]]})
    c.get("k")
    s = c.stats()
    assert s["hits"] == 1 and s["misses"] == 1 and s["hit_rate"] == 0.5


def test_cached_payload_round_trips_unchanged():
    """A cache hit must be byte-identical to what was stored — no transformation."""
    c = ResultCache(ttl_seconds=60)
    payload = {"columns": ["a", "b"], "rows": [[1, "x"], [2, "y"]], "row_count": 2}
    c.put("k", payload)
    assert c.get("k").payload == payload


# ── Invalidation wiring ──────────────────────────────────────────────────────
#
# The cache is only safe if it is cleared whenever the CONTEXT the model was
# shown changes. These assert the three hooks exist, because a missing one is
# silent: the cache keeps serving answers generated from a schema description
# that no longer matches the database.
from pathlib import Path  # noqa: E402

_API = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("path,why", [
    ("app/modules/annotations/router.py",
     "an annotation edit changes the DDL (descriptions, and via B3 types/keys)"),
    ("app/modules/nl_query/router.py",
     "a re-index rebuilds embeddings AND the AGE join graph"),
    ("app/modules/datasources/router.py",
     "a deleted datasource's cached answers reference unreachable data"),
])
def test_invalidation_hook_is_wired(path, why):
    src = (_API / path).read_text(encoding="utf8")
    assert "invalidate_datasource(" in src, f"missing cache invalidation: {why}"


def test_invalidation_clears_every_scope_within_the_datasource():
    """
    Within a datasource, ALL scopes must be dropped. Which TABLES a change
    affects is unknowable from the key (a cached answer may join several, and
    the key records only question + RBAC scope), so no selectivity is attempted
    below the datasource level.
    """
    c = ResultCache()
    for q, scope in (("q1", None), ("q2", {"t"})):
        c.put(make_key(question=q, datasource_id="d", schema_name="s", allowed_tables=scope),
              {"rows": [[1]]}, datasource_id="d", schema_name="s")
    assert c.invalidate_datasource("d") == 2
    assert c.stats()["entries"] == 0


def test_invalidation_does_not_touch_other_datasources():
    """
    THE point of targeted invalidation. Editing an HR annotation must not
    discard EKYC's cached answers — nothing about HR's schema changes what
    EKYC's DDL says.
    """
    c = ResultCache()
    c.put("hr",   {"rows": [[1]]}, datasource_id="hr-ds",   schema_name="HR")
    c.put("ekyc", {"rows": [[2]]}, datasource_id="ekyc-ds", schema_name="EKYC")
    assert c.invalidate_datasource("hr-ds") == 1
    assert c.get("ekyc") is not None, "an unrelated datasource was wrongly cleared"


def test_invalidation_can_narrow_to_one_schema():
    """A re-index targets one schema; other schemas on the same datasource stay."""
    c = ResultCache()
    c.put("a", {"rows": [[1]]}, datasource_id="d", schema_name="EKYC")
    c.put("b", {"rows": [[2]]}, datasource_id="d", schema_name="HR")
    assert c.invalidate_datasource("d", "EKYC") == 1
    assert c.get("b") is not None


def test_omitting_schema_clears_the_whole_datasource():
    """Datasource deletion has no schema to narrow to — everything must go."""
    c = ResultCache()
    c.put("a", {"rows": [[1]]}, datasource_id="d", schema_name="EKYC")
    c.put("b", {"rows": [[2]]}, datasource_id="d", schema_name="HR")
    assert c.invalidate_datasource("d") == 2


# ── Payload size cap ─────────────────────────────────────────────────────────
def test_oversized_payload_is_not_cached():
    """
    The cache holds whole result sets in process memory and nothing about a
    question bounds its row count. One unbounded export must not pin tens of MB
    for the TTL — skipping costs a slow repeat, caching risks the worker.
    """
    from app.modules.nl_query.result_cache import MAX_PAYLOAD_BYTES
    c = ResultCache()
    huge = {"rows": [["x" * 200] * 40 for _ in range(400)]}
    c.put("big", huge)
    assert c.get("big") is None
    small = {"rows": [[1, 2]]}
    c.put("small", small)
    assert c.get("small") is not None
    assert MAX_PAYLOAD_BYTES <= 2 * 1024 * 1024


def test_unmeasurable_payload_is_treated_as_too_big():
    """
    Failing toward NOT caching is the safe direction: a payload whose size
    cannot be determined might be enormous.

    Note `default=str` means most exotic values (Decimal, datetime, a bare
    object) ARE measurable and cache normally — only genuinely unserialisable
    structures like a circular reference reach the fallback.
    """
    c = ResultCache()
    circular: dict = {"rows": []}
    circular["self"] = circular          # json.dumps cannot represent this
    c.put("weird", circular)
    assert c.get("weird") is None


# ── Context version: the in-flight race and multi-worker invalidation ────────
def test_version_changes_the_key():
    from app.modules.nl_query.result_cache import make_key as mk
    base = dict(question="q", datasource_id="d", schema_name="s", allowed_tables=None)
    assert mk(**base, context_version=1) != mk(**base, context_version=2)


def test_inflight_write_after_a_bump_is_unreachable():
    """
    THE race: a query stamps v1, a re-index lands mid-flight and bumps to v2,
    then the query finally writes. That write must be unreachable, not served.

    Exercised at the KEY level (no DB needed) because the mechanism is the key
    composition — the database only supplies the counter.
    """
    from app.modules.nl_query.result_cache import make_key as mk
    c = ResultCache()
    q = dict(question="applicant count per district", datasource_id="ds-race",
             schema_name="EKYC", allowed_tables=None)

    key_inflight = mk(**q, context_version=1)      # stamped at t=0

    c.invalidate_datasource("ds-race", "EKYC")     # t=5: re-index clears + bumps
    c.put(key_inflight, {"rows": [["stale"]]},     # t=30: in-flight write lands
          datasource_id="ds-race", schema_name="EKYC")

    key_now = mk(**q, context_version=2)           # every later reader uses v2
    assert key_now != key_inflight
    assert c.get(key_now) is None, "stale in-flight result was served after invalidation"


def test_version_is_stored_in_the_database_not_memory():
    """
    The counter MUST be shared. Holding it in process memory would reproduce the
    exact multi-worker bug it exists to fix: a bump in worker 1 invisible to
    workers 2..N, which keep serving their own stale entries.
    """
    import inspect
    from app.modules.nl_query.result_cache import bump_context_version, get_context_version
    # Async signatures are the tell that these hit the DB rather than a dict.
    assert inspect.iscoroutinefunction(get_context_version)
    assert inspect.iscoroutinefunction(bump_context_version)

    src = (_API / "app" / "modules" / "nl_query" / "result_cache.py").read_text(encoding="utf8")
    assert "FROM datasources WHERE id" in src
    # The increment must be computed IN the database, or two concurrent saves
    # can lose a bump to a read-modify-write race and leave one un-invalidated.
    assert "context_version = context_version + 1" in src


def test_version_read_failure_degrades_to_zero_not_an_error():
    """The cache is an optimisation — a DB hiccup must never fail the query."""
    import asyncio
    from app.modules.nl_query.result_cache import get_context_version
    assert asyncio.run(get_context_version("any-ds", None)) == 0


@pytest.mark.parametrize("path", [
    "app/modules/annotations/router.py",
    "app/modules/nl_query/router.py",
])
def test_context_changing_hooks_also_bump_the_version(path):
    """
    Clearing the local store is not enough under `uvicorn --workers N`: only the
    worker that handled the request is cleared. The version bump is what makes
    the invalidation visible to the others.
    """
    src = (_API / path).read_text(encoding="utf8")
    assert "bump_context_version(" in src
