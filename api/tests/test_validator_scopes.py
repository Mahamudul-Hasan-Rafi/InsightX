"""
tests/test_validator_scopes.py
──────────────────────────────
Part 3a/3b (2026-10-18): validator false positives on CTE queries, and the
fail-safe alias fix in the governance walkers.

Measured: find_hallucinated_columns rejected two valid CTE queries ("These
columns don't exist: e.emp_code, d.day"), and find_unauthorized_tables treated
a CTE name as a table, so for any non-admin caller every CTE query was blocked.
Pure — no database.
"""
from __future__ import annotations

from app.modules.nl_query.column_governance import build_governance, mask_rows
from app.modules.nl_query.sql_validator import (
    find_hallucinated_columns,
    find_referenced_columns,
    find_restricted_columns,
    find_unauthorized_tables,
    map_output_columns,
    map_output_origins,
)

KNOWN = {"T": {"PYEMPCDE", "PYEMPNAM"}, "U": {"Y"}}


# ── 3a — scope-aware hallucination check ─────────────────────────────────────

def test_cte_output_column_through_a_reused_alias_is_not_flagged():
    sql = "WITH emp AS (SELECT e.PYEMPCDE AS emp_code FROM T e) SELECT e.emp_code FROM emp e"
    assert find_hallucinated_columns(sql, KNOWN, engine="oracle") == []


def test_calendar_cte_column_is_not_flagged():
    sql = ("WITH days AS (SELECT DATE '2023-01-01' + LEVEL - 1 AS day FROM dual "
           "CONNECT BY LEVEL <= 3) SELECT d.day FROM days d")
    assert find_hallucinated_columns(sql, KNOWN, engine="oracle") == []


def test_invented_column_on_a_base_table_is_still_flagged():
    assert find_hallucinated_columns("SELECT e.NOPE FROM T e", KNOWN, engine="oracle") == ["e.NOPE"]


def test_invented_column_inside_a_cte_body_is_still_flagged():
    sql = "WITH emp AS (SELECT e.NOPE AS x FROM T e) SELECT x FROM emp"
    assert find_hallucinated_columns(sql, KNOWN, engine="oracle") == ["e.NOPE"]


def test_alias_reused_in_a_correlated_subquery_resolves_per_scope():
    # Outer `e` is T, inner `e` is U. Flattened, one of them was checked
    # against the wrong table.
    sql = "SELECT e.PYEMPNAM FROM T e WHERE EXISTS (SELECT 1 FROM U e WHERE e.Y = 1)"
    assert find_hallucinated_columns(sql, KNOWN, engine="oracle") == []


def test_correlated_reference_to_an_outer_alias_is_checked():
    sql = "SELECT 1 FROM T e WHERE EXISTS (SELECT 1 FROM U u WHERE u.Y = e.NOPE)"
    assert find_hallucinated_columns(sql, KNOWN, engine="oracle") == ["e.NOPE"]


# ── 3b — CTE names and DUAL are not tables ───────────────────────────────────

ALLOWED = {"T", "U"}


def test_cte_over_allowed_tables_passes_for_a_restricted_caller():
    sql = "WITH emp AS (SELECT PYEMPCDE FROM T) SELECT * FROM emp"
    assert find_unauthorized_tables(sql, ALLOWED, engine="oracle") == []


def test_cte_body_reading_a_forbidden_table_is_blocked():
    sql = "WITH emp AS (SELECT * FROM SECRET) SELECT * FROM emp"
    assert find_unauthorized_tables(sql, ALLOWED, engine="oracle") == ["SECRET"]


def test_cte_named_like_a_forbidden_table_shadows_it():
    sql = "WITH SECRET AS (SELECT * FROM T) SELECT * FROM SECRET"
    assert find_unauthorized_tables(sql, ALLOWED, engine="oracle") == []


def test_nested_cte_names_are_collected():
    sql = "SELECT * FROM (WITH inner_c AS (SELECT * FROM T) SELECT * FROM inner_c) x"
    assert find_unauthorized_tables(sql, ALLOWED, engine="oracle") == []


def test_schema_qualified_reference_is_always_a_real_table():
    sql = "WITH SECRET AS (SELECT * FROM T) SELECT * FROM HR.SECRET"
    assert find_unauthorized_tables(sql, ALLOWED, engine="oracle") == ["SECRET"]


def test_unrestricted_caller_is_unchanged():
    assert find_unauthorized_tables("SELECT * FROM SECRET", None, engine="oracle") == []


def test_oracle_dual_forms_are_exempt():
    for sql in ("SELECT 1 FROM dual", "SELECT 1 FROM SYS.DUAL", "SELECT 1 FROM orbhrm.dual",
                "WITH d AS (SELECT LEVEL l FROM dual CONNECT BY LEVEL <= 3) SELECT l FROM d"):
        assert find_unauthorized_tables(sql, ALLOWED, engine="oracle", schema_name="ORBHRM") == [], sql


def test_dual_qualified_by_another_schema_is_checked():
    assert find_unauthorized_tables("SELECT 1 FROM OTHER.DUAL", ALLOWED, engine="oracle",
                                    schema_name="ORBHRM") == ["DUAL"]


def test_dual_is_not_exempt_on_other_engines():
    assert find_unauthorized_tables("SELECT 1 FROM dual", ALLOWED, engine="postgresql") == ["dual"]


# ── Fail-safe alias union in the governance walkers ──────────────────────────

def _restricted(*pairs):
    pairs = {(c.lower(), t.lower()) for t, c in pairs}
    return lambda col, table: (col.lower(), (table or "").lower()) in pairs


def test_restricted_column_through_an_alias_reused_across_scopes_is_caught():
    # Outer `a` is applicant (restricted ssn). Flattened, `a` resolved to the
    # inner orders table and the restricted reference was missed.
    sql = ("WITH t AS (SELECT a.oid FROM orders a) "
           "SELECT a.ssn FROM applicant a JOIN t ON 1 = 1")
    assert find_restricted_columns(sql, _restricted(("applicant", "ssn"))) == ["ssn"]


def test_referenced_columns_no_longer_report_cte_names_as_tables():
    _cols, tables, _star = find_referenced_columns("WITH c AS (SELECT x FROM t1) SELECT x FROM c")
    assert tables == {"t1"}


# ── Masking follows the SOURCE column (amendment 3) ──────────────────────────

GOV = build_governance([{"table_name": "applicant", "column_name": "ssn",
                         "sensitivity_tag": "restricted", "pii_flag": False}])


def _mask(sql, columns):
    sources, tables, _ = map_output_columns(sql)
    rows, masked = mask_rows(columns, [["v"] * len(columns)], GOV, column_sources=sources,
                             query_tables=tables, column_origins=map_output_origins(sql))
    return masked


def test_restricted_column_renamed_inside_a_cte_and_selected_outside_is_masked():
    sql = "WITH c AS (SELECT a.ssn AS x FROM applicant a) SELECT c.x FROM c"
    assert _mask(sql, ["x"]) == ["x"]


def test_renamed_column_in_a_plain_select_is_masked():
    assert _mask("SELECT ssn AS x FROM applicant", ["x"]) == ["x"]


def test_star_inside_a_single_source_cte_preserves_exact_column_origins():
    assert _mask("WITH c AS (SELECT * FROM applicant) SELECT c.y FROM c", ["y"]) == []
    assert _mask("WITH c AS (SELECT * FROM applicant) SELECT c.ssn AS y FROM c", ["y"]) == ["y"]
    assert _mask("WITH a AS (SELECT ssn AS x FROM applicant), b AS (SELECT * FROM a) SELECT x FROM b", ["x"]) == ["x"]
    assert _mask("WITH a AS (SELECT y FROM applicant), b AS (SELECT * FROM a) SELECT y FROM b", ["y"]) == []


def test_unused_cte_does_not_taint_a_public_aggregate():
    sql = ("WITH secret AS (SELECT * FROM applicant), daily AS "
           "(SELECT MAX(created_at) AS last_time FROM events) "
           "SELECT SUM(CASE WHEN last_time IS NOT NULL THEN 1 ELSE 0 END) AS total FROM daily")
    assert _mask(sql, ["total"]) == []
    assert map_output_origins(sql)["total"] == {("events", "created_at")}


def test_filter_in_nested_exists_is_not_a_returned_confidential_value():
    sql = ("SELECT SUM(CASE WHEN EXISTS(SELECT 1 FROM applicant a WHERE a.ssn = e.id) "
           "THEN 1 ELSE 0 END) AS total FROM events e")
    assert _mask(sql, ["total"]) == []
    # A projected scalar or a direct computed value still carries sensitivity.
    assert _mask("SELECT (SELECT MAX(ssn) FROM applicant) AS x FROM events", ["x"]) == ["x"]
    assert _mask("SELECT CASE WHEN ssn IS NULL THEN 0 ELSE 1 END AS x FROM applicant", ["x"]) == ["x"]


def test_resolved_public_alias_does_not_inherit_an_unrelated_secret_name():
    assert _mask("SELECT name AS ssn FROM country", ["ssn"]) == []


def test_unresolved_cte_projection_keeps_conservative_masking():
    assert _mask("WITH c AS (SELECT ssn AS x FROM applicant) SELECT c.unknown FROM c", ["unknown"]) == ["unknown"]


def test_ungoverned_rename_is_not_masked():
    assert _mask("SELECT name AS x FROM country", ["x"]) == []


def test_origins_are_none_when_the_sql_cannot_be_read():
    assert map_output_origins("not sql (((") is None
