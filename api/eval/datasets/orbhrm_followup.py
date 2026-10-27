"""
eval/datasets/orbhrm_followup.py
─────────────────────────────────
Follow-up questions answered FROM THE PREVIOUS RESULT, for eval/followup_runner.py.

Each case is a controlled turn 1 (a verified golden query from orbhrm_golden.py,
or one written here) and a turn-2 follow-up about its result. The EXPECTED answer
is never hand-typed: `answer_sql` is executed against Oracle with `{T}` replaced
by the turn-1 query as a subquery, so the expected values are exactly what the
database says the follow-up's answer is over that same result.

Tags:
  computation  needs aggregation over the stored rows (max/sum/avg/count/share)
  two_level    rows are finer than the question's grain — a per-group SUM is needed
  tie          the true answer has more than one row
  limited      turn 1 used FETCH FIRST, so the stored rows are not the full set
  large        turn 1 returns more rows than the old 100-row reading budget
"""

from __future__ import annotations

from eval.datasets.orbhrm_golden import GOLDEN_CASES

_G = {c["id"]: c for c in GOLDEN_CASES}

_DIV_STATUS = (
    "SELECT c.PYCODDES AS DIVISION_NAME, e.PYSTATUS AS STATUS, COUNT(*) AS EMPLOYEE_COUNT "
    "FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = e.PYDIVCDE "
    "GROUP BY c.PYCODDES, e.PYSTATUS ORDER BY 1, 2"
)


def _turn1(gid: str) -> tuple[str, str]:
    return _G[gid]["question"], _G[gid]["golden_sql"]


FOLLOWUP_CASES: list[dict] = [
    {"id": "F01", "turn1": _turn1("H06"), "question": "Which division has the most employees?",
     "answer_sql": "SELECT DIVISION_NAME, EMPLOYEE_COUNT FROM ({T}) WHERE EMPLOYEE_COUNT = (SELECT MAX(EMPLOYEE_COUNT) FROM ({T}))",
     "tags": ["computation", "tie"]},
    {"id": "F02", "turn1": _turn1("H06"), "question": "How many divisions are there?",
     "answer_sql": "SELECT COUNT(*) FROM ({T})", "tags": ["computation"]},
    {"id": "F03", "turn1": _turn1("H06"), "question": "What is the total number of employees across all divisions?",
     "answer_sql": "SELECT SUM(EMPLOYEE_COUNT) FROM ({T})", "tags": ["computation"]},
    {"id": "F04", "turn1": _turn1("H06"), "question": "How many divisions have fewer than 3 employees?",
     "answer_sql": "SELECT COUNT(*) FROM ({T}) WHERE EMPLOYEE_COUNT < 3", "tags": ["computation"]},
    {"id": "F05", "turn1": _turn1("H06"), "question": "What percentage of all employees work in the largest division?",
     "answer_sql": "SELECT ROUND(MAX(EMPLOYEE_COUNT) * 100 / SUM(EMPLOYEE_COUNT), 2) FROM ({T})",
     "tags": ["computation"]},
    {"id": "F06", "turn1": _turn1("H07"), "question": "What was the average number of late arrivals per division?",
     "answer_sql": "SELECT ROUND(AVG(LATE_ARRIVALS), 2) FROM ({T})", "tags": ["computation"]},
    {"id": "F07", "turn1": _turn1("H07"), "question": "How many late arrivals were there in total across all divisions?",
     "answer_sql": "SELECT SUM(LATE_ARRIVALS) FROM ({T})", "tags": ["computation"]},
    {"id": "F08", "turn1": _turn1("H17"), "question": "Which division had the most leave applications?",
     "answer_sql": "SELECT DIVISION_NAME, LEAVE_APPLICATIONS FROM ({T}) WHERE LEAVE_APPLICATIONS = (SELECT MAX(LEAVE_APPLICATIONS) FROM ({T}))",
     "tags": ["computation"]},
    {"id": "F09", "turn1": _turn1("H15"), "question": "Which month had the most present days?",
     "answer_sql": "SELECT MONTH, PRESENT_DAYS FROM ({T}) WHERE PRESENT_DAYS = (SELECT MAX(PRESENT_DAYS) FROM ({T}))",
     "tags": ["computation"]},
    {"id": "F10", "turn1": _turn1("H15"), "question": "What was the average number of present days per month?",
     "answer_sql": "SELECT ROUND(AVG(PRESENT_DAYS), 2) FROM ({T})", "tags": ["computation"]},
    {"id": "F11", "turn1": _turn1("H14"), "question": "Who had the most late arrivals in January 2023?",
     # Over the FULL data, not the stored top 3 — the stored rows are limited.
     "answer_sql": ("SELECT EMPLOYEE_NAME, LATE_COUNT FROM ({T_FULL}) WHERE LATE_COUNT = "
                    "(SELECT MAX(LATE_COUNT) FROM ({T_FULL}))"),
     "t_full": _G["H14"]["golden_sql"].replace(" FETCH FIRST 3 ROWS ONLY", ""),
     "tags": ["limited"]},
    {"id": "F12", "turn1": ("Show employee counts by division and status.", _DIV_STATUS),
     "question": "Which division has the most employees?",
     "answer_sql": ("SELECT DIVISION_NAME, SUM(EMPLOYEE_COUNT) FROM ({T}) GROUP BY DIVISION_NAME HAVING SUM(EMPLOYEE_COUNT) = "
                    "(SELECT MAX(S) FROM (SELECT SUM(EMPLOYEE_COUNT) AS S FROM ({T}) GROUP BY DIVISION_NAME))"),
     "tags": ["computation", "two_level", "tie"]},
    {"id": "F13", "turn1": ("Show employee counts by division and status.", _DIV_STATUS),
     "question": "How many employees are there in total?",
     "answer_sql": "SELECT SUM(EMPLOYEE_COUNT) FROM ({T})", "tags": ["computation", "two_level"]},
    {"id": "F14", "turn1": _turn1("H08"), "question": "How many distinct designations are there?",
     "answer_sql": "SELECT COUNT(DISTINCT DESIGNATION) FROM ({T})", "tags": ["computation", "large"]},
]
