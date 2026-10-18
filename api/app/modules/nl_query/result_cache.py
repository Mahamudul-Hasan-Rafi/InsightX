"""
app/modules/nl_query/result_cache.py
─────────────────────────────────────
C1 — semantic result cache for repeated questions.

WHY A RESULT CACHE AND NOT THE OBVIOUS ONES
───────────────────────────────────────────
Measured on this deployment, per query:

    question embedding        ~375 ms   (the 4.9 s first call is Ollama cold-load)
    build_schema_context      ~150 ms
    LLM SQL generation      20-40 s     <- everything else is rounding error

Caching the embedding and the schema context together saves ~0.6 s of a 26-47 s
query — about 1.5%, not worth the invalidation surface. The only cache that
changes the experience is one that skips the pipeline outright: a repeat
question answers in milliseconds instead of half a minute.

CORRECTNESS FIRST — THIS IS NOT AN ORDINARY CACHE
─────────────────────────────────────────────────
This is a financial reporting product. A stale answer here is not a slow page,
it is a wrong number presented with the same confidence as a right one — the
exact failure class this whole project has been fighting. Four properties
follow from that, and none of them is optional:

1. **Time-bounded, conservatively.** Entries expire after DEFAULT_TTL_SECONDS.
   The underlying tables change; no key can encode that. A short TTL is the only
   honest bound on staleness.

2. **The key includes everything that can change the answer.** Question text,
   datasource, schema, AND the caller's allowed-table set. Two users with
   different RBAC scopes asking the identical question must NEVER share an
   entry — that would leak rows across a permission boundary, which is a
   security bug, not a caching bug.

3. **Only successful, non-empty results are stored.** Caching an error or a
   zero-row result would pin a transient failure in front of every later user.

4. **Always visible, never silent.** A cache hit is returned with `cached=True`
   and its age, so the UI can say "answered from a cached result, 3 minutes
   old" and offer a refresh. A user who cannot tell a cached number from a live
   one cannot audit it.

SCOPE: in-process, per-worker
─────────────────────────────
A dict with TTL, not Redis. This is deliberate for a first cut: it adds no
infrastructure, cannot fail independently of the app, and on a single-worker
deployment captures nearly all of the benefit. The cost is that N uvicorn
workers keep N caches and a restart clears them — acceptable for a latency
optimisation, and the interface here is small enough that swapping in a shared
store later touches only this file.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time

from dataclasses import dataclass, field
from typing import Any, Optional

from app.core.clearance import Clearance

logger = logging.getLogger(__name__)

# How long a cached answer may be served. Deliberately short: this is the ONLY
# bound on staleness, since no cache key can observe a row being inserted in the
# customer's database. Five minutes keeps a dashboard-style burst of repeated
# questions fast while ensuring nobody reads a number that is meaningfully old.
# Raising this is a PRODUCT decision about acceptable staleness, not a tuning
# knob — a reporting tool that quietly serves hour-old figures is misleading.
DEFAULT_TTL_SECONDS = 300

# Bound on entries, so a long-running worker cannot grow without limit.
MAX_ENTRIES = 500

# Largest single result (approximate serialized bytes) that may be cached.
# The cache holds WHOLE result sets in process memory, and nothing about a
# question bounds how many rows it returns. Without this, one analyst running an
# unbounded export pins tens of MB per entry for the whole TTL, and 500 such
# entries is an OOM. Skipping the cache for a huge result costs one slow repeat;
# caching it risks the worker.
#
# 512 KB comfortably holds the tabular answers this product is actually asked
# for (the largest golden-set result is 266 rows), while excluding the
# pathological exports.
MAX_PAYLOAD_BYTES = 512 * 1024


def normalize_question(question: str) -> str:
    """
    Canonical form of a question for cache lookup.

    Only whitespace, case and trailing punctuation are normalised — differences
    that cannot change the answer. Nothing semantic is touched: "accounts last
    month" and "accounts last quarter" must never collapse to the same key, so
    no stemming, no stopword removal, no synonym folding.
    """
    if not question:
        return ""
    q = " ".join(question.split()).strip().lower()
    return q.rstrip(" .?!")


def make_key(
    *,
    question: str,
    datasource_id: str,
    schema_name: str,
    allowed_tables: Optional[set[str]],
    context_version: int = 0,
    clearance: Optional[Clearance] = None,
    retrieval_fingerprint: Optional[str] = None,
) -> str:
    """
    Build the cache key.

    `allowed_tables` is part of the key and that is a SECURITY property, not an
    optimisation: the same question asked by two users with different table
    permissions produces different correct answers, and sharing an entry between
    them would serve one user rows the other was scoped out of.

    None (the admin "unrestricted" sentinel) is encoded distinctly from an empty
    set ("no access to anything") — collapsing those two would be exactly
    backwards.

    `clearance` is in the key for the SAME reason, and omitting it would defeat
    column governance outright rather than merely degrade it: a cleared
    colleague asks a question and their UNMASKED rows are cached; an uncleared
    user asks the same question and is served that entry, values and all. No
    amount of masking at the executor helps, because the second request never
    reaches an executor. Defaults to no-clearance, so a call site that forgets
    computes the strictest caller's key — a cache miss for everyone else rather
    than a leak.
    """
    if allowed_tables is None:
        scope = "*unrestricted*"
    else:
        scope = ",".join(sorted(allowed_tables))
    # `context_version` defeats a race that invalidation ALONE cannot:
    #
    #   t=0   query starts, builds its DDL from schema v1
    #   t=5   someone re-indexes -> cache invalidated, version -> v2
    #   t=30  the query finishes and stores its result
    #
    # Without a version in the key that write lands AFTER the invalidation and
    # resurrects an answer generated from v1 context — a stale entry that
    # survived the very clear meant to remove it. With the version baked in, the
    # in-flight query writes under the v1 key, which nothing looks up again:
    # every reader after the bump computes a v2 key and misses.
    #
    # It also carries invalidation ACROSS WORKERS. invalidate_datasource()
    # clears one process; under `uvicorn --workers N` the others keep serving
    # their own stale entries. A version bump changes the key everywhere at
    # once, so those entries simply stop being reachable.
    cl = clearance or Clearance.none()
    if retrieval_fingerprint is None:
        from app.modules.nl_query.hierarchical_retrieval import configuration_fingerprint
        retrieval_fingerprint = configuration_fingerprint()
    raw = "\x1f".join([
        normalize_question(question),
        str(datasource_id),
        str(schema_name),
        scope,
        f"v{context_version}",
        f"c{int(cl.confidential)}r{int(cl.restricted)}",
        retrieval_fingerprint,
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _approx_size(payload: dict[str, Any]) -> int:
    """
    Approximate serialized size of a result payload.

    Uses the JSON length rather than sys.getsizeof: what matters is the volume
    of row data being retained, and getsizeof on a nested list reports only the
    outer container. Falls back to a large sentinel on anything unserialisable,
    so a payload we cannot measure is treated as too big to cache — failing
    toward not caching is the safe direction.
    """
    try:
        import json
        return len(json.dumps(payload, default=str))
    except Exception:
        return MAX_PAYLOAD_BYTES + 1


@dataclass
class CacheEntry:
    payload:   dict[str, Any]
    stored_at: float
    key:       str
    # Stored alongside the (hashed) key so invalidation can target the
    # datasource/schema that actually changed. Without these the only option is
    # clearing everything, which makes an annotation edit on one datasource
    # discard every other datasource's cached answers for no reason.
    datasource_id: str = ""
    schema_name:   str = ""

    def age_seconds(self) -> float:
        return time.time() - self.stored_at

    def is_fresh(self, ttl: float) -> bool:
        return self.age_seconds() < ttl


@dataclass
class ResultCache:
    """In-process TTL cache. Thread-safe; the app serves concurrent requests."""

    ttl_seconds: float = DEFAULT_TTL_SECONDS
    max_entries: int = MAX_ENTRIES
    _store: dict[str, CacheEntry] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    hits: int = 0
    misses: int = 0

    def get(self, key: str) -> Optional[CacheEntry]:
        """Return a FRESH entry, or None. Expired entries are evicted on read."""
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            if not entry.is_fresh(self.ttl_seconds):
                # Drop rather than serve — an expired answer is exactly the
                # stale number this cache must never produce.
                del self._store[key]
                self.misses += 1
                return None
            self.hits += 1
            return entry

    def put(
        self,
        key: str,
        payload: dict[str, Any],
        *,
        datasource_id: str = "",
        schema_name: str = "",
    ) -> None:
        """
        Store a result. Callers must only pass SUCCESSFUL, non-empty results —
        see should_cache().

        Silently skips oversized payloads (see MAX_PAYLOAD_BYTES): a result too
        large to hold is simply not cached, which costs a slow repeat rather
        than the worker's memory.
        """
        size = _approx_size(payload)
        if size > MAX_PAYLOAD_BYTES:
            logger.info(
                "Result too large to cache (%d KB > %d KB limit) — skipping.",
                size // 1024, MAX_PAYLOAD_BYTES // 1024,
            )
            return
        with self._lock:
            if len(self._store) >= self.max_entries:
                # Evict the oldest. LRU would be marginally better, but entries
                # expire on a timer anyway so recency of USE matters less than
                # bounding memory.
                oldest = min(self._store.values(), key=lambda e: e.stored_at)
                self._store.pop(oldest.key, None)
            self._store[key] = CacheEntry(
                payload=payload, stored_at=time.time(), key=key,
                datasource_id=str(datasource_id), schema_name=str(schema_name),
            )

    def invalidate_datasource(self, datasource_id: str, schema_name: str | None = None) -> int:
        """
        Drop entries for ONE datasource (optionally one schema within it).

        This is the correct granularity for an annotation edit or a re-index.
        Two questions are worth separating:

          * Which TABLES within a datasource does this change affect? Unknowable
            from the key — a cached answer may join several tables and the key
            records only the question and the caller's scope. So we do not try.
          * Which DATASOURCE does it affect? Precisely known, and it is in the
            key. Editing an HR annotation must not discard EKYC's cached
            answers; nothing about HR's schema changes what EKYC's DDL says.

        So invalidation is scoped as narrowly as the available information
        soundly allows, and no narrower.
        """
        ds = str(datasource_id)
        with self._lock:
            victims = [
                k for k, e in self._store.items()
                if e.datasource_id == ds
                and (schema_name is None or e.schema_name == str(schema_name))
            ]
            for k in victims:
                del self._store[k]
        if victims:
            logger.info(
                "Result cache invalidated for datasource=%s schema=%s (%d entr%s dropped).",
                ds, schema_name or "*", len(victims), "y" if len(victims) == 1 else "ies",
            )
        return len(victims)

    def invalidate_all(self) -> int:
        """
        Drop everything. Called when the schema or annotations change: the DDL
        the model saw is no longer what the database looks like, so every cached
        answer was produced from stale context.
        """
        with self._lock:
            n = len(self._store)
            self._store.clear()
        if n:
            logger.info("Result cache invalidated (%d entr%s dropped).", n, "y" if n == 1 else "ies")
        return n

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self.hits + self.misses
            return {
                "entries": len(self._store),
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate": round(self.hits / total, 3) if total else 0.0,
                "ttl_seconds": self.ttl_seconds,
            }


# Module-level instance — one cache per worker process.
_CACHE = ResultCache()


def get_cache() -> ResultCache:
    return _CACHE


# ── What is eligible for caching ─────────────────────────────────────────────
#
# A question whose answer depends on WHEN it is asked must never be cached, even
# within the TTL: "accounts opened today" is a different answer at 09:00 and
# 17:00, and serving the morning figure in the afternoon is precisely the silent
# wrong number this product cannot afford. Relative time expressions are the
# clearest signal of that dependency and are cheap to detect.
_TIME_RELATIVE_RE = re.compile(
    r"\b(today|yesterday|tonight|now|current|currently|so far|"
    r"this (week|month|quarter|year|morning)|"
    r"last (\d+ )?(hour|hours|day|days|week|month|quarter|year)|"
    r"past (\d+ )?(hour|hours|day|days|week|month)|"
    r"latest|most recent|recently|up to date|real[- ]time)\b",
    re.IGNORECASE,
)


def should_cache(question: str, row_count: int, error: str) -> bool:
    """
    Whether this turn's result may be stored.

    Conservative on purpose — a wrongly-cached answer is served to everyone who
    asks that question for the whole TTL, so the cost of a false positive is far
    higher than the cost of a missed cache.
    """
    if error:
        return False           # never pin a transient failure
    if row_count <= 0:
        return False           # an empty result is often a transient/permission state
    if not question or not question.strip():
        return False
    if _TIME_RELATIVE_RE.search(question):
        # Time-relative question — the answer is a function of the clock.
        return False
    return True


# ─────────────────────────────────────────────────────────────────────────────
# Context version — stored on the datasource row, NOT in process memory
# ─────────────────────────────────────────────────────────────────────────────
#
# WHY THE DATABASE
# ----------------
# invalidate_datasource() clears the cache of ONE process. Under
# `uvicorn --workers N` the annotation edit is handled by whichever worker got
# the request; the other N-1 keep serving entries built from the old DDL until
# their TTL expires, with nothing warning anyone.
#
# The cache key includes this counter, so bumping it makes every previously
# cached key unreachable in EVERY worker at once — without the workers having to
# share the cache itself. Keeping the counter in memory would have reproduced
# exactly the problem it exists to solve.
#
# It also closes an in-flight race: a query that stamps v1, then has a re-index
# land mid-flight, writes its result under the v1 key. Nothing computes that key
# afterwards, so the stale write is unreachable rather than served.
#
# COST: one indexed primary-key SELECT per query (~1 ms) against a pipeline that
# takes 26-47 s. Not worth caching; freshness here matters far more than the
# microseconds, and a cached version defeats the purpose.
#
# GRANULARITY: per datasource, not per schema — see migration 020's comment.
# Over-invalidation costs a few slow queries; under-invalidation serves wrong
# numbers.


async def get_context_version(datasource_id: str, db) -> int:
    """
    Read the current context version for a datasource.

    Returns 0 if the datasource is missing or the read fails: 0 is the same
    value a never-bumped datasource has, so a transient DB hiccup degrades to
    "use the base key" rather than breaking the query. The cache is an
    optimisation and must never be able to fail a request.
    """
    from sqlalchemy import text as _text
    try:
        row = await db.execute(
            _text("SELECT context_version FROM datasources WHERE id = :id"),
            {"id": str(datasource_id)},
        )
        return int(row.scalar() or 0)
    except Exception as exc:
        logger.warning("Context version read failed (%s) — treating as 0.", exc)
        return 0


async def bump_context_version(datasource_id: str, db) -> int:
    """
    Increment the version, making every cached key for this datasource
    unreachable across all workers.

    The UPDATE is atomic (`context_version + 1` computed in the database), so
    two concurrent annotation saves cannot lose a bump to a read-modify-write
    race — which would leave one of them silently un-invalidated.
    """
    from sqlalchemy import text as _text
    try:
        row = await db.execute(
            _text("""
                UPDATE datasources
                   SET context_version = context_version + 1
                 WHERE id = :id
             RETURNING context_version
            """),
            {"id": str(datasource_id)},
        )
        v = int(row.scalar() or 0)
        await db.commit()
        logger.info("Context version bumped: datasource=%s -> v%d", datasource_id, v)
        return v
    except Exception as exc:
        # Non-fatal: the local store was already cleared by the caller, so this
        # worker is correct. Other workers fall back to the TTL bound.
        logger.warning("Context version bump failed (%s) — relying on TTL.", exc)
        return 0
