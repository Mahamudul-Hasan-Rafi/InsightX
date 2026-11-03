"""
knowledge_base/known_mistakes.py
──────────────────────────────────
Negative-example retrieval — the counterpart to few_shot.py.

Why this exists
────────────────
few_shot.py already captures "what worked" (nl_query_examples + queries the
user thumbs-up'd). Nothing captured "what didn't" — a query that failed
execution (e.g. a hallucinated column) taught the system nothing beyond the
single request it happened in. The exact same mistake could recur in a
completely different conversation days later, on the same table, for a
similarly-phrased question.

This closes that gap without any new infrastructure: nl_query_history
already records failures (error_message) and human feedback (is_correct) —
this module retrieves the relevant ones and surfaces them to the model as
historical failures to learn from.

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

What reaches the prompt — every filter below was added after a captured
production trace showed this block working AGAINST the rest of the prompt:
  * only REAL logic mistakes — rows whose error_kind says the failure was a
    timeout, a cancellation, a critic block, a provider failure or a grant
    problem are excluded (is_learnable_mistake);
  * only rows with an actual DIAGNOSTIC (_has_diagnostic). A bare thumbs-down
    says the result was wrong but not which clause, so showing it made the
    model distrust SQL that may have been correct; it stays in history for
    review. The pipeline's own user-facing apologies ("I wasn't able to build
    a valid query… Try rephrasing") are not diagnostics either;
  * only failures about the same TOPIC as this question (_topic_terms): three
    mistakes about employee names and statuses used to be shown, under a
    header promising "a similar question", for a question about HOLIDAYS;
  * only failures whose SQL stays inside this prompt's table manifest, so the
    block never names a table the same prompt forbids;
  * de-duplicated, then ranked by question relevance, then by how many of
    this turn's tables the failure references, then recency, over a bounded
    candidate pool — so one shared hub table cannot make every failure
    "relevant".

Confirmed reviewer findings (Phase B3)
──────────────────────────────────────
A second source: `m3_known_mistakes`. When the semantic critic flags a query,
the generator revises it, and the critic's re-verification pass confirms the
revision, the ORIGINAL finding is recorded here (`record_confirmed_mistakes`)
and surfaced as a "Recurring reviewer finding" for future questions touching
the same tables. Writing is off by default (critic_persist_mistakes_enabled):
a confirmation proves the generator complied, not that the finding was right.
Existing findings are still read. When none exist the block is unchanged.
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from typing import Any, Mapping

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.nl_query import (
    CANCELLED_BY_USER_MESSAGE,
    KNOWN_MISTAKE_EXCLUDED_KINDS,
    REVIEWED_FEEDBACK_CATEGORY,
)
from app.modules.nl_query.retrieval_errors import metadata_savepoint
from app.modules.nl_query.knowledge_base.reviewed_feedback import known_mistake_exclusion

logger = logging.getLogger(__name__)

_MAX_MISTAKES = 3   # keep the prompt addition small — this is a guard rail, not a report
# How many recent candidate failures are read before the filters and the
# relevance ranking keep the best _MAX_MISTAKES. Bounded so the query stays
# cheap; large enough that the topic and manifest filters below (which drop
# most rows on a busy datasource) still leave relevant candidates to rank.
_CANDIDATE_POOL = 60
# Confirmed critic findings surfaced per prompt (Phase B3) — same restraint.
_MAX_CONFIRMED_FINDINGS = 3

# The pipeline's own user-facing failure sentences. Stored as error_message on
# a failed turn, they describe that the turn failed, not WHY — a "known
# mistake" whose diagnosis is "Try rephrasing" teaches the model nothing.
_NON_DIAGNOSTIC = re.compile(
    r"wasn'?t able to|unable to|try rephrasing|could not (?:build|generate)|"
    r"please rephrase|no sql was generated|i'?m sorry|apolog", re.IGNORECASE,
)

# Words that appear in almost every question and therefore cannot establish
# that two questions are about the same thing.
_STOP = {
    "the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "by", "with",
    "how", "many", "much", "what", "which", "who", "whom", "whose", "show",
    "list", "give", "me", "all", "is", "are", "was", "were", "do", "does", "did",
    "there", "their", "has", "have", "had", "from", "per", "each", "total",
    "number", "count", "get", "find", "between", "during", "most", "across",
    "employee", "employees", "staff", "person", "people", "record", "records",
    "day", "days", "year", "years", "month", "months", "currently", "recorded",
    # Status/action words occur across distinct business events. In particular,
    # approved leave applications are not evidence for approved absence counts.
    "approved", "approval", "approvals", "application", "applications",
    # Conversational and qualifier words that name no subject (2026-10-30).
    # "Tell me about X's educational status?" shared only "status" with "List
    # bonus payments ... with posting status", which made a bonus example
    # eligible for an education question.
    "status", "about", "tell", "details", "detail", "information", "info",
    "current", "please", "know",
}
# Only normalize common inflections, preserving domain terms such as status.
_FORMS = {"holidays": "holiday", "arrivals": "arrival", "applications": "application",
          "names": "name", "divisions": "division", "departments": "department",
          "balances": "balance", "errors": "error", "leaves": "leave"}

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


def _topic_terms(value: str) -> set[str]:
    """Content words of a question. An employee ID or a shared year cannot
    establish business relevance, so digits and scaffolding words are dropped."""
    return {_FORMS.get(w, w) for w in re.findall(r"[a-z]+", (value or "").lower())
            if len(w) > 2 and w not in _STOP}


def _normalised_question(value: str) -> str:
    return " ".join((value or "").lower().split())


def is_learnable_mistake(row: Mapping[str, Any]) -> bool:
    """
    Whether a history row is evidence of a LOGIC mistake at all (as opposed to
    an infrastructure event). The canonical rule; the SQL in
    fetch_known_mistakes() mirrors it only to keep the candidate pool small.

      * A human thumbs-down (is_correct = FALSE) always counts — whatever else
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
        not a failure.

    Counting as a mistake is necessary, not sufficient, for the PROMPT: a row
    must also carry a diagnostic (_has_diagnostic) to be shown.
    """
    if row.get("is_correct") is False:
        return True
    message = str(row.get("error_message") or "").strip()
    if not message or message == CANCELLED_BY_USER_MESSAGE:
        return False
    return (row.get("error_kind") or None) not in KNOWN_MISTAKE_EXCLUDED_KINDS


def _has_diagnostic(row: Mapping[str, Any]) -> bool:
    """
    Whether the row says WHAT went wrong, which is what the prompt needs.

    A bare thumbs-down does not identify a reusable failure pattern: feedback
    alone does not say which clause was wrong, and presenting the SQL as a
    mistake labels possibly-correct SQL as invalid. Such rows stay in history
    for review and are omitted from prompts until an actual diagnostic or
    correction is recorded. The pipeline's own apologies are not diagnostics.
    """
    message = str(row.get("error_message") or "").strip()
    return bool(message) and not _NON_DIAGNOSTIC.search(message)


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
    Keep the `limit` learnable mistakes that share the most of this turn's
    tables. Pure — unit-tested. `rows` must arrive newest-first.

    Relevance = how many of THIS turn's selected tables the failed SQL
    references (whole-word, case-insensitive), then recency. WHY: the old rule
    was "the 3 most recent failures whose SQL mentions ANY selected table". A
    hub table that appears in nearly every query — an employee or customer
    master — therefore made almost every failure "relevant", and the slots went
    to whatever failed last rather than to failures about the same tables as
    this question. A row sharing no selected table at all (it matched the cheap
    SQL prefilter only as a substring) is dropped.

    fetch_known_mistakes() applies the prompt-only filters (diagnostic, topic,
    manifest) and question relevance BEFORE this table-overlap order.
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


def _select_for_prompt(
    candidates: list[Mapping[str, Any]],
    selected_tables: list[str],
    question: str,
    engine: str,
) -> list[Mapping[str, Any]]:
    """
    The rows to show, best first. Pure (no I/O) — the prompt-only filters on
    top of rank_known_mistakes():

      1. learnable (is_learnable_mistake) and carrying a diagnostic;
      2. about the same TOPIC — an identical question, or at least one shared
         content word (_topic_terms);
      3. every table the failed SQL reads is inside this turn's manifest
         (unparseable SQL is dropped: it cannot be checked);
      4. de-duplicated on (question, SQL, diagnostic);
      5. ordered by question relevance (identical question first, then the
         Jaccard overlap of content words, which favours focused precedents
         over long generic questions), then by rank_known_mistakes' table
         overlap and recency.
    """
    from .few_shot import _tables_in   # lazy, like the rest of this package

    question_key = _normalised_question(question)
    terms = _topic_terms(question)
    allowed = {t.upper() for t in selected_tables}

    # Table overlap + recency order, and the learnable/no-overlap filtering.
    # Ask for every row: the filters below decide how many survive.
    ordered = rank_known_mistakes(candidates, selected_tables, limit=len(candidates))

    eligible: list[tuple[float, int, Mapping[str, Any]]] = []
    seen: set[tuple[str, str, str]] = set()
    for position, row in enumerate(ordered):
        if not _has_diagnostic(row):
            continue
        sql = str(row.get("executed_sql") or row.get("generated_sql") or "").strip()
        old_terms = _topic_terms(row.get("question") or "")
        overlap = terms & old_terms
        exact = bool(question_key) and question_key == _normalised_question(row.get("question") or "")
        if not (exact or overlap):
            continue
        try:
            tables = _tables_in(sql, engine)
        except ValueError:
            continue
        if not tables or not tables <= allowed:
            continue
        err = str(row.get("error_message") or "").strip()
        key = (_normalised_question(row.get("question") or ""), sql, err)
        if key in seen:
            continue
        seen.add(key)
        relevance = 2.0 if exact else len(overlap) / len(terms | old_terms)
        eligible.append((relevance, position, row))
    # Highest relevance first; equal relevance keeps rank_known_mistakes' order.
    eligible.sort(key=lambda item: (-item[0], item[1]))
    return [row for _, _, row in eligible[:_MAX_MISTAKES]]


async def fetch_known_mistakes(
    datasource_id:   str,
    schema_name:     str,
    tenant_id:       str,
    selected_tables: list[str],
    db:              AsyncSession,
    question:        str = "",
    engine:          str = "oracle",
) -> str:
    """
    Returns a formatted block of relevant historical failures for this turn's
    `selected_tables` and `question`, plus any confirmed reviewer findings for
    those tables — empty string if there are none.

    Two stages for history: the SQL reads a bounded pool of recent candidates
    (cheap ILIKE prefilter + the is_learnable_mistake() rule pushed down), then
    _select_for_prompt() applies the diagnostic / topic / manifest filters and
    keeps the best _MAX_MISTAKES. History needs a question — without one there
    is no way to establish that a past failure is about the same thing — but
    confirmed findings are table-scoped and are read either way.
    """
    if not selected_tables:
        return ""

    ds_uuid  = uuid.UUID(datasource_id)
    # Sorted so the bound parameters are deterministic (stable in tests).
    patterns = sorted({f"%{t}%" for t in selected_tables})

    candidates: list[dict] = []
    if _normalised_question(question):
        # Fail-soft, like _fetch_confirmed_findings: this is advisory context.
        # A raise here would abort SQL generation (sql_generator does not guard
        # the call) and, worse, leave the request's transaction failed. The
        # savepoint confines any SQL error (e.g. error_kind not yet migrated)
        # to this read.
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
                          -- Only rows that say WHAT went wrong can be shown
                          -- (_has_diagnostic). Then mirrors is_learnable_mistake():
                          -- a thumbs-down always counts; otherwise a real error
                          -- that is not a timeout, cancellation, critic block,
                          -- provider or grant problem.
                          AND NULLIF(TRIM(error_message), '') IS NOT NULL
                          AND (
                                is_correct = FALSE
                             OR ((error_kind IS NULL OR error_kind <> ALL(:excluded_kinds))
                                 AND error_message <> :cancelled_message)
                          )
                          AND (
                                executed_sql  ILIKE ANY(:patterns)
                             OR generated_sql ILIKE ANY(:patterns)
                          )
                        ORDER BY created_at DESC, id DESC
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

    rows = _select_for_prompt(candidates, selected_tables, question, engine)
    confirmed = await _fetch_confirmed_findings(ds_uuid, schema_name, tenant_id, selected_tables, db,
                                               question=question, engine=engine)
    logger.info("Known mistakes: fetched %d, surfaced %d, confirmed findings %d.",
                len(candidates), len(rows), len(confirmed))
    if not rows and not confirmed:
        return ""

    lines = ["### Known Mistakes — relevant historical failures, not authoritative corrections",
             "Apply current datasource rules. A wrong result alone does not explain which SQL clause was wrong."]
    for r in rows:
        sql = (r["executed_sql"] or r["generated_sql"] or "").strip()
        lines.append(f"-- Question: {r['question']}")
        lines.append(f"-- This failed: {sql}")
        lines.append(f"-- Recorded diagnostic: {str(r['error_message']).strip()[:400]}")
        lines.append("")

    for c in confirmed:
        lines.append(f"-- Question: {c['question']}")
        lines.append("-- Rejected SQL (historical negative example; do not copy):")
        lines.append(c["bad_sql"].strip())
        if c.get("issue_category") == REVIEWED_FEEDBACK_CATEGORY:
            # Written by a curator from a user's thumbs-down (feedback_review),
            # not an unconfirmed critic finding — say which, so the model can
            # weigh it. Critic findings keep their wording byte-for-byte.
            lines.append(f"-- Reviewed diagnosis (a user rejected this answer and a curator recorded why): {c['issue']}")
        else:
            lines.append(f"-- Recorded finding ({c['occurrences']} occurrence(s); not an approved correction): {c['issue']}")
        lines.append("")
    if confirmed:
        lines.append("")

    return "\n".join(lines)


async def _fetch_confirmed_findings(
    ds_uuid: uuid.UUID,
    schema_name: str,
    tenant_id: str,
    selected_tables: list[str],
    db: AsyncSession,
    *, question: str = "", engine: str = "oracle",
) -> list[dict]:
    """
    Retrieve a recurrence-ordered pool, then require relevant question terms,
    a usable diagnostic and parsed SQL entirely within the current selection.
    Original question and rejected SQL remain attached to every finding.
    Returns [] on an isolated read error: this is advisory context.
    """
    try:
        if not _normalised_question(question):
            return []
        # While reviewed feedback is switched off, curator diagnoses from
        # thumbs-downs are skipped (see reviewed_feedback.py).
        excluded, excluded_params = known_mistake_exclusion()
        async with metadata_savepoint(db):
            result = await db.execute(
              text(f"""
                SELECT question, bad_sql, issue, issue_category, occurrences, tables
                FROM m3_known_mistakes
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND schema_name   = :schema
                  {excluded}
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
                "limit": _CANDIDATE_POOL,
                **excluded_params,
              },
            )
            candidates = [dict(r) for r in result.mappings().all()]
        # Apply the SAME diagnostic/topic/complete-SQL-scope policy to both
        # sources. Stored `tables` can be stale; parsed bad_sql is authoritative.
        projected = [{**r, "executed_sql": r.get("bad_sql"), "generated_sql": None,
                      "error_message": r.get("issue"), "error_kind": None, "is_correct": False}
                     for r in candidates if r.get("question") and r.get("bad_sql") and r.get("issue")]
        return [dict(r) for r in _select_for_prompt(projected, selected_tables, question, engine)[:_MAX_CONFIRMED_FINDINGS]]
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
