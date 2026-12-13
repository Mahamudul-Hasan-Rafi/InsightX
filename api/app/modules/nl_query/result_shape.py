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


# ── Provable single-row sides (helpers for check_cartesian_join) ─────────────

def _and_conjuncts(node):
    """The predicates reachable from `node` through AND only (none under OR/NOT)."""
    from sqlglot import exp
    if node is None:
        return []
    if isinstance(node, exp.Paren):
        return _and_conjuncts(node.this)
    if isinstance(node, exp.And):
        return _and_conjuncts(node.left) + _and_conjuncts(node.right)
    return [node]


def _aggregate_single_row(select) -> bool:
    """A SELECT that aggregates with no GROUP BY / window / set operation."""
    from sqlglot import exp
    if not isinstance(select, exp.Select):
        return False                       # a UNION etc. — not provable
    if select.args.get("group") or select.args.get("connect"):
        return False
    exprs = select.expressions
    if not exprs or any(e.find(exp.Window) for e in exprs):
        return False                       # COUNT(*) OVER () keeps every row
    return any(e.find(exp.AggFunc) for e in exprs)


def _pk_fixed(table, select, join, primary_keys: dict[str, set[str]]) -> bool:
    """Every PK column of `table` is `= literal` in the join's ON or the WHERE."""
    from sqlglot import exp
    pks = primary_keys.get((table.name or "").casefold())
    if not pks:
        return False                       # no PK metadata -> never provable
    names = {(table.alias or table.name or "").casefold(), (table.name or "").casefold()}
    fixed: set[str] = set()
    predicates = _and_conjuncts(join.args.get("on")) + _and_conjuncts(
        (select.args.get("where") or exp.Where()).this)
    for pred in predicates:
        if not isinstance(pred, exp.EQ):
            continue
        for col, other in ((pred.left, pred.right), (pred.right, pred.left)):
            if (isinstance(col, exp.Column) and isinstance(other, exp.Literal)
                    and (col.table or "").casefold() in names):
                fixed.add(col.name.casefold())
    return pks <= fixed


def _single_row_source(source, select, join, ctes: dict, primary_keys: dict[str, set[str]]) -> bool:
    """Whether one FROM/JOIN source is provably at most one row."""
    from sqlglot import exp
    if isinstance(source, exp.Subquery):
        return _aggregate_single_row(source.this)
    if not isinstance(source, exp.Table) or not source.name:
        return False
    name = source.name.casefold()
    if not source.db and name in ctes:
        return _aggregate_single_row(ctes[name])
    if name == "dual" and not source.db:
        # Bare DUAL is one row — unless its SELECT is a CONNECT BY generator.
        return not select.args.get("connect")
    return _pk_fixed(source, select, join, primary_keys)


def _join_has_single_row_side(join, ctes: dict, primary_keys: dict[str, set[str]]) -> bool:
    from sqlglot import exp
    select = join.parent if isinstance(join.parent, exp.Select) else None
    if select is None:
        return False
    if _single_row_source(join.this, select, join, ctes, primary_keys):
        return True
    joins = select.args.get("joins") or []
    if joins and joins[0] is join:
        # A cross join is symmetric: for the FIRST join, a single-row FROM
        # source (employee fixed by key, CROSS JOIN the calendar) is the same.
        from_ = select.args.get("from") or select.args.get("from_")
        source = getattr(from_, "this", None)
        if source is not None and _single_row_source(source, select, join, ctes, primary_keys):
            return True
    return False


_SQLGLOT_DIALECTS = {"postgresql": "postgres", "oracle": "oracle", "mssql": "tsql", "mysql": "mysql", "delta_lakehouse": "spark"}


def check_cartesian_join(
    sql: str,
    primary_keys: dict[str, set[str]] | None = None,
    engine: str | None = None,
) -> str:
    """
    Return feedback if the SQL contains a Cartesian product, else "".

    Uses sqlglot when it can parse (authoritative — it sees a join with no ON
    regardless of formatting) and falls back to a regex for the explicit
    CROSS JOIN keyword ONLY when parsing fails. Parse failure must not suppress
    the check: syntax_validator runs before this and will have caught a
    genuinely unparseable statement, so a failure here means an exotic dialect
    construct, not garbage.

    PROVABLY SINGLE-ROW SIDES ARE NOT CARTESIAN (2026-10-18). A cross join
    against a side that returns at most one row multiplies nothing — "every day
    of 2023 × employee 000241" is a calendar, not a fan-out. Measured: the
    critic's deterministic check flagged exactly that shape and forced a
    rewrite. A join with no ON/USING (or a CROSS JOIN) is now exempt only when
    the joined side — or, for the first join of a SELECT, its FROM source — is
    PROVABLY at most one row:
      * a base table whose own predicates fix EVERY primary-key column by
        equality to a literal, in that join's ON or the statement's WHERE,
        reachable through ANDs only (an OR above them proves nothing);
      * a derived table / CTE whose top-level SELECT computes aggregates with
        no GROUP BY, no window function and no set operation;
      * bare DUAL whose SELECT has no CONNECT BY (a row generator).
    `primary_keys` ({table casefold: {pk column casefold}}) comes from the
    column metadata the schema context renders. Without it a base table can
    never be proven single-row, so the join stays flagged — fail safe.
    """
    if not sql or not sql.strip():
        return ""

    found_cross = False
    found_on_less = False
    parsed_any = False

    try:
        import sqlglot
        from sqlglot import exp

        dialect = _SQLGLOT_DIALECTS.get(engine or "", None)
        for stmt in sqlglot.parse(sql, read=dialect, error_level=None):
            if stmt is None:
                continue
            parsed_any = True
            ctes = {
                (cte.alias_or_name or "").lower(): cte.this
                for cte in stmt.find_all(exp.CTE) if cte.alias_or_name
            }
            for join in stmt.find_all(exp.Join):
                kind = (join.args.get("kind") or "").upper()
                side = (join.args.get("side") or "").upper()
                is_cross = kind == "CROSS"
                # A join with neither ON nor USING is an implicit cross product.
                # NATURAL joins carry their own condition and are exempt.
                on_less = (not is_cross and not join.args.get("on") and not join.args.get("using")
                           and "NATURAL" not in kind and "NATURAL" not in side)
                if not (is_cross or on_less):
                    continue
                if _join_has_single_row_side(join, ctes, primary_keys or {}):
                    continue
                found_cross = found_cross or is_cross
                found_on_less = found_on_less or on_less
    except Exception as exc:
        # Parsing is best-effort. Worth a debug line (not warning —
        # syntax_validator already ran, so this is "exotic dialect construct",
        # not garbage) so a "why didn't the AST check fire" question has a trail.
        logger.debug("Cartesian-join AST check failed to parse, regex fallback used: %s", exc)
        parsed_any = False

    if not parsed_any:
        # The regex is ONLY the parse-failure fallback now. It used to set
        # found_cross BEFORE the AST loop, so an AST exemption (or a CROSS
        # JOIN inside a string literal) could never clear it.
        found_cross = bool(_CROSS_JOIN_RE.search(sql))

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
