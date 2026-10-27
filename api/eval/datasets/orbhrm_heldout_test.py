"""
eval/datasets/orbhrm_heldout_test.py
────────────────────────────────────
A HELD-OUT test set of 35 NEW questions for ERA HR DB, written in the phrasing
a real user would actually type, with reference SQL verified by execution.

    T01 … T35

RULES THAT MAKE THIS A TEST SET RATHER THAN MORE DEV DATA
────────────────────────────────────────────────────────
1. **Never tune on it.** No rule, example, binding or prompt change may be
   written in response to a failure here. If something fails, it is reported,
   not fixed — fixing it spends the set.
2. **Every access is logged.** `eval/splits.jsonl` carries a `used_in` list per
   case; each run that touches a case appends its run id. A case with more than
   one entry has been measured twice and its second number is suspect.
3. **The file is hashed.** `splits.jsonl` records the sha256 of this module, so
   a silent edit is detectable.
4. These questions are NOT in `orbhrm_golden.py`. They were written against the
   live schema for this purpose, not transcribed from the existing suite, so
   nothing here can leak into few-shot or known-failure curation.

WHY THE PHRASING LOOKS CASUAL
─────────────────────────────
The golden suite is written in analyst language ("For each employee category,
what is the total number of …"). Real chat traffic is shorter, vaguer and
often omits the period, the company scope and the status filter — which is
exactly where this pipeline's business rules have to do work. Questions here
deliberately keep that register: "How many people work here right now?" rather
than "Return the count of PYEMPMAS rows where PYSTATUS = 'ST001'".

Consequence to keep in mind when reading results: several of these are
legitimately ambiguous to a human too. Those carry `ambiguous: True` and a note
saying what the reference chose. An ambiguous case that fails is reported as
ambiguous, never silently regraded.

REFERENCE SQL CONVENTIONS (from the curated ORBHRM dialect)
───────────────────────────────────────────────────────────
* Employee scope is `PYEMPMAS.PYCOMCDE = '200'`.
* "Current / active staff" is `PYSTATUS = 'ST001'` (164 rows) — the owner's
  ruling of 2026-10-22, not the wider `PYDOPPRO = 'Y'` reading (166).
* Lookup joins are `PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = <column>` with
  `PYCODMAS.PYCOMCDE = '999'`, except `PYEMPSEX`, which is a bare `SX` code.
* Leave APPLICATIONS are dated by `PYAPPDTE`; leave TAKEN by `PYFRMDTE`.
  `PYAPRDTE` is populated on 23% of rows and is never a period filter.
* "Approved" is `PYLEVSTS IN ('APR','CLO')`.
* Division on a leave row is `PYLEVDTL.PYDEPCDE` (a DV code despite the name).
"""
from __future__ import annotations

import os

TEST_DATASOURCE_ID = os.environ.get(
    "EVAL_ERAHR_DATASOURCE_ID", "162fe678-d864-4e4e-bf65-ce8fdf885782")
TEST_SCHEMA = os.environ.get("EVAL_ERAHR_SCHEMA", "ORBHRM")
TEST_TENANT = os.environ.get("EVAL_ERAHR_TENANT", "InsightX")
TEST_DATASOURCE_NAME = os.environ.get("EVAL_ERAHR_DATASOURCE_NAME", "ERA HR DB")

# domain ∈ employee | leave | attendance | absent | movement
# difficulty ∈ easy | medium | hard
HELDOUT_CASES: list[dict] = [

    # ── employee / organisation ──────────────────────────────────────────────
    dict(id="T01", domain="employee", difficulty="easy",
         question="How many people work here right now?",
         note="Tests the current-headcount default: no period, no status given.",
         golden_sql="""
SELECT COUNT(*) AS current_staff
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYSTATUS = 'ST001'"""),

    dict(id="T02", domain="employee", difficulty="easy",
         question="Give me the male/female split of our current staff.",
         note="Gender is a BARE SX code, and labels are expected, not M/F.",
         golden_sql="""
SELECT sx.PYCODDES AS gender, COUNT(*) AS staff
FROM PYEMPMAS e
JOIN PYCODMAS sx ON sx.PYCOMCDE = '999' AND sx.PYHDRCDE = 'SX'
                AND sx.PYSOFCDE = e.PYEMPSEX
WHERE e.PYCOMCDE = '200' AND e.PYSTATUS = 'ST001'
GROUP BY sx.PYCODDES
ORDER BY staff DESC"""),

    dict(id="T03", domain="employee", difficulty="medium",
         question="Which division has the most people?",
         ambiguous=True,
         note="Ambiguous: current staff vs all history. Reference uses CURRENT "
              "staff, consistent with the headcount rule for a present-tense "
              "question. Returns the single top division.",
         golden_sql="""
SELECT dv.PYCODDES AS division, COUNT(*) AS staff
FROM PYEMPMAS e
JOIN PYCODMAS dv ON dv.PYCOMCDE = '999'
                AND dv.PYHDRCDE || dv.PYSOFCDE = e.PYDIVCDE
WHERE e.PYCOMCDE = '200' AND e.PYSTATUS = 'ST001'
GROUP BY dv.PYCODDES
ORDER BY staff DESC
FETCH FIRST 1 ROWS ONLY"""),

    dict(id="T04", domain="employee", difficulty="easy",
         question="List everyone who joined in 2024.",
         note="Joiners are a historical question — no status filter.",
         golden_sql="""
SELECT PYEMPCDE, PYEMPNAM, PYJOINDT
FROM PYEMPMAS
WHERE PYCOMCDE = '200'
  AND PYJOINDT >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND PYJOINDT <  TO_DATE('2025-01-01','YYYY-MM-DD')
ORDER BY PYJOINDT, PYEMPCDE"""),

    dict(id="T05", domain="employee", difficulty="medium",
         question="How many of our staff are on contract rather than permanent?",
         note="TY domain: 001 REGULAR, 002 CONTRACT.",
         golden_sql="""
SELECT COUNT(*) AS contract_staff
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYSTATUS = 'ST001' AND PYEMPTYP = 'TY002'"""),

    dict(id="T06", domain="employee", difficulty="medium",
         question="Who are the executives?",
         note="CT domain: 001 EXECUTIVE. Label-to-code resolution.",
         golden_sql="""
SELECT e.PYEMPCDE, e.PYEMPNAM
FROM PYEMPMAS e
JOIN PYCODMAS ct ON ct.PYCOMCDE = '999'
                AND ct.PYHDRCDE || ct.PYSOFCDE = e.PYCATCDE
WHERE e.PYCOMCDE = '200' AND e.PYSTATUS = 'ST001'
  AND UPPER(ct.PYCODDES) LIKE '%EXECUTIVE%'
ORDER BY e.PYEMPCDE"""),

    dict(id="T07", domain="employee", difficulty="easy",
         question="How many people have left the company?",
         note="ST004 RESIGNED = 336. Deliberately excludes TERMINATED, which a "
              "human might or might not include; see ambiguous flag.",
         ambiguous=True,
         golden_sql="""
SELECT COUNT(*) AS resigned
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYSTATUS = 'ST004'"""),

    dict(id="T08", domain="employee", difficulty="medium",
         question="What grades do we have, and how many people in each?",
         golden_sql="""
SELECT gr.PYCODDES AS grade, COUNT(*) AS staff
FROM PYEMPMAS e
JOIN PYCODMAS gr ON gr.PYCOMCDE = '999'
                AND gr.PYHDRCDE || gr.PYSOFCDE = e.PYGRDCDE
WHERE e.PYCOMCDE = '200' AND e.PYSTATUS = 'ST001'
GROUP BY gr.PYCODDES
ORDER BY staff DESC, grade"""),

    # ── leave ────────────────────────────────────────────────────────────────
    dict(id="T09", domain="leave", difficulty="medium",
         question="How many leave applications were cancelled in 2023?",
         note="CAN is cancellation, which the dialect warns is NOT rejection. "
              "Applications are dated by PYAPPDTE.",
         golden_sql="""
SELECT COUNT(*) AS cancelled_applications
FROM PYLEVDTL
WHERE PYLEVSTS = 'CAN'
  AND PYAPPDTE >= TO_DATE('2023-01-01','YYYY-MM-DD')
  AND PYAPPDTE <  TO_DATE('2024-01-01','YYYY-MM-DD')"""),

    dict(id="T10", domain="leave", difficulty="medium",
         question="What's the most common type of leave people take?",
         note="PYLEVCDE is NULL on 1,300 of 16,817 rows; the reference reports "
              "the top classified type and ignores the unclassified tail.",
         golden_sql="""
SELECT lv.PYCODDES AS leave_type, COUNT(*) AS applications
FROM PYLEVDTL d
JOIN PYCODMAS lv ON lv.PYCOMCDE = '999'
                AND lv.PYHDRCDE || lv.PYSOFCDE = d.PYLEVCDE
GROUP BY lv.PYCODDES
ORDER BY applications DESC
FETCH FIRST 1 ROWS ONLY"""),

    dict(id="T11", domain="leave", difficulty="medium",
         question="How many medical leave applications were approved in 2024?",
         note="LV003 MEDICAL LEAVE; approved is IN ('APR','CLO').",
         golden_sql="""
SELECT COUNT(*) AS approved_medical
FROM PYLEVDTL
WHERE PYLEVCDE = 'LV003'
  AND PYLEVSTS IN ('APR','CLO')
  AND PYAPPDTE >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND PYAPPDTE <  TO_DATE('2025-01-01','YYYY-MM-DD')"""),

    dict(id="T12", domain="leave", difficulty="hard",
         question="Show me annual leave taken per division last year.",
         note="'Taken' -> PYFRMDTE, not PYAPPDTE. Division on a leave row is "
              "PYDEPCDE (a DV code). 'Last year' resolved to 2024.",
         golden_sql="""
SELECT dv.PYCODDES AS division, COUNT(*) AS annual_leave_rows
FROM PYLEVDTL d
JOIN PYCODMAS dv ON dv.PYCOMCDE = '999'
                AND dv.PYHDRCDE || dv.PYSOFCDE = d.PYDEPCDE
WHERE d.PYLEVCDE = 'LV001'
  AND d.PYLEVSTS IN ('APR','CLO')
  AND d.PYFRMDTE >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND d.PYFRMDTE <  TO_DATE('2025-01-01','YYYY-MM-DD')
GROUP BY dv.PYCODDES
ORDER BY annual_leave_rows DESC, division"""),

    dict(id="T13", domain="leave", difficulty="medium",
         question="Did anyone apply for maternity leave in 2023?",
         note="Label-matched rather than code-guessed; maternity is LV006/LV007.",
         golden_sql="""
SELECT lv.PYCODDES AS leave_type, COUNT(*) AS applications
FROM PYLEVDTL d
JOIN PYCODMAS lv ON lv.PYCOMCDE = '999'
                AND lv.PYHDRCDE || lv.PYSOFCDE = d.PYLEVCDE
WHERE UPPER(lv.PYCODDES) LIKE '%MATERNITY%'
  AND d.PYAPPDTE >= TO_DATE('2023-01-01','YYYY-MM-DD')
  AND d.PYAPPDTE <  TO_DATE('2024-01-01','YYYY-MM-DD')
GROUP BY lv.PYCODDES
ORDER BY leave_type"""),

    dict(id="T14", domain="leave", difficulty="hard",
         question="How many casual leave applications did we approve in 2024?",
         note="Casual leave is LV013 per the curated LV domain.",
         golden_sql="""
SELECT COUNT(*) AS approved_casual
FROM PYLEVDTL d
JOIN PYCODMAS lv ON lv.PYCOMCDE = '999'
                AND lv.PYHDRCDE || lv.PYSOFCDE = d.PYLEVCDE
WHERE UPPER(lv.PYCODDES) LIKE '%CASUAL%'
  AND d.PYLEVSTS IN ('APR','CLO')
  AND d.PYAPPDTE >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND d.PYAPPDTE <  TO_DATE('2025-01-01','YYYY-MM-DD')"""),

    dict(id="T15", domain="leave", difficulty="medium",
         question="Which employees have leave applications still waiting for approval?",
         note="RAS = raised/submitted, the only pending state.",
         golden_sql="""
SELECT DISTINCT d.PYEMPCDE, e.PYEMPNAM
FROM PYLEVDTL d
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = d.PYEMPCDE
WHERE d.PYLEVSTS = 'RAS'
ORDER BY d.PYEMPCDE"""),

    dict(id="T16", domain="leave", difficulty="easy",
         question="What is the yearly entitlement for each type of leave?",
         note="DELIBERATE TRAP, mirroring a known dev failure: the entitlement "
              "is PYYRLORG. PYYRLATN is an annual cap carrying 999/365 "
              "sentinels and is the wrong column.",
         golden_sql="""
SELECT PYCODDES AS leave_type, PYYRLORG AS yearly_entitlement_days
FROM PYCODMAS
WHERE PYHDRCDE = 'LV' AND PYCOMCDE = '999'
ORDER BY PYSOFCDE"""),

    dict(id="T17", domain="leave", difficulty="medium",
         question="How many people took leave in December 2024?",
         note="'Took' -> PYFRMDTE; DISTINCT employees, not applications.",
         golden_sql="""
SELECT COUNT(DISTINCT PYEMPCDE) AS employees_on_leave
FROM PYLEVDTL
WHERE PYLEVSTS IN ('APR','CLO')
  AND PYFRMDTE >= TO_DATE('2024-12-01','YYYY-MM-DD')
  AND PYFRMDTE <  TO_DATE('2025-01-01','YYYY-MM-DD')"""),

    # ── attendance / late / absent ───────────────────────────────────────────
    dict(id="T18", domain="attendance", difficulty="easy",
         question="How many public holidays did we have in 2024?",
         golden_sql="""
SELECT COUNT(DISTINCT TRUNC(PYHOLDTE)) AS holidays
FROM PYHOLTAB
WHERE PYCOMCDE = '200'
  AND PYHOLDTE >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND PYHOLDTE <  TO_DATE('2025-01-01','YYYY-MM-DD')"""),

    dict(id="T19", domain="attendance", difficulty="hard",
         question="Who was late most often in 2022? Top 5 please.",
         note="PYATNYER holds complete years only to 2022 (2023: 171 days, 2024: 60, 2025: 47 rows), so this case uses 2022 to keep the reference meaningful. PYATNYER.PYLATEFL is the stored late flag. Ties beyond rank 5 "
              "are cut by the reference, which is why this is ambiguous.",
         ambiguous=True,
         golden_sql="""
SELECT a.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS late_days
FROM PYATNYER a
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = a.PYEMPCDE
WHERE a.PYLATEFL = 1
  AND a.PYATNDTE >= TO_DATE('2022-01-01','YYYY-MM-DD')
  AND a.PYATNDTE <  TO_DATE('2023-01-01','YYYY-MM-DD')
GROUP BY a.PYEMPCDE, e.PYEMPNAM
ORDER BY late_days DESC, a.PYEMPCDE
FETCH FIRST 5 ROWS ONLY"""),

    dict(id="T20", domain="attendance", difficulty="medium",
         note="PYATNYER holds complete years only to 2022 (2023: 171 days, 2024: 60, 2025: 47 rows), so this case uses 2022 to keep the reference meaningful.",
         question="How many late arrivals were there altogether in 2022?",
         golden_sql="""
SELECT COUNT(*) AS late_arrivals
FROM PYATNYER
WHERE PYLATEFL = 1
  AND PYATNDTE >= TO_DATE('2022-01-01','YYYY-MM-DD')
  AND PYATNDTE <  TO_DATE('2023-01-01','YYYY-MM-DD')"""),

    dict(id="T21", domain="attendance", difficulty="hard",
         question="What's the average number of late arrivals per person in 2022?",
         note="PYATNYER holds complete years only to 2022 (2023: 171 days, 2024: 60, 2025: 47 rows), so this case uses 2022 to keep the reference meaningful. Average over employees who have at least one attendance row in "
              "the period, not over all 511 master rows.",
         golden_sql="""
SELECT ROUND(AVG(late_days), 2) AS avg_late_per_person
FROM (
  SELECT PYEMPCDE, SUM(CASE WHEN PYLATEFL = 1 THEN 1 ELSE 0 END) AS late_days
  FROM PYATNYER
  WHERE PYATNDTE >= TO_DATE('2022-01-01','YYYY-MM-DD')
    AND PYATNDTE <  TO_DATE('2023-01-01','YYYY-MM-DD')
  GROUP BY PYEMPCDE
)"""),

    dict(id="T22", domain="attendance", difficulty="easy",
         question="How many punch records do we have for 2024?",
         golden_sql="""
SELECT COUNT(*) AS punch_records
FROM PYACSLOG
WHERE COMPCODE = '200'
  AND LOGDTIME >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND LOGDTIME <  TO_DATE('2025-01-01','YYYY-MM-DD')"""),

    dict(id="T23", domain="attendance", difficulty="medium",
         question="What time does the SC001 shift start and finish?",
         note="PYATTSDL is period-scoped; the reference takes the row valid "
              "today's-snapshot-wise for 2024-06-30 and scopes by company.",
         golden_sql="""
SELECT PYSDLCDE, PYSTRTIM AS shift_start, PYENDTIM AS shift_end,
       PYLATTIM AS late_after
FROM PYATTSDL
WHERE PYCOMCDE = '200' AND PYSDLCDE = 'SC001'
  AND TO_DATE('2024-06-30','YYYY-MM-DD') BETWEEN PYSTRDTE AND PYENDDTE"""),

    dict(id="T24", domain="attendance", difficulty="hard",
         question="How many people had no absences at all in 2022?",
         note="PYATNYER holds complete years only to 2022 (2023: 171 days, 2024: 60, 2025: 47 rows), so this case uses 2022 to keep the reference meaningful. Counted over employees present in the attendance year, using "
              "the stored PYABSENT flag rather than a reconstructed ledger.",
         golden_sql="""
SELECT COUNT(*) AS staff_with_no_absence
FROM (
  SELECT PYEMPCDE
  FROM PYATNYER
  WHERE PYATNDTE >= TO_DATE('2022-01-01','YYYY-MM-DD')
    AND PYATNDTE <  TO_DATE('2023-01-01','YYYY-MM-DD')
  GROUP BY PYEMPCDE
  HAVING SUM(CASE WHEN PYABSENT = 1 THEN 1 ELSE 0 END) = 0
)"""),

    dict(id="T25", domain="attendance", difficulty="hard",
         question="Show me attendance by division for January 2022.",
         note="PYATNYER holds complete years only to 2022 (2023: 171 days, 2024: 60, 2025: 47 rows), so this case uses 2022 to keep the reference meaningful. PYATNYER.PYDIVCDE is the division recorded at the time and is "
              "non-null on ~71% of rows; nulls are excluded by the join.",
         golden_sql="""
SELECT dv.PYCODDES AS division,
       SUM(CASE WHEN a.PYPRESEN = 1 THEN 1 ELSE 0 END) AS present_days,
       SUM(CASE WHEN a.PYABSENT = 1 THEN 1 ELSE 0 END) AS absent_days
FROM PYATNYER a
JOIN PYCODMAS dv ON dv.PYCOMCDE = '999'
                AND dv.PYHDRCDE || dv.PYSOFCDE = a.PYDIVCDE
WHERE a.PYATNDTE >= TO_DATE('2022-01-01','YYYY-MM-DD')
  AND a.PYATNDTE <  TO_DATE('2022-02-01','YYYY-MM-DD')
GROUP BY dv.PYCODDES
ORDER BY present_days DESC, division"""),

    dict(id="T26", domain="attendance", difficulty="medium",
         question="How many distinct days did we record attendance for in 2022?",
         note="PYATNYER holds complete years only to 2022 (2023: 171 days, 2024: 60, 2025: 47 rows), so this case uses 2022 to keep the reference meaningful. PYATNYER is not one row per employee-day; DISTINCT TRUNC is the "
              "documented way to count DAYS rather than RECORDS.",
         golden_sql="""
SELECT COUNT(DISTINCT TRUNC(PYATNDTE)) AS attendance_days
FROM PYATNYER
WHERE PYATNDTE >= TO_DATE('2022-01-01','YYYY-MM-DD')
  AND PYATNDTE <  TO_DATE('2023-01-01','YYYY-MM-DD')"""),

    dict(id="T27", domain="absent", difficulty="hard",
         note="PYATNYER holds complete years only to 2022 (2023: 171 days, 2024: 60, 2025: 47 rows), so this case uses 2022 to keep the reference meaningful.",
         question="Which employees were absent more than 5 days in 2022?",
         golden_sql="""
SELECT a.PYEMPCDE, e.PYEMPNAM, SUM(CASE WHEN a.PYABSENT = 1 THEN 1 ELSE 0 END) AS absent_days
FROM PYATNYER a
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = a.PYEMPCDE
WHERE a.PYATNDTE >= TO_DATE('2022-01-01','YYYY-MM-DD')
  AND a.PYATNDTE <  TO_DATE('2023-01-01','YYYY-MM-DD')
GROUP BY a.PYEMPCDE, e.PYEMPNAM
HAVING SUM(CASE WHEN a.PYABSENT = 1 THEN 1 ELSE 0 END) > 5
ORDER BY absent_days DESC, a.PYEMPCDE"""),

    dict(id="T28", domain="absent", difficulty="medium",
         question="How many absence applications were approved in 2024?",
         note="ABSENT_APPROVAL_APPLICATION.APPLY_STATUS; the reference reports "
              "the status breakdown so a wrong status mapping is visible.",
         golden_sql="""
SELECT APPLY_STATUS, COUNT(*) AS applications
FROM ABSENT_APPROVAL_APPLICATION
WHERE COMPANY_CODE = '200'
  AND ABSENT_FROM >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND ABSENT_FROM <  TO_DATE('2025-01-01','YYYY-MM-DD')
GROUP BY APPLY_STATUS
ORDER BY applications DESC"""),

    dict(id="T29", domain="absent", difficulty="medium",
         question="How many absence applications are still pending?",
         ambiguous=True,
         note="Ambiguous: 'pending' is not a documented APPLY_STATUS value. "
              "The reference returns the full status breakdown so the grader "
              "can see which value the model treated as pending.",
         golden_sql="""
SELECT APPLY_STATUS, COUNT(*) AS applications
FROM ABSENT_APPROVAL_APPLICATION
WHERE COMPANY_CODE = '200'
GROUP BY APPLY_STATUS
ORDER BY applications DESC"""),

    dict(id="T30", domain="absent", difficulty="hard",
         question="Who had the most absence applications in 2024?",
         golden_sql="""
SELECT x.EMPLOYEE_CODE, e.PYEMPNAM, COUNT(*) AS applications
FROM ABSENT_APPROVAL_APPLICATION x
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = x.EMPLOYEE_CODE
WHERE x.COMPANY_CODE = '200'
  AND x.ABSENT_FROM >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND x.ABSENT_FROM <  TO_DATE('2025-01-01','YYYY-MM-DD')
GROUP BY x.EMPLOYEE_CODE, e.PYEMPNAM
ORDER BY applications DESC, x.EMPLOYEE_CODE
FETCH FIRST 5 ROWS ONLY"""),

    # ── out-of-station / movement ────────────────────────────────────────────
    dict(id="T31", domain="movement", difficulty="medium",
         question="How many out-of-station movements were recorded in 2024?",
         note="PYMOVDTL is the movement register, dated by PYOUTTIM.",
         golden_sql="""
SELECT COUNT(*) AS movements
FROM PYMOVDTL
WHERE PYCOMCDE = '200'
  AND PYOUTTIM >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND PYOUTTIM <  TO_DATE('2025-01-01','YYYY-MM-DD')"""),

    dict(id="T32", domain="movement", difficulty="hard",
         question="Who went out of station most often in 2024?",
         golden_sql="""
SELECT m.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS movements
FROM PYMOVDTL m
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = m.PYEMPCDE
WHERE m.PYCOMCDE = '200'
  AND m.PYOUTTIM >= TO_DATE('2024-01-01','YYYY-MM-DD')
  AND m.PYOUTTIM <  TO_DATE('2025-01-01','YYYY-MM-DD')
GROUP BY m.PYEMPCDE, e.PYEMPNAM
ORDER BY movements DESC, m.PYEMPCDE
FETCH FIRST 5 ROWS ONLY"""),

    # ── designation / department ─────────────────────────────────────────────
    dict(id="T33", domain="employee", difficulty="medium",
         question="What's our headcount by designation?",
         golden_sql="""
SELECT dg.PYCODDES AS designation, COUNT(*) AS staff
FROM PYEMPMAS e
JOIN PYCODMAS dg ON dg.PYCOMCDE = '999'
                AND dg.PYHDRCDE || dg.PYSOFCDE = e.PYDESCDE
WHERE e.PYCOMCDE = '200' AND e.PYSTATUS = 'ST001'
GROUP BY dg.PYCODDES
ORDER BY staff DESC, designation"""),

    dict(id="T34", domain="employee", difficulty="medium",
         question="How many different designations are actually in use?",
         note="Distinct designations held by CURRENT staff, not the 792 defined "
              "in the DG domain.",
         golden_sql="""
SELECT COUNT(DISTINCT PYDESCDE) AS designations_in_use
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYSTATUS = 'ST001' AND PYDESCDE IS NOT NULL"""),

    dict(id="T35", domain="employee", difficulty="hard",
         question="Which divisions have fewer than 5 people?",
         golden_sql="""
SELECT dv.PYCODDES AS division, COUNT(*) AS staff
FROM PYEMPMAS e
JOIN PYCODMAS dv ON dv.PYCOMCDE = '999'
                AND dv.PYHDRCDE || dv.PYSOFCDE = e.PYDIVCDE
WHERE e.PYCOMCDE = '200' AND e.PYSTATUS = 'ST001'
GROUP BY dv.PYCODDES
HAVING COUNT(*) < 5
ORDER BY staff, division"""),
]

for _c in HELDOUT_CASES:
    _c["golden_sql"] = _c["golden_sql"].strip()
    _c.setdefault("ambiguous", False)
    _c.setdefault("note", "")
    _c.setdefault("tags", [])

assert len({c["id"] for c in HELDOUT_CASES}) == len(HELDOUT_CASES), "duplicate test id"
assert all(c["domain"] in {"employee", "leave", "attendance", "absent", "movement"}
           for c in HELDOUT_CASES)
assert all(c["difficulty"] in {"easy", "medium", "hard"} for c in HELDOUT_CASES)


def cases_for(*, only_ids: set[str] | None = None) -> list[dict]:
    out = HELDOUT_CASES
    if only_ids:
        out = [c for c in out if c["id"] in only_ids]
    return list(out)
