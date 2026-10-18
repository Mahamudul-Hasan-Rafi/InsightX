"""
knowledge_base/known_mistakes.py
──────────────────────────────────
Negative-example retrieval — the counterpart to few_shot.py.

Why this exists
────────────────
few_shot.py already captures "what worked" (nl_query_examples + queries the
user thumbs-up'd). Nothing captured "what didn't" — a query that failed
execution (e.g. a hallucinated column), or one that ran fine but got a
thumbs-down because the RESULT was wrong, taught the system nothing beyond
the single request it happened in. The exact same mistake could recur in a
completely different conversation days later, on the same table, for a
similarly-phrased question.

This closes that gap without any new infrastructure: nl_query_history
already records both cases —
  - execution failures (error_message IS NOT NULL), and
  - human-reviewed wrong RESULTS (is_correct = FALSE, from the feedback
    endpoint — the query ran without error, but the answer was wrong)
— this module retrieves the recent ones relevant to the CURRENT question's
tables and surfaces them to the model as "don't do this again," regardless
of which of the two ways the mistake was caught.

Scoping strategy
─────────────────
Matches against the actual SQL text of past failures (ILIKE on
executed_sql/generated_sql), not the tables_selected column — a table
referenced in a failing query isn't guaranteed to have been in that turn's
OWN semantic table-selection results (e.g. it can be pulled in from
conversation-history context on a follow-up question), so tables_selected
is the wrong join key. Matching the SQL text itself against the CURRENT
turn's selected tables is what actually answers "is this past mistake
relevant to what we're about to generate."

Since 2026-10-14 two refinements (see is_learnable_mistake/rank_known_mistakes):
  * only REAL logic mistakes qualify — rows whose error_kind says the failure
    was a timeout, a cancellation, a critic block, a provider failure or a
    grant problem are excluded (a human thumbs-down always qualifies);
  * relevance is ranked by HOW MANY of the current tables the failed SQL
    references (whole word), then recency, over a bounded candidate pool —
    so one shared hub table can no longer make every failure "relevant".

Confirmed reviewer findings (Phase B3)
──────────────────────────────────────
A third source: `m3_known_mistakes`. When the semantic critic flags a query,
the generator revises it, and the critic's re-verification pass confirms the
revision is clean, the ORIGINAL finding was demonstrably real — so it is
recorded here (`record_confirmed_mistakes`) and surfaced as a
"Recurring reviewer finding" for future questions touching the same tables.
This is what suppresses habits such as an unrequested `status = 'A'` filter
across conversations instead of re-catching them one turn at a time. Those
findings are appended to the same block; when none exist the block is exactly
what it was before.
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from typing import Any, Mapping

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.nl_query import CANCELLED_BY_USER_MESSAGE, KNOWN_MISTAKE_EXCLUDED_KINDS
from app.modules.nl_query.retrieval_errors import metadata_savepoint

logger = logging.getLogger(__name__)

_MAX_MISTAKES = 3   # keep the prompt addition small — this is a guard rail, not a report
# How many recent candidate failures are read before RELEVANCE ranking keeps
# the best _MAX_MISTAKES. Bounded so the query stays cheap; large enough that
# a failure sharing several of this turn's tables is not crowded out by newer
# failures that merely share one hub table (see rank_known_mistakes).
_CANDIDATE_POOL = 30
# Confirmed critic findings surfaced per prompt (Phase B3) — same restraint.
_MAX_CONFIRMED_FINDINGS = 3

# Critic issues are phrased "CATEGORY – detail" / "CATEGORY: detail". The part
# before the first separator is the category used for de-duplication.
_CATEGORY_SPLIT = re.compile(r"\s*[–—:]\s*|\s+-\s+")


def issue_category(issue: str) -> str:
    """'UNREQUESTED FILTER – WHERE status...' -> 'UNREQUESTED FILTER' (upper, ≤100 chars)."""
    head = _CATEGORY_SPLIT.split((issue or "").strip(), maxsplit=1)[0]
    return (head or "GENERAL").strip().upper()[:100]


def issue_hash(issue: str) -> str:
    """md5 of the whitespace-collapsed, lower-cased issue — the dedup key."""
    normalised = " ".join((issue or "").lower().split())
    return hashlib.md5(normalised.encode("utf-8")).hexdigest()


def is_learnable_mistake(row: Mapping[str, Any]) -> bool:
    """
    Whether a history row is real evidence of a LOGIC mistake worth showing the
    model as "do NOT repeat". The canonical rule; the SQL in
    fetch_known_mistakes() mirrors it only to keep the candidate pool small.

      * A human thumbs-down (is_correct = FALSE) is ALWAYS kept — whatever else
        the row says, a person looked at the result and said it was wrong.
      * Otherwise the row must have a real error_message, and its error_kind
        must not be one that says nothing about the SQL's logic
        (KNOWN_MISTAKE_EXCLUDED_KINDS: timeout, cancelled, critic_blocked,
        provider_error, permission). Measured on ORBHRM: timeouts and
        cancellations of CORRECT attendance queries were being injected into
        every later prompt as "Known Mistakes".
      * Rows written before migration 0023 have no error_kind; a legacy
        cancellation is recognised by its fixed error_message instead.
      * An empty-string error_message (one node writes "" rather than None) is
        not a failure, and used to render as a phantom "marked INCORRECT" row.
    """
    if row.get("is_correct") is False:
        return True
    message = str(row.get("error_message") or "").strip()
    if not message or message == CANCELLED_BY_USER_MESSAGE:
        return False
    return (row.get("error_kind") or None) not in KNOWN_MISTAKE_EXCLUDED_KINDS


def _table_pattern(table: str) -> re.Pattern[str]:
    """
    Whole-identifier, case-insensitive match for one table name in SQL text.

    Identifier characters (letters, digits, _, $, #) may not touch either end,
    so `PYLEVAPR` does not match `PYLEVAPR1` (a different, real table) while
    `"PYLEVAPR"`, `orbhrm.PYLEVAPR` and `pylevapr l` all match.
    """
    return re.compile(rf"(?<![A-Za-z0-9_$#]){re.escape(table)}(?![A-Za-z0-9_$#])", re.IGNORECASE)


def rank_known_mistakes(
    rows: list[Mapping[str, Any]],
    selected_tables: list[str],
    limit: int = _MAX_MISTAKES,
) -> list[Mapping[str, Any]]:
    """
    Keep the `limit` most RELEVANT learnable mistakes. Pure — unit-tested.

    `rows` must arrive newest-first (the SQL orders by created_at DESC).

    Relevance = how many of THIS turn's selected tables the failed SQL
    references (whole-word, case-insensitive), then recency. WHY: the old rule
    was "the 3 most recent failures whose SQL mentions ANY selected table". A
    hub table that appears in nearly every query — an employee or customer
    master — therefore made almost every failure "relevant", and the slots went
    to whatever failed last rather than to failures about the same tables as
    this question. Counting overlap lets a failure that shares the question's
    actual tables outrank a newer one that only shares the hub. A row sharing
    no selected table at all (it matched the cheap SQL prefilter only as a
    substring) is dropped.
    """
    patterns = [_table_pattern(t) for t in {t.upper(): t for t in selected_tables if t}.values()]
    scored: list[tuple[int, int, Mapping[str, Any]]] = []
    for position, row in enumerate(rows):          # position 0 = newest
        if not is_learnable_mistake(row):
            continue
        sql = str(row.get("executed_sql") or row.get("generated_sql") or "")
        if not sql.strip():
            continue
        overlap = sum(1 for p in patterns if p.search(sql))
        if overlap:
            scored.append((-overlap, position, row))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [row for _, _, row in scored[:limit]]


async def fetch_known_mistakes(
    datasource_id:   str,
    schema_name:     str,
    tenant_id:       str,
    selected_tables: list[str],
    db:              AsyncSession,
) -> str:
    """
    Returns a formatted block of recent, RELEVANT mistakes whose SQL referenced
    this turn's `selected_tables` — either a genuine execution failure or a
    human-marked-wrong result — empty string if none or if selected_tables is
    empty (nothing to match against).

    Two stages: the SQL reads a bounded pool of recent candidates (cheap ILIKE
    prefilter + the is_learnable_mistake() rule pushed down), then
    rank_known_mistakes() keeps the best _MAX_MISTAKES by table overlap.
    """
    if not selected_tables:
        return ""

    ds_uuid  = uuid.UUID(datasource_id)
    # Sorted so the bound parameters are deterministic (stable in tests).
    patterns = sorted({f"%{t}%" for t in selected_tables})

    # Fail-soft, like _fetch_confirmed_findings: this is advisory context. A
    # raise here would abort SQL generation (sql_generator does not guard the
    # call) and, worse, leave the request's transaction failed. The savepoint
    # confines any SQL error (e.g. error_kind not yet migrated) to this read.
    try:
        async with metadata_savepoint(db):
            result = await db.execute(
                text("""
                    SELECT question, executed_sql, generated_sql, error_message,
                           error_kind, is_correct
                    FROM nl_query_history
                    WHERE datasource_id = :ds_id
                      AND tenant_id     = :tid
                      AND schema_name   = :schema
                      -- Mirrors is_learnable_mistake(): a thumbs-down always
                      -- counts; otherwise a real error that is not a timeout,
                      -- cancellation, critic block, provider or grant problem.
                      AND (
                            is_correct = FALSE
                         OR (NULLIF(error_message, '') IS NOT NULL
                             AND (error_kind IS NULL OR error_kind <> ALL(:excluded_kinds))
                             AND error_message <> :cancelled_message)
                      )
                      AND (
                            executed_sql  ILIKE ANY(:patterns)
                         OR generated_sql ILIKE ANY(:patterns)
                      )
                    ORDER BY created_at DESC
                    LIMIT :limit
                """),
                {
                    "ds_id":             str(ds_uuid),
                    "tid":               tenant_id,
                    "schema":            schema_name,
                    "patterns":          patterns,
                    "excluded_kinds":    sorted(KNOWN_MISTAKE_EXCLUDED_KINDS),
                    "cancelled_message": CANCELLED_BY_USER_MESSAGE,
                    "limit":             _CANDIDATE_POOL,
                },
            )
            candidates = [dict(r) for r in result.mappings().all()]
    except Exception as exc:  # noqa: BLE001 — never fail generation over advisory context
        logger.warning("Known-mistake lookup failed (%s) — continuing without it.", type(exc).__name__)
        candidates = []

    rows = rank_known_mistakes(candidates, selected_tables, limit=_MAX_MISTAKES)
    confirmed = await _fetch_confirmed_findings(ds_uuid, schema_name, tenant_id, selected_tables, db)
    if not rows and not confirmed:
        return ""

    lines = ["### Known Mistakes — do NOT repeat these on a similar question"]
    for r in rows:
        sql = (r["executed_sql"] or r["generated_sql"] or "").strip()
        if not sql:
            continue
        lines.append(f"-- Question: {r['question']}")
        if r["error_message"]:
            lines.append(f"-- This failed: {sql}")
            lines.append(f"-- Error: {r['error_message'].strip()[:200]}")
        else:
            # Ran without error, but a human reviewer thumbs-downed the
            # RESULT — no error text to show, so say so explicitly rather
            # than silently dropping a mistake that has no exception behind it.
            lines.append(f"-- This ran without error but the RESULT was marked INCORRECT by the user: {sql}")
        lines.append("")

    # Phase B3 — confirmed reviewer findings. The finding itself is the useful
    # signal (it names the habit); the flagged SQL is omitted to keep this
    # block small.
    for c in confirmed:
        lines.append(f"-- Recurring reviewer finding (confirmed {c['occurrences']}x): {c['issue'][:300]}")
    if confirmed:
        lines.append("")

    if len(lines) == 1:
        return ""   # every row was missing usable SQL text

    logger.info(
        "Surfaced %d known mistake(s) and %d confirmed finding(s) for tables %s.",
        len(rows), len(confirmed), selected_tables,
    )
    return "\n".join(lines)


async def _fetch_confirmed_findings(
    ds_uuid: uuid.UUID,
    schema_name: str,
    tenant_id: str,
    selected_tables: list[str],
    db: AsyncSession,
) -> list[dict]:
    """
    Confirmed critic findings whose tables overlap the current selection,
    most-recurring first. Table overlap is case-insensitive (the same casing
    caveat as join paths). Returns [] on any error: this is advisory context.
    """
    try:
        result = await db.execute(
            text("""
                SELECT issue, occurrences
                FROM m3_known_mistakes
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND schema_name   = :schema
                  AND EXISTS (
                        SELECT 1 FROM unnest(tables) AS t(name)
                        WHERE UPPER(t.name) = ANY(:tables_upper)
                  )
                ORDER BY occurrences DESC, last_seen DESC
                LIMIT :limit
            """),
            {
                "ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name,
                "tables_upper": [t.upper() for t in selected_tables],
                "limit": _MAX_CONFIRMED_FINDINGS,
            },
        )
        return [dict(r) for r in result.mappings().all()]
    except Exception as exc:  # noqa: BLE001 — never fail generation over advisory context
        logger.warning("Confirmed-finding lookup failed (%s) — continuing without it.", exc)
        return []


async def record_confirmed_mistakes(
    *,
    datasource_id: str,
    tenant_id: str,
    schema_name: str,
    question: str,
    bad_sql: str,
    issues: list[str],
    tables: list[str],
    db: AsyncSession,
) -> int:
    """
    Upsert confirmed critic findings (Phase B3). A repeat of the same finding
    (same category + normalised text) increments `occurrences` and refreshes
    `last_seen`, the table list and the example, rather than adding a row.
    Flushes only; the caller owns the (isolated) session and commits.
    """
    written = 0
    for issue in issues:
        issue = (issue or "").strip()
        if not issue:
            continue
        await db.execute(
            text("""
                INSERT INTO m3_known_mistakes (
                    datasource_id, tenant_id, schema_name, question, bad_sql,
                    issue, issue_category, issue_hash, tables
                ) VALUES (
                    :ds_id, :tid, :schema, :question, :bad_sql,
                    :issue, :category, :hash, :tables
                )
                ON CONFLICT (datasource_id, tenant_id, schema_name, issue_category, issue_hash)
                DO UPDATE SET
                    occurrences = m3_known_mistakes.occurrences + 1,
                    last_seen   = NOW(),
                    question    = EXCLUDED.question,
                    bad_sql     = EXCLUDED.bad_sql,
                    tables      = EXCLUDED.tables
            """),
            {
                "ds_id": str(uuid.UUID(str(datasource_id))), "tid": tenant_id, "schema": schema_name,
                "question": question[:4000], "bad_sql": (bad_sql or "")[:8000],
                "issue": issue[:2000], "category": issue_category(issue), "hash": issue_hash(issue),
                "tables": list(tables or []),
            },
        )
        written += 1
    await db.flush()
    if written:
        logger.info("Recorded %d confirmed critic finding(s) for %s/%s.", written, datasource_id, schema_name)
    return written
