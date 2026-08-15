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


def _col_key(values: Sequence[Any]) -> tuple:
    """
    Hashable fingerprint of a column's value-vector, used for fast candidate
    lookup. Floats are quantised so that values differing only within tolerance
    land in the same bucket; exact comparison still happens in values_equal().
    """
    out = []
    for v in values:
        if isinstance(v, float):
            out.append(round(v, 6))
        else:
            out.append(v)
    return tuple(out)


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
    """Bag of rows projected onto `cols`, for order-insensitive comparison."""
    return Counter(tuple(_col_key([r[c]])[0] for c in cols) for r in rows)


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


def compare_results(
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
        unordered_ok = _row_multiset(g_rows, list(range(g_ncols))) == _row_multiset(a_rows, cols_idx)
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
        unordered_ok = _row_multiset(g_rows, list(range(g_ncols))) == _row_multiset(a_rows, cols_idx)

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
