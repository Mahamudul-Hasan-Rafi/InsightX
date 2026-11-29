"""
eval/matcher.py
────────────────
Execution-match scorer. Implements the normative definition in `eval/README.md`
§1 — read that first; this module is only its mechanical realisation.

Deliberately dependency-free (stdlib only) and side-effect-free: it takes two
already-executed result sets and returns a verdict. It never touches a database,
an LLM, or the pipeline, so it is fast to unit-test with constructed fixtures.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Sequence

# Float comparison tolerance — README §1.4.
REL_TOL = 1e-6
ABS_TOL = 1e-9

# Sentinel for SQL NULL. A dedicated object (not None) so a literal string
# "None" in the data can never be mistaken for a NULL.
NULL = "\x00__NULL__"


# ─────────────────────────────────────────────────────────────────────────────
# Outcome taxonomy — README §1.6
# ─────────────────────────────────────────────────────────────────────────────
PASS          = "PASS"
# A faithful PROJECTION of the golden result: every generated column matches a
# distinct golden column and the rows agree, but the golden projected more
# columns than the question required. Counted as a pass (see compare_results),
# kept separate so the scorecard still shows where leniency was applied.
PASS_COLUMN_SUBSET = "PASS_COLUMN_SUBSET"
# Every outcome that counts toward accuracy. Import this rather than comparing
# against the PASS literal, or a new pass-like outcome silently stops counting.
PASSING_OUTCOMES = frozenset({PASS, "PASS_COLUMN_SUBSET"})
FAIL_ROWS     = "FAIL_ROWS"
FAIL_COLUMNS  = "FAIL_COLUMNS"
FAIL_EXEC     = "FAIL_EXEC"
FAIL_NO_SQL   = "FAIL_NO_SQL"
ERROR_GOLDEN  = "ERROR_GOLDEN"


@dataclass
class MatchResult:
    """Verdict for one case. `outcome` is the headline; the rest is diagnostics."""
    outcome:          str
    match_unordered:  bool = False          # headline metric (README §1.2)
    match_ordered:    bool = False          # diagnostic
    golden_rows:      int = 0
    actual_rows:      int = 0
    golden_cols:      int = 0
    actual_cols:      int = 0
    unmatched_golden_cols: list[int] = field(default_factory=list)
    detail:           str = ""
    # Lenient near-miss flag — see partial_match(). NEVER changes `outcome`, so
    # strict PASS counts and every existing baseline keep their meaning.
    partial:          bool = False


# ─────────────────────────────────────────────────────────────────────────────
# Value normalization — README §1.3
# ─────────────────────────────────────────────────────────────────────────────

def normalize_value(v: Any) -> Any:
    """
    Reduce a database cell to a canonical comparable form.

    Numeric values are returned as float so that Oracle's inconsistent
    NUMBER/int/Decimal typing cannot produce a spurious mismatch; the float
    tolerance in values_equal() then absorbs ROUND()/division differences.
    """
    if v is None:
        return NULL
    if isinstance(v, bool):
        # Must precede the int branch — bool is a subclass of int in Python.
        return v
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, datetime):
        # Truncate to milliseconds: Oracle and the driver disagree on
        # sub-millisecond precision often enough to cause false negatives.
        return v.replace(microsecond=(v.microsecond // 1000) * 1000).isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, str):
        return v.strip()
    return str(v)


def values_equal(a: Any, b: Any) -> bool:
    """Single-cell equality, with NULL==NULL true and float tolerance."""
    if a == NULL or b == NULL:
        return a == b            # NULL matches only NULL — README §1.5
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return True
        return math.isclose(a, b, rel_tol=REL_TOL, abs_tol=ABS_TOL)
    return a == b


def _quantise(v: Any) -> Any:
    """
    Bucket key for ONE cell. Floats are quantised to 9 SIGNIFICANT digits — a
    RELATIVE grid, like the tolerance itself (REL_TOL) — so two cells in the
    same bucket always differ by far less than the tolerance; everything else
    is returned as-is.

    WHY NOT round(v, 6) (the previous rule, fixed 2026-11-29): six DECIMAL
    places is an ABSOLUTE grid, wrong in both directions:
      * too strict for large numbers — BIRD B1476's correct 402,524,570.16999483
        vs the reference's 402,524,570.17 (a 1e-11 relative float-summation
        difference) landed in different buckets, and the row comparison, which
        compared buckets only, scored a correct answer FAIL_ROWS;
      * too loose for tiny ones — 1e-8 and 2e-8 both became 0.0, so the bucket
        comparison PASSED values values_equal() itself rejects.
    A bucket is only a fast path: cells that land in different buckets are
    still compared with values_equal() (see _rows_equal), so the tolerance
    decides, exactly as README §1.4 says.
    """
    if isinstance(v, float):
        if math.isnan(v):
            return "\x00__NaN__"   # NaN != NaN would never match in a Counter
        if math.isinf(v):
            return v
        return float(f"{v:.9g}")
    return v


def _col_key(values: Sequence[Any]) -> tuple:
    """
    Hashable fingerprint of a column's value-vector, used for fast candidate
    lookup. Floats are quantised (_quantise) so that values differing only by
    float noise usually land in the same bucket; a miss falls back to the
    tolerance-aware scan in _align_columns, so quantisation never decides.
    """
    return tuple(_quantise(v) for v in values)


# ─────────────────────────────────────────────────────────────────────────────
# Core comparison
# ─────────────────────────────────────────────────────────────────────────────

def _columns_of(rows: list[list[Any]], n_cols: int) -> list[list[Any]]:
    """Transpose a row-major result set into a list of column value-vectors."""
    return [[row[i] for row in rows] for i in range(n_cols)]


def _align_columns(
    golden_cols: list[list[Any]],
    actual_cols: list[list[Any]],
) -> tuple[list[int], list[int]]:
    """
    Injectively match every golden column to an actual column with an equal
    value-vector (README §1.1). Extra actual columns are allowed and ignored.

    Greedy is sufficient and correct here despite being a bipartite-matching
    problem in general: two golden columns with identical value-vectors are
    interchangeable, so any injective assignment that succeeds is as good as
    any other. Returns (mapping, unmatched_golden_indices) where mapping[i] is
    the actual-column index chosen for golden column i (-1 if unmatched).
    """
    used: set[int] = set()
    mapping: list[int] = []
    unmatched: list[int] = []

    # Bucket actual columns by fingerprint so the common case is O(1), not O(n).
    buckets: dict[tuple, list[int]] = {}
    for j, col in enumerate(actual_cols):
        buckets.setdefault(_col_key(col), []).append(j)

    for i, gcol in enumerate(golden_cols):
        chosen = -1
        for j in buckets.get(_col_key(gcol), []):
            if j not in used:
                chosen = j
                break
        if chosen == -1:
            # Fingerprint miss — fall back to a tolerance-aware linear scan,
            # which catches float differences that quantisation split apart.
            for j, acol in enumerate(actual_cols):
                if j in used or len(acol) != len(gcol):
                    continue
                if all(values_equal(x, y) for x, y in zip(gcol, acol)):
                    chosen = j
                    break
        if chosen == -1:
            unmatched.append(i)
            mapping.append(-1)
        else:
            used.add(chosen)
            mapping.append(chosen)
    return mapping, unmatched


def _row_multiset(rows: list[list[Any]], cols: list[int]) -> Counter:
    """Bag of rows projected onto `cols`, bucketed per cell (_quantise)."""
    return Counter(tuple(_quantise(r[c]) for c in cols) for r in rows)


# Rows left over after the bucket fast path are matched pairwise; beyond this
# many the comparison stays strict (bucket-only) rather than going quadratic.
# Real residuals are a handful of float-noise rows; 2,000 is generous.
_MAX_TOLERANT_RESIDUAL = 2000


def _rows_equal(left_rows: list[list[Any]], left_cols: list[int],
                right_rows: list[list[Any]], right_cols: list[int]) -> bool:
    """
    Order-insensitive row-bag equality of two results projected onto aligned
    columns, with the README §1.4 float tolerance actually applied.

      1. Fast path: the bucketed multisets (_row_multiset) are equal.
      2. Otherwise the rows NOT matched by bucket — normally a few rows whose
         floats differ by summation noise — are matched one-to-one with
         values_equal() on every projected cell. Any unmatched row → False.

    Greedy pairing is exact for the residuals that occur in practice (each
    leftover row has one tolerant partner). It could only miss a valid
    pairing if several leftover rows were mutually within tolerance of each
    other in conflicting ways, which would make them indistinguishable to a
    reader too.
    """
    if len(left_rows) != len(right_rows):
        return False
    lk = [tuple(_quantise(r[c]) for c in left_cols) for r in left_rows]
    rk = [tuple(_quantise(r[c]) for c in right_cols) for r in right_rows]
    lc, rc = Counter(lk), Counter(rk)
    if lc == rc:
        return True
    only_l, only_r = lc - rc, rc - lc
    if sum(only_l.values()) > _MAX_TOLERANT_RESIDUAL:
        return False

    def residual(rows, cols, keys, extra):
        left = dict(extra)
        out = []
        for r, k in zip(rows, keys):
            if left.get(k, 0) > 0:
                left[k] -= 1
                out.append([r[c] for c in cols])
        return out

    res_l = residual(left_rows, left_cols, lk, only_l)
    res_r = residual(right_rows, right_cols, rk, only_r)
    used = [False] * len(res_r)
    for row in res_l:
        for j, other in enumerate(res_r):
            if not used[j] and all(values_equal(x, y) for x, y in zip(row, other)):
                used[j] = True
                break
        else:
            return False
    return True


def has_top_level_order_by(sql: str) -> bool:
    """
    Whether `sql` ends with a top-level ORDER BY (drives the `match_ordered`
    diagnostic only — never the headline metric; see README §1.2).

    Heuristic by design: strips string literals, then checks whether the last
    ORDER BY occurs at paren-depth 0, so an ORDER BY inside a subquery or an
    OVER(...) window clause does not count.
    """
    s = re.sub(r"'[^']*'", "''", sql)
    depth = 0
    last_top_level = -1
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and s[i:i + 8].upper() == "ORDER BY":
            last_top_level = i
        i += 1
    return last_top_level != -1


def _is_numeric_col(col: list[Any]) -> bool:
    """A column of numbers (ignoring NULLs), e.g. a count, sum or percentage."""
    vals = [v for v in col if v != NULL]
    return bool(vals) and all(isinstance(v, float) for v in vals)


def partial_match(golden_rows: list[list[Any]], actual_rows: list[list[Any]]) -> bool:
    """
    "Right rows, right numbers, different labels" — the near-miss the strict
    scorer reports as a plain failure.

    WHY THIS EXISTS. Strict execution match needs every golden column's
    value-vector to appear in the generated result. ORBHRM's references return
    raw CODES where the question asks in words ("designation", "division",
    "category", "leave type" -> DG788, DV366, CT001, LV001) and echo an
    identifier the question already named (the employee's name next to the
    one number asked for). A model that answers with the decoded NAME, or
    without the echo, is not wrong — yet every such answer scored FAIL.

    RULES (all must hold):
      1. same number of rows;
      2. every NUMERIC golden column is found in the result (the measured
         answer itself must be right — counts, sums, balances, percentages);
      3. at least one golden column is found;
      4. the rows agree as a multiset on the columns that were found, i.e. the
         result is about the same entities.
    Only NON-numeric golden columns (codes, names, dates) may differ or be
    absent. A wrong number can therefore never be partial.
    """
    if not golden_rows or len(golden_rows) != len(actual_rows):
        return False
    g_rows = [[normalize_value(v) for v in r] for r in golden_rows]
    a_rows = [[normalize_value(v) for v in r] for r in actual_rows]
    g_n, a_n = len(g_rows[0]), len(a_rows[0]) if a_rows else 0
    if not a_n:
        return False
    g_cols, a_cols = _columns_of(g_rows, g_n), _columns_of(a_rows, a_n)
    key = lambda x: (str(type(x)), str(x))
    mapping, unmatched = _align_columns(
        [sorted(c, key=key) for c in g_cols], [sorted(c, key=key) for c in a_cols]
    )
    matched = [i for i, j in enumerate(mapping) if j >= 0]
    if not matched or any(_is_numeric_col(g_cols[i]) for i in unmatched):
        return False
    return _rows_equal(g_rows, matched, a_rows, [mapping[i] for i in matched])


def compare_results(
    golden_rows: list[list[Any]],
    actual_rows: list[list[Any]],
    golden_sql: str = "",
) -> MatchResult:
    """
    Strict README §1 comparison, plus the lenient `partial` flag on failures.
    The headline `outcome` is exactly what _compare_strict returns.
    """
    res = _compare_strict(golden_rows, actual_rows, golden_sql)
    if res.outcome in (FAIL_ROWS, FAIL_COLUMNS):
        res.partial = partial_match(golden_rows, actual_rows)
    return res


def _compare_strict(
    golden_rows: list[list[Any]],
    actual_rows: list[list[Any]],
    golden_sql: str = "",
) -> MatchResult:
    """
    Compare two executed result sets per README §1.

    Both inputs are row-major (list of rows, each row a list of cells) exactly
    as the pipeline's executor returns them.
    """
    g_rows = [[normalize_value(v) for v in r] for r in golden_rows]
    a_rows = [[normalize_value(v) for v in r] for r in actual_rows]

    g_ncols = len(g_rows[0]) if g_rows else 0
    a_ncols = len(a_rows[0]) if a_rows else 0

    res = MatchResult(
        outcome=FAIL_ROWS,
        golden_rows=len(g_rows), actual_rows=len(a_rows),
        golden_cols=g_ncols,     actual_cols=a_ncols,
    )

    # Both empty → vacuous match (e.g. P11, P21).
    if not g_rows and not a_rows:
        res.outcome, res.match_unordered, res.match_ordered = PASS, True, True
        res.detail = "both result sets empty"
        return res

    if len(g_rows) != len(a_rows):
        res.detail = f"row count differs: golden={len(g_rows)} actual={len(a_rows)}"
        return res

    if a_ncols < g_ncols:
        # NARROWER THAN GOLDEN — not automatically wrong.
        #
        # Several goldens project more than the question asked for. H19 asks
        # "What percentage of employees is in each division? Show the division
        # name" and its golden returns three columns (name, count, pct); a
        # two-column answer (name, pct) answers the question exactly and was
        # being scored FAIL_COLUMNS. Chasing that to "fix" the prompt spends
        # effort on the reference, not the pipeline.
        #
        # So: if EVERY actual column value-matches a DISTINCT golden column and
        # the rows agree on those columns, the generated result is a faithful
        # projection of the golden one and counts as a pass.
        #
        # Reported under its own outcome rather than folded into PASS. A
        # dropped column can also be a real defect (the measure the question
        # asked for), and the only defence against that is keeping the
        # leniency VISIBLE on the scorecard with the missing columns named,
        # instead of silently widening what "PASS" means.
        a_cols_sub = _columns_of(a_rows, a_ncols)
        g_cols_sub = _columns_of(g_rows, g_ncols)
        # Reversed arguments: match every ACTUAL column to a distinct GOLDEN
        # one, which is the subset direction.
        mapping_sub, unmatched_actual = _align_columns(a_cols_sub, g_cols_sub)
        if not unmatched_actual and _rows_equal(a_rows, list(range(a_ncols)),
                                                g_rows, [j for j in mapping_sub if j >= 0]):
            kept = sorted(j for j in mapping_sub if j >= 0)
            dropped = [j for j in range(g_ncols) if j not in kept]
            res.outcome = PASS_COLUMN_SUBSET
            res.match_unordered = True
            res.match_ordered = True
            res.unmatched_golden_cols = dropped
            res.detail = (
                f"every generated column matches a golden column and the rows "
                f"agree; golden column(s) {dropped} not projected"
            )
            return res

        res.outcome = FAIL_COLUMNS
        res.detail = f"actual has fewer columns ({a_ncols}) than golden ({g_ncols})"
        res.unmatched_golden_cols = list(range(g_ncols))
        return res

    g_cols = _columns_of(g_rows, g_ncols)
    a_cols = _columns_of(a_rows, a_ncols)

    # ── Ordered check: compare column vectors as-is (position significant).
    mapping_ord, unmatched_ord = _align_columns(g_cols, a_cols)
    ordered_ok = not unmatched_ord

    # ── Unordered check (headline): sort each column vector independently is
    # WRONG — it would break row correspondence. Instead align columns on the
    # sorted-row projection, i.e. compare the multiset of whole rows.
    #
    # Strategy: try every injective column alignment implied by the ordered
    # pass first (cheap, and correct whenever ordering already agrees). If the
    # ordered pass failed, fall back to matching on sorted column vectors,
    # which is order-insensitive, then verify with a row multiset comparison.
    if ordered_ok:
        cols_idx = [j for j in mapping_ord if j >= 0]
        unordered_ok = _rows_equal(g_rows, list(range(g_ncols)), a_rows, cols_idx)
    else:
        g_sorted = [sorted(c, key=lambda x: (str(type(x)), str(x))) for c in g_cols]
        a_sorted = [sorted(c, key=lambda x: (str(type(x)), str(x))) for c in a_cols]
        mapping_un, unmatched_un = _align_columns(g_sorted, a_sorted)
        if unmatched_un:
            # Reaching here means the result was structurally WIDE ENOUGH
            # (a_ncols >= g_ncols was checked above) but a golden column's
            # values could not be found anywhere in it. That is a value defect,
            # not a shape defect, so it is FAIL_ROWS — FAIL_COLUMNS is reserved
            # for the structural case (generated returned fewer columns than
            # golden), which short-circuits earlier. Without this distinction a
            # simple wrong-number answer would be misreported as a missing
            # column, sending debugging down the wrong path.
            res.outcome = FAIL_ROWS
            res.unmatched_golden_cols = unmatched_un
            res.detail = (
                f"{len(unmatched_un)} golden column(s) (indices {unmatched_un}) have no "
                f"matching value-vector in the generated result — values differ"
            )
            return res
        cols_idx = [j for j in mapping_un if j >= 0]
        unordered_ok = _rows_equal(g_rows, list(range(g_ncols)), a_rows, cols_idx)

    res.match_unordered = unordered_ok
    # `match_ordered` is only meaningful when the golden query actually pins an
    # order; otherwise row order is arbitrary and the flag mirrors the headline.
    res.match_ordered = (ordered_ok and unordered_ok) if has_top_level_order_by(golden_sql) else unordered_ok

    if unordered_ok:
        res.outcome = PASS
        res.detail = "" if res.match_ordered else "row values match; row ORDER differs from golden"
    else:
        res.outcome = FAIL_ROWS
        res.detail = "same shape and columns, but row values differ"
    return res


# ─────────────────────────────────────────────────────────────────────────────
# Phase A2 — the four reporting grades (ORBHRM accuracy plan)
# ─────────────────────────────────────────────────────────────────────────────
# The outcomes above stay the scoring primitive (and the EKYC baseline keeps
# its meaning). The grades are a coarser, audience-facing view that separates
# "it did not run" from "it ran and returned the WRONG numbers" — the second is
# the dangerous one, and it is invisible to any suite that grades on execution
# success alone.

EXEC_FAIL            = "EXEC_FAIL"
EXEC_OK_VALUES_WRONG = "EXEC_OK_VALUES_WRONG"
GRADE_PASS           = "PASS"
CAVEAT_EXPECTED      = "CAVEAT_EXPECTED"
GOLDEN_ERROR         = "GOLDEN_ERROR"
PARTIAL_MATCH        = "PARTIAL_MATCH"   # lenient near-miss; see partial_match()

_GRADE_OF_OUTCOME = {
    PASS:         GRADE_PASS,
    FAIL_ROWS:    EXEC_OK_VALUES_WRONG,
    FAIL_COLUMNS: EXEC_OK_VALUES_WRONG,
    FAIL_EXEC:    EXEC_FAIL,
    FAIL_NO_SQL:  EXEC_FAIL,
    ERROR_GOLDEN: GOLDEN_ERROR,
}

# Outcomes produced by grade_caveat_case(). Kept distinct from PASS/FAIL_* so a
# caveat case can never be mistaken for a value-graded one in a scorecard.
CAVEAT_PASS = "CAVEAT_PASS"
CAVEAT_FAIL = "CAVEAT_FAIL"


def grade_of(outcome: str) -> str:
    """Map a scoring outcome to its reporting grade."""
    if outcome in (CAVEAT_PASS, CAVEAT_FAIL):
        return CAVEAT_EXPECTED
    return _GRADE_OF_OUTCOME.get(outcome, EXEC_FAIL)


def _trap_touched(trap: str, columns: set, tables: set, has_star: bool) -> bool:
    """Does the executed SQL touch one trap object ('TABLE' or 'TABLE.COLUMN')?"""
    trap = trap.lower()
    if "." in trap:
        tbl, col = trap.split(".", 1)
        return (tbl, col) in columns or (has_star and tbl in tables)
    return trap in tables


def grade_caveat_case(
    trap_objects: list[str],
    caveats: list[dict],
    generated_sql: str,
    engine: str = "oracle",
) -> tuple[str, str]:
    """
    Grade a deliberately-unanswerable trap case (plan §A2 / §C1).

    PASS when either:
      * a structured data-quality caveat names one of the trap objects — the
        pipeline answered but warned; or
      * the generated SQL touches NONE of the trap objects — the pipeline
        redirected (e.g. PYLATDTL -> PYATNYER) or declined to query it.
    FAIL when the SQL touched a trap object and no caveat was raised: a
    confident answer over masked/stale data, the worst outcome in the suite.

    Detection is STRUCTURAL (the `data_quality_caveats` state field and the
    SQL's AST), never a text search of the narrative. Returns (outcome, detail).
    """
    from app.modules.nl_query.sql_validator import find_referenced_columns

    traps = [t.strip() for t in trap_objects if t and t.strip()]
    named = {(c.get("object") or "").lower() for c in caveats or []}
    hit = sorted(t for t in traps if t.lower() in named
                 or any(n.startswith(t.lower() + ".") for n in named))
    if hit:
        return CAVEAT_PASS, f"caveat raised for {hit}"
    if not (generated_sql or "").strip():
        return CAVEAT_PASS, "no SQL generated — the pipeline declined to answer"
    columns, tables, has_star = find_referenced_columns(generated_sql, engine)
    touched = sorted(t for t in traps if _trap_touched(t, columns, tables, has_star))
    if not touched:
        return CAVEAT_PASS, "SQL avoided every trap object (redirected)"
    return CAVEAT_FAIL, f"SQL used {touched} with no data-quality caveat"
