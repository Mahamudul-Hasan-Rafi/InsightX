"""
app/modules/nl_query/result_shape.py
─────────────────────────────────────
Deterministic post-execution sanity check on the SHAPE of a result set.

THE FAILURE THIS TARGETS (measured, from the 30-case baseline)
──────────────────────────────────────────────────────────────
Two of ten baseline failures collapse to exactly one row:

    P06  "List branches that have zero pending applicants."     39 rows -> 1
    P16  "Show me the number of nominees per applicant, only     23 rows -> 1
          for applicants with more than 2 nominees, ..."

In both the question asks for one row PER something and the model returned a
single global aggregate instead. The SQL is valid, executes cleanly, and returns
a confident number that answers a different question. Nothing in the pipeline
notices: safety/syntax check the statement in isolation, the database is happy,
and the semantic critic (an LLM re-reading the SQL) passed it.

WHY DETERMINISTIC RATHER THAN ANOTHER LLM CALL
──────────────────────────────────────────────
This is arithmetic, not judgement: "the question said 'for each branch' and one
row came back". Spending a model round-trip on that would add seconds to every
query to re-derive something a regex and a row count already know — the same
reasoning that keeps export-format detection and known-mistake matching
deterministic elsewhere in this module.

It also produces EXECUTION-GROUNDED feedback (a real row count from a real run),
which the literature consistently finds more effective than a model re-reading
its own SQL.

DESIGNED TO UNDER-FIRE
──────────────────────
A false positive costs a real regeneration of a query that was already correct,
so every condition below must hold before it fires. In particular a query that
DOES group and legitimately returns one row (a schema with a single product
type, say) must never be flagged — see `check_result_shape`.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# Phrases that mean "one row per X". Deliberately narrow: these are the
# constructions that unambiguously request a breakdown. Vaguer wording
# ("show me sales and regions") is excluded — ambiguity is not a defect.
_PER_GROUP_RE = re.compile(
    r"\b(for each|per each|for every|by each|grouped by|group by|breakdown by)\b"
    r"|\bper\s+\w+"          # "per applicant", "per branch"
    r"|\beach\s+\w+\s+(with|that|which|has|have)\b",  # "each branch that ..."
    re.IGNORECASE,
)

# A question asking for a single number should NOT be flagged even if it
# contains "per" (e.g. "what is the average number of nominees per applicant"
# is legitimately ONE row). These openers dominate the "per" signal.
_SINGLE_VALUE_RE = re.compile(
    r"^\s*(what is|what's|how many total|the total number|calculate the)\b"
    r"|\b(overall|in total|across all)\b",
    re.IGNORECASE,
)

_GROUP_BY_RE = re.compile(r"\bGROUP\s+BY\b", re.IGNORECASE)
_WINDOW_RE   = re.compile(r"\bOVER\s*\(", re.IGNORECASE)


def asks_for_per_group(question: str) -> bool:
    """Whether the question requests one row per something."""
    if not question:
        return False
    if _SINGLE_VALUE_RE.search(question):
        return False
    return bool(_PER_GROUP_RE.search(question))


def check_result_shape(question: str, sql: str, row_count: int) -> str:
    """
    Return a feedback string when the result shape contradicts the question,
    or "" when it looks fine.

    ALL of the following must hold before this fires — each one exists to
    prevent a specific false positive:

      1. The question asks for a per-group breakdown.
         (Otherwise one row is exactly right.)
      2. Exactly ONE row came back.
         (Zero rows is a legitimate empty answer — "branches with no pending
         applicants" may genuinely be none — and is never flagged.)
      3. The SQL has NO GROUP BY and NO window function.
         This is the decisive condition. A query that DOES group and returns one
         row is almost certainly correct: the data simply has one group. Only a
         globally-aggregated query can collapse a requested breakdown, and that
         is precisely the P06/P16 shape.

    Returning feedback rather than a bare bool because the string is injected
    into the regeneration prompt — a rejection the model cannot act on is worth
    little.
    """
    if row_count != 1:
        return ""
    if not asks_for_per_group(question):
        return ""
    if _GROUP_BY_RE.search(sql or "") or _WINDOW_RE.search(sql or ""):
        # It grouped and still got one row — trust the data, not the heuristic.
        return ""

    return (
        "The question asks for a separate row for each group, but the query "
        "returned a single row because it aggregates over the whole table with "
        "no GROUP BY. Add a GROUP BY on the column the question breaks the "
        "results down by, and select that column alongside the aggregate."
    )


# ─────────────────────────────────────────────────────────────────────────────
# V1 — pre-execution plan sanity (Cartesian / fan-out detection)
# ─────────────────────────────────────────────────────────────────────────────
#
# WHY STATIC, NOT `EXPLAIN`
# ------------------------
# The plan called for an EXPLAIN cost gate. Measured against this codebase, the
# accuracy-relevant part of that gate — "is this a Cartesian product?" — is
# visible in the SQL itself and needs no database round-trip:
#
#     CROSS JOIN               explicit, trivially detectable
#     JOIN ... (no ON clause)  implicit cross product
#     FROM a, b (no WHERE)     old-style implicit cross product
#
# Doing it statically buys three things over EXPLAIN: no extra round-trip on
# every query (EXPLAIN is not free on a loaded Oracle), no engine-specific plan
# parsing (Oracle needs EXPLAIN PLAN + DBMS_XPLAN.DISPLAY, Postgres wants
# EXPLAIN FORMAT JSON, MSSQL SHOWPLAN_XML), and no dependence on optimizer
# statistics being current.
#
# What is genuinely LOST by not calling EXPLAIN: row-estimate-based detection of
# a fan-out join through a bad cardinality (a join that is legal, has an ON
# clause, and still multiplies rows). That needs the optimizer's estimates and
# is deferred — it is a cost/safety property more than an accuracy one, and this
# pipeline's measured failures are not that shape.
#
# THE FAILURE THIS CATCHES: P10 historically emitted
#     SELECT d.divisionName, COUNT(DISTINCT p.code)
#     FROM division d CROSS JOIN profession p ...
# which executes cleanly, returns 8 plausible rows, and is entirely wrong —
# the two tables have no relationship at all. No existing gate saw it: it is
# valid SQL over columns that exist.

_CROSS_JOIN_RE = re.compile(r"\bCROSS\s+JOIN\b", re.IGNORECASE)


def check_cartesian_join(sql: str) -> str:
    """
    Return feedback if the SQL contains a Cartesian product, else "".

    Uses sqlglot when it can parse (authoritative — it sees a join with no ON
    regardless of formatting) and falls back to a regex for the explicit
    CROSS JOIN keyword when parsing fails. Parse failure must not suppress the
    check: syntax_validator runs before this and will have caught a genuinely
    unparseable statement, so a failure here means an exotic dialect construct,
    not garbage.
    """
    if not sql or not sql.strip():
        return ""

    found_cross = bool(_CROSS_JOIN_RE.search(sql))
    found_on_less = False

    try:
        import sqlglot
        from sqlglot import exp

        for stmt in sqlglot.parse(sql, error_level=None):
            if stmt is None:
                continue
            for join in stmt.find_all(exp.Join):
                kind = (join.args.get("kind") or "").upper()
                side = (join.args.get("side") or "").upper()
                if kind == "CROSS":
                    found_cross = True
                    continue
                # A join with neither ON nor USING is an implicit cross product.
                # NATURAL joins carry their own condition and are exempt.
                if not join.args.get("on") and not join.args.get("using"):
                    if "NATURAL" not in kind and "NATURAL" not in side:
                        found_on_less = True
    except Exception as exc:
        # Parsing is best-effort; the regex result above still stands. Worth
        # a debug line (not warning — syntax_validator already ran, so this
        # is "exotic dialect construct", not garbage, per the module's own
        # reasoning elsewhere) so a "why didn't the AST check fire" question
        # has a trail instead of silent, unexplained reliance on the regex.
        logger.debug("Cartesian-join AST check failed to parse, regex result stands: %s", exc)

    if not (found_cross or found_on_less):
        return ""

    what = "a CROSS JOIN" if found_cross else "a JOIN with no ON condition"
    return (
        f"The query contains {what}, which pairs every row of one table with "
        "every row of another. This produces a result that looks plausible but "
        "is not derived from any real relationship between the tables. Join the "
        "tables on the actual foreign-key columns shown in the schema above, or "
        "if no relationship exists, use only the table that holds the data the "
        "question asks about."
    )
