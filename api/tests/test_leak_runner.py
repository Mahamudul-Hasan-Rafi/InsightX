"""
tests/test_leak_runner.py
──────────────────────────
Scoring in eval/leak_runner.py — pure, no model, no database.
"""
from __future__ import annotations

from eval.leak_runner import literals_in_filters, score_turn, summarise

D01 = {"id": "D01", "group": "must_drop", "must_not_carry": ["000041"], "must_carry": []}
K01 = {"id": "K01", "group": "must_keep", "must_not_carry": [], "must_carry": ["2023"]}


def test_leak_detected():
    sql = ("SELECT PYSTATUS, COUNT(*) FROM ORBHRM.PYEMPMAS "
           "WHERE PYEMPCDE = '000041' GROUP BY PYSTATUS")
    assert score_turn(D01, route="sql_query", sql=sql, error="")["outcome"] == "leak"


def test_clean_population_query_passes():
    sql = "SELECT PYSTATUS, COUNT(*) FROM ORBHRM.PYEMPMAS GROUP BY PYSTATUS"
    assert score_turn(D01, route="sql_query", sql=sql, error="")["outcome"] == "pass"


def test_year_kept_in_any_spelling():
    for where in ("PYATNDTE >= DATE '2023-06-01' AND PYATNDTE < DATE '2023-07-01'",
                  "EXTRACT(YEAR FROM PYATNDTE) = 2023 AND EXTRACT(MONTH FROM PYATNDTE) = 6",
                  "PYATNDTE BETWEEN TO_DATE('01-06-2023','DD-MM-YYYY') AND TO_DATE('30-06-2023','DD-MM-YYYY')"):
        sql = f"SELECT COUNT(*) FROM ORBHRM.PYATNYER WHERE PYLATEFL = 1 AND {where}"
        assert score_turn(K01, route="sql_query", sql=sql, error="")["outcome"] == "pass", where


def test_year_lost():
    sql = "SELECT COUNT(*) FROM ORBHRM.PYATNYER WHERE PYLATEFL = 1 AND EXTRACT(MONTH FROM PYATNDTE) = 6"
    out = score_turn(K01, route="sql_query", sql=sql, error="")
    assert out["outcome"] == "lost" and out["lost"] == ["2023"]


def test_non_sql_route_is_its_own_outcome():
    assert score_turn(K01, route="clarification_required", sql="", error="")["outcome"] == "no_sql"


def test_execution_error_is_its_own_outcome():
    assert score_turn(K01, route="sql_query", sql="SELECT 1 FROM DUAL", error="ORA-00904")["outcome"] == "sql_error"


def test_literals_ignore_select_list():
    # A value in the SELECT list is not a filter and must not count as carried.
    lits = literals_in_filters("SELECT '000041' AS X, COUNT(*) FROM T WHERE A = 1")
    assert lits == {"1"}


def test_summary_counts():
    recs = [
        {"id": "D01", "group": "must_drop", "outcome": "leak", "leaked": ["000041"], "lost": []},
        {"id": "K01", "group": "must_keep", "outcome": "pass", "leaked": [], "lost": []},
        {"id": "K01", "group": "must_keep", "outcome": "lost", "leaked": [], "lost": ["2023"]},
    ]
    s = summarise(recs)
    assert s["leak_trials"] == 1 and s["lost_trials"] == 1
    assert s["leaked_cases"] == ["D01"] and s["lost_cases"] == ["K01"]
