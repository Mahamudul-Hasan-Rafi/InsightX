"""
tests/test_eval_matcher.py
───────────────────────────
Unit tests for the E1 execution-match scorer (`eval/matcher.py`).

These use constructed fixtures only — no database, no LLM — so they pin the
semantics defined in `eval/README.md` §1 independently of any live run. If a
future change to the matcher silently loosens or tightens matching, these fail.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from eval import matcher
from eval.matcher import compare_results, has_top_level_order_by, normalize_value


# ── §1.1 column comparison — by value, not name ──────────────────────────────
def test_extra_generated_columns_are_tolerated():
    """Golden ⊆ generated passes (README §1.1; mirrors baseline Prompt 04)."""
    golden = [["Dhaka", 67], ["Khulna", 22]]
    actual = [["uuid-1", "Dhaka", 67], ["uuid-2", "Khulna", 22]]
    assert compare_results(golden, actual).outcome == matcher.PASS


def test_dropping_a_golden_column_is_a_pass_when_the_rest_agrees():
    """
    A narrower result is a faithful PROJECTION, not a defect, when every
    column it does return matches a distinct golden column and the rows agree.

    Changed deliberately (2026-10-18, owner decision). Several goldens project
    more than the question asked for — H19 asks for a percentage per division
    and its golden also returns the raw count — so the old FAIL_COLUMNS sent
    effort at the reference rather than the pipeline. The leniency keeps its
    own outcome so the scorecard still shows where it was applied and which
    golden columns went missing.
    """
    golden = [["Ali", "ADV", 1999992, 1]]
    actual = [["Ali", 1]]
    res = compare_results(golden, actual)
    assert res.outcome == matcher.PASS_COLUMN_SUBSET
    assert res.outcome in matcher.PASSING_OUTCOMES
    assert res.unmatched_golden_cols == [1, 2]


def test_a_narrower_result_with_a_wrong_value_still_fails():
    """The guard on the leniency above: fewer columns is only forgiven when
    every returned column actually matches. A wrong number must not pass."""
    golden = [["Ali", "ADV", 1999992, 1]]
    actual = [["Ali", 2]]            # 2 != 1, and matches no golden column
    assert compare_results(golden, actual).outcome == matcher.FAIL_COLUMNS


def test_column_order_and_alias_are_irrelevant():
    golden = [["Dhaka", 67], ["Khulna", 22]]
    actual = [[67, "Dhaka"], [22, "Khulna"]]   # swapped positions
    assert compare_results(golden, actual).outcome == matcher.PASS


# ── §1.2 row comparison — multiset, order-insensitive headline ───────────────
def test_row_order_difference_still_passes_unordered():
    """The empirical basis for the headline metric (baseline Prompt 09)."""
    golden = [["a", 1], ["b", 2], ["c", 3]]
    actual = [["c", 3], ["a", 1], ["b", 2]]
    res = compare_results(golden, actual, golden_sql='SELECT x FROM t ORDER BY earliest')
    assert res.outcome == matcher.PASS
    assert res.match_unordered is True
    assert res.match_ordered is False, "ordered diagnostic must flag the difference"


def test_duplicate_rows_compared_as_multiset_not_set():
    golden = [["a"], ["a"], ["b"]]
    actual = [["a"], ["b"], ["b"]]      # same set, different multiset
    assert compare_results(golden, actual).outcome == matcher.FAIL_ROWS


def test_row_count_mismatch_fails():
    res = compare_results([["a"], ["b"]], [["a"]])
    assert res.outcome == matcher.FAIL_ROWS
    assert "row count differs" in res.detail


# ── §1.3 / §1.4 / §1.5 normalization, tolerance, NULLs ───────────────────────
def test_decimal_int_float_are_interchangeable():
    assert compare_results([[Decimal("42")]], [[42]]).outcome == matcher.PASS
    assert compare_results([[42]], [[42.0]]).outcome == matcher.PASS


def test_float_tolerance_absorbs_rounding_noise():
    assert compare_results([[2.4200000001]], [[2.42]]).outcome == matcher.PASS


def test_float_tolerance_does_not_mask_real_arithmetic_errors():
    """1 vs 1000 (baseline Prompt 13's unit bug) must never be tolerated."""
    assert compare_results([[1.0]], [[1000.0]]).outcome == matcher.FAIL_ROWS


def test_float_tolerance_is_relative_for_large_numbers():
    """BIRD B1476 (2026-11-29): the same SUM in two summation orders differs at
    1e-11 relative. The old absolute round(v, 6) bucketing scored it FAIL_ROWS."""
    assert compare_results([[Decimal("402524570.17")]], [[402524570.16999483]]).outcome == matcher.PASS
    # ...and in a multi-row result, where only the row-bag comparison sees it.
    golden = [["CZK", 402524570.17], ["EUR", 18.5]]
    actual = [["EUR", 18.5], ["CZK", 402524570.16999483]]
    assert compare_results(golden, actual).outcome == matcher.PASS


def test_tiny_values_are_not_collapsed_by_bucketing():
    """round(v, 6) turned 1e-8 and 2e-8 into the same 0.0 bucket and PASSED a
    100% difference that values_equal() itself rejects."""
    assert compare_results([[1e-8]], [[2e-8]]).outcome == matcher.FAIL_ROWS


def test_nan_matches_nan_in_row_comparison():
    nan = float("nan")
    assert compare_results([["a", nan]], [["a", nan]]).outcome == matcher.PASS


def test_null_equals_null_but_not_zero_or_empty_string():
    assert compare_results([[None]], [[None]]).outcome == matcher.PASS
    assert compare_results([[None]], [[0]]).outcome == matcher.FAIL_ROWS
    assert compare_results([[None]], [[""]]).outcome == matcher.FAIL_ROWS


def test_string_comparison_is_case_sensitive():
    """A wrong-case status code is a real defect, not a formatting difference."""
    assert compare_results([["A"]], [["a"]]).outcome == matcher.FAIL_ROWS


def test_whitespace_is_stripped():
    assert compare_results([["Dhaka"]], [["  Dhaka  "]]).outcome == matcher.PASS


def test_datetime_normalizes_to_millisecond_iso():
    a = datetime(2025, 4, 7, 19, 38, 6, 425123)
    b = datetime(2025, 4, 7, 19, 38, 6, 425987)   # differs below millisecond
    assert normalize_value(a) == normalize_value(b)


def test_both_empty_result_sets_match_vacuously():
    """Baseline P11/P21 return zero rows."""
    res = compare_results([], [])
    assert res.outcome == matcher.PASS
    assert "empty" in res.detail


# ── ORDER BY detection (drives the ordered diagnostic only) ──────────────────
@pytest.mark.parametrize("sql,expected", [
    ('SELECT a FROM t ORDER BY a', True),
    ('SELECT a FROM t', False),
    # ORDER BY inside a window function is not a top-level ordering
    ('SELECT RANK() OVER (ORDER BY x) FROM t', False),
    # ...nor inside a subquery
    ('SELECT * FROM (SELECT a FROM t ORDER BY a) s', False),
    # a literal containing the words must not trigger it
    ("SELECT 'ORDER BY x' FROM t", False),
])
def test_top_level_order_by_detection(sql, expected):
    assert has_top_level_order_by(sql) is expected


# ── Golden-set integrity ─────────────────────────────────────────────────────
def test_golden_set_is_well_formed():
    from eval.datasets.ekyc_golden import GOLDEN_CASES
    assert len(GOLDEN_CASES) == 30
    for c in GOLDEN_CASES:
        assert c["golden_sql"].strip().upper().startswith(("SELECT", "WITH")), c["id"]
        assert ";" not in c["golden_sql"].strip().rstrip(";"), c["id"]
        assert c["category"] in {"simple", "join", "nested", "analytical"}, c["id"]
        assert c["baseline_grade"] in {"PASS", "FAIL", "NA"}, c["id"]


def test_known_failures_are_tagged_and_match_the_baseline_doc():
    """The 5 FAILs in SQL Accuracy.md, pinned so the set can't drift silently."""
    from eval.datasets.ekyc_golden import GOLDEN_CASES
    failures = {c["id"] for c in GOLDEN_CASES if c["baseline_grade"] == "FAIL"}
    assert failures == {"P02", "P10", "P13", "P24", "P27"}
    for c in GOLDEN_CASES:
        if c["baseline_grade"] == "FAIL":
            assert "known-failure" in c["tags"], c["id"]


def test_tuning_split_excludes_the_fewshot_near_duplicate():
    """Spec §7.3 — no parameter may be fit on a near-dup of a few-shot example."""
    from eval.datasets.ekyc_golden import cases_for
    tuning = cases_for(exclude_tags={"near-dup-fewshot"})
    assert "P03" not in {c["id"] for c in tuning}
    assert len(tuning) == 29
