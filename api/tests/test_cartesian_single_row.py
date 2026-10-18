"""
tests/test_cartesian_single_row.py
──────────────────────────────────
Part 3c (2026-10-18): a cross join against a side PROVABLY at most one row is
not a Cartesian product. Measured: the critic's deterministic check flagged
"every day of 2023 × employee 000241" and forced a rewrite. Pure — no database.
"""
from __future__ import annotations

from app.modules.nl_query.context_builder import primary_keys_from_schema_context
from app.modules.nl_query.result_shape import check_cartesian_join

CAL = "WITH days AS (SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365) "
PK = {"emp": {"comp", "code"}}


def test_calendar_cross_one_employee_fixed_by_full_key_is_not_flagged():
    sql = CAL + "SELECT k.d FROM days k CROSS JOIN EMP e WHERE e.COMP = '200' AND e.CODE = '000241'"
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") == ""


def test_employee_first_then_calendar_is_symmetric():
    sql = CAL + "SELECT k.d FROM EMP e CROSS JOIN days k WHERE e.COMP = '200' AND e.CODE = '000241'"
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") == ""


def test_partial_composite_key_is_flagged():
    sql = CAL + "SELECT k.d FROM days k CROSS JOIN EMP e WHERE e.CODE = '000241'"
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") != ""


def test_key_fixed_under_an_or_is_flagged():
    sql = CAL + ("SELECT k.d FROM days k CROSS JOIN EMP e "
                 "WHERE e.COMP = '200' AND (e.CODE = '000241' OR e.CODE = '000242')")
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") != ""


def test_aggregate_cte_is_not_flagged():
    sql = ("WITH tot AS (SELECT COUNT(*) AS n FROM EMP) "
           "SELECT e.CODE, t.n FROM EMP e CROSS JOIN tot t")
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") == ""


def test_window_aggregate_keeps_every_row_and_is_flagged():
    sql = ("WITH tot AS (SELECT COUNT(*) OVER () AS n FROM EMP) "
           "SELECT e.CODE, t.n FROM EMP e CROSS JOIN tot t")
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") != ""


def test_connect_by_calendar_against_a_many_row_table_is_flagged():
    sql = CAL + "SELECT k.d, e.CODE FROM days k CROSS JOIN EMP e"
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") != ""


def test_dual_generator_inline_is_flagged():
    sql = "SELECT e.CODE FROM EMP e CROSS JOIN (SELECT LEVEL l FROM dual CONNECT BY LEVEL <= 9) g"
    assert check_cartesian_join(sql, primary_keys=PK, engine="oracle") != ""


def test_bare_dual_is_one_row():
    assert check_cartesian_join("SELECT e.CODE FROM EMP e CROSS JOIN dual", engine="oracle") == ""


def test_no_pk_metadata_keeps_flagging():
    sql = CAL + "SELECT k.d FROM days k CROSS JOIN EMP e WHERE e.COMP = '200' AND e.CODE = '000241'"
    assert check_cartesian_join(sql, engine="oracle") != ""


def test_cross_join_text_inside_a_literal_is_no_longer_flagged():
    # The regex used to pre-flag before the AST loop; now it is only the
    # parse-failure fallback.
    assert check_cartesian_join("SELECT 'CROSS JOIN' AS x FROM t") == ""


def test_primary_keys_are_read_from_the_rendered_ddl():
    ddl = (
        '-- Table: ORBHRM."PYEMPMAS"\n-- Description: employees, primary key is code\n'
        'CREATE TABLE ORBHRM."PYEMPMAS" (\n'
        '    "PYCOMCDE" VARCHAR2(3) PRIMARY KEY NOT NULL  -- company,\n'
        '    "PYEMPCDE" VARCHAR2(6) PRIMARY KEY,\n'
        '    "PYEMPNAM" VARCHAR2(80)  -- name; not the PRIMARY KEY\n'
        ');\n'
    )
    assert primary_keys_from_schema_context(ddl) == {"pyempmas": {"pycomcde", "pyempcde"}}
