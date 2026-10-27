"""
eval/datasets/orbhrm_codelookup_golden.py
──────────────────────────────────────────
Fifteen ORBHRM cases whose answer depends on resolving a BUSINESS LABEL to a
stored CODE, or on a curated business definition.

WHY A SECOND ORBHRM SET EXISTS
──────────────────────────────
The 20-case `orbhrm_golden` set contains no question that names a business
label and requires the matching code. Measured 2026-10-18: enabling the
per-datasource dialect moved that set by a net of zero cases, because the
capability it adds is not exercised by any question in it. That is a property
of the instrument, not of the feature — and it is exactly the condition under
which a real improvement is indistinguishable from no improvement.

Every case here fails SILENTLY when it fails. Resolving "sick leave" to the
wrong code, applying the concatenated join format to a bare-code column, or
reading "approved" as the wrong status all produce valid SQL that executes
cleanly and returns a wrong — usually zero — number. Nothing raises.

WHAT EACH CASE PINS DOWN
────────────────────────
  HL01  label -> code through the lookup (CT, "Officer")
  HL02  two lookups in one query, both concatenated (DG + DV)
  HL03  enumerate a code domain
  HL04  "medical leave" -> LV003, the organisation's meaning of sick leave
  HL05  "approved" -> PYLEVSTS IN ('APR','CLO')   [owner decision 2026-10-18]
  HL06  approved + a lookup join on PYLEVDTL.PYDEPCDE, which holds DV codes
        despite its name
  HL07  unqualified current headcount -> PYSTATUS = 'ST001' (164, not 511)
  HL08  the complement: resigned staff are ST004 and must NOT be filtered out
  HL09  SX is BARE-CODE. The concatenated form matches 0 of 511 rows, so a
        blanket "always concatenate" rule fails here and only here
  HL10  "contract" -> TY002 via the lookup label
  HL11  a lookup join combined with the active-employee default
  HL12  "casual leave" -> LV013, the largest leave type
  HL13  ranking over a decoded label
  HL14  cancelled is CAN, and is NOT the same as rejected (no rejected state
        exists in this column)
  HL15  a named division resolved through the lookup

EVIDENCE
────────
Every `golden_sql` below was executed against 10.11.204.76:1525/ORBHRM on
2026-10-18 in a read-only transaction; the row counts in each comment are what
it returned. Re-verify with eval/orbhrm_dialect_probe.py after any data refresh
— these are snapshot facts, not guarantees.

`baseline_grade` is NA throughout: there is no prior human-graded run for these
questions, and inventing one would put a number in the scorecard that nothing
measured.
"""

from __future__ import annotations

ORBHRM_DATASOURCE_NAME = "HR Database"
ORBHRM_DATASOURCE_ID   = "4a969ece-60be-44fd-a011-3d388d3dabc5"
ORBHRM_SCHEMA          = "ORBHRM"
ORBHRM_TENANT          = "InsightX"

_LOOKUP = ("JOIN ORBHRM.PYCODMAS {a} ON {a}.PYHDRCDE || {a}.PYSOFCDE = {col} "
           "AND {a}.PYCOMCDE = '999'")


GOLDEN_CASES: list[dict] = [
    {
        "id": "HL01",
        "question": "How many employees are in the Officer category?",
        # 479
        "golden_sql": (
            "SELECT COUNT(*) AS OFFICER_COUNT FROM ORBHRM.PYEMPMAS e "
            + _LOOKUP.format(a="c", col="e.PYCATCDE")
            + " WHERE UPPER(c.PYCODDES) = 'OFFICER'"
        ),
        "category": "join",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "label-to-code"],
    },
    {
        "id": "HL02",
        "question": "What is employee 000032's designation and division?",
        # 1 row: Executive Vice President / SOFTWARE OPERATIONS
        "golden_sql": (
            "SELECT dg.PYCODDES AS DESIGNATION, dv.PYCODDES AS DIVISION "
            "FROM ORBHRM.PYEMPMAS e "
            + _LOOKUP.format(a="dg", col="e.PYDESCDE") + " "
            + _LOOKUP.format(a="dv", col="e.PYDIVCDE")
            + " WHERE e.PYEMPCDE = '000032'"
        ),
        "category": "join",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "two-lookups"],
    },
    {
        "id": "HL03",
        "question": "List all leave types with their codes.",
        # 16 rows.
        #
        # CORRECTED 2026-10-19 after the pipeline disagreed and was right. The
        # reference originally returned the bare sub-code ('001'), but no other
        # table stores that: PYLEVDTL.PYLEVCDE holds 'LV001'. "With their
        # codes" means the code you would actually filter on, so the
        # concatenated form is the answer and the original golden was the
        # weaker reading.
        "golden_sql": (
            "SELECT PYHDRCDE || PYSOFCDE AS LEAVE_CODE, PYCODDES AS LEAVE_TYPE "
            "FROM ORBHRM.PYCODMAS WHERE PYHDRCDE='LV' AND PYCOMCDE='999' "
            "ORDER BY LEAVE_CODE"
        ),
        "category": "simple",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "domain-enumeration"],
    },
    {
        "id": "HL04",
        "question": "How many medical leave applications were there in 2024?",
        # 211. "Sick leave" in this organisation is LV003 MEDICAL LEAVE; the
        # two codes literally named SICK LEAVE (LV004/LV005) hold no rows, so a
        # text-similarity match returns zero and reads as "there were none".
        # CORRECTED 2026-10-19: 209, by APPLICATION date.
        #
        # The reference originally filtered PYFRMDTE (when the leave starts),
        # giving 211. The question asks how many APPLICATIONS there were in
        # 2024, which is a question about when they were applied for, so
        # PYAPPDTE is the right column. Both are 100% populated; they differ by
        # the two applications made in one year for leave starting in the next.
        # Dialect v6 states the convention so this is deterministic rather than
        # a coin flip.
        "golden_sql": (
            "SELECT COUNT(*) AS MEDICAL_LEAVE_APPLICATIONS FROM ORBHRM.PYLEVDTL "
            "WHERE PYLEVCDE='LV003' AND PYAPPDTE >= DATE '2024-01-01' "
            "AND PYAPPDTE < DATE '2025-01-01'"
        ),
        "category": "simple",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "org-vocabulary"],
    },
    {
        "id": "HL05",
        "question": "How many approved leave applications were there in 2022?",
        # 1585. Owner decision 2026-10-18: approved = APR + CLO.
        "golden_sql": (
            "SELECT COUNT(*) AS APPROVED_APPLICATIONS FROM ORBHRM.PYLEVDTL "
            "WHERE PYLEVSTS IN ('APR','CLO') AND PYAPPDTE >= DATE '2022-01-01' "
            "AND PYAPPDTE < DATE '2023-01-01'"
        ),
        "category": "simple",
        "baseline_grade": "NA",
        "tags": ["business-definition", "status-vocabulary"],
    },
    {
        "id": "HL06",
        "question": "Show the number of approved leave applications by division for 2022.",
        # 25 rows, FINTECH 159 highest
        "golden_sql": (
            "SELECT c.PYCODDES AS DIVISION_NAME, COUNT(*) AS APPROVED_APPLICATIONS "
            "FROM ORBHRM.PYLEVDTL d "
            + _LOOKUP.format(a="c", col="d.PYDEPCDE")
            + " WHERE d.PYLEVSTS IN ('APR','CLO') "
              "AND d.PYAPPDTE >= DATE '2022-01-01' AND d.PYAPPDTE < DATE '2023-01-01' "
              "GROUP BY c.PYCODDES ORDER BY APPROVED_APPLICATIONS DESC"
        ),
        "category": "analytical",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "business-definition", "misleading-column-name"],
    },
    {
        "id": "HL07",
        "question": "How many employees are there currently?",
        # 164 active, NOT the 511 rows in the master
        "golden_sql": "SELECT COUNT(*) AS CURRENT_HEADCOUNT FROM ORBHRM.PYEMPMAS WHERE PYSTATUS='ST001'",
        "category": "simple",
        "baseline_grade": "NA",
        "tags": ["business-definition", "headcount"],
    },
    {
        "id": "HL08",
        "question": "How many employees have resigned?",
        # 336. The complement of HL07: the active default must NOT be applied.
        "golden_sql": "SELECT COUNT(*) AS RESIGNED FROM ORBHRM.PYEMPMAS WHERE PYSTATUS='ST004'",
        "category": "simple",
        "baseline_grade": "NA",
        "tags": ["business-definition", "headcount", "default-must-not-apply"],
    },
    {
        "id": "HL09",
        "question": "Break down employees by gender.",
        # MALE 404 / FEMALE 107. SX stores the BARE code — the concatenated
        # form matches 0 of 511, so this case fails if the format rule is
        # applied as a blanket "always concatenate".
        "golden_sql": (
            "SELECT c.PYCODDES AS GENDER, COUNT(*) AS EMPLOYEE_COUNT "
            "FROM ORBHRM.PYEMPMAS e "
            "JOIN ORBHRM.PYCODMAS c ON c.PYSOFCDE = e.PYEMPSEX "
            "AND c.PYHDRCDE='SX' AND c.PYCOMCDE='999' "
            "GROUP BY c.PYCODDES ORDER BY EMPLOYEE_COUNT DESC"
        ),
        "category": "join",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "bare-code-format"],
    },
    {
        "id": "HL10",
        "question": "How many employees are on contract?",
        # 30
        "golden_sql": (
            "SELECT COUNT(*) AS CONTRACT_EMPLOYEES FROM ORBHRM.PYEMPMAS e "
            + _LOOKUP.format(a="c", col="e.PYEMPTYP")
            + " WHERE UPPER(c.PYCODDES)='CONTRACT'"
        ),
        "category": "join",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "label-to-code"],
    },
    {
        "id": "HL11",
        "question": "List designations with the number of active employees.",
        # 14 rows, Junior Executive 62 highest
        "golden_sql": (
            "SELECT c.PYCODDES AS DESIGNATION, COUNT(*) AS ACTIVE_EMPLOYEES "
            "FROM ORBHRM.PYEMPMAS e "
            + _LOOKUP.format(a="c", col="e.PYDESCDE")
            + " WHERE e.PYSTATUS='ST001' "
              "GROUP BY c.PYCODDES ORDER BY ACTIVE_EMPLOYEES DESC"
        ),
        "category": "analytical",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "headcount"],
    },
    {
        "id": "HL12",
        "question": "How many casual leave applications were taken in 2023?",
        # 1397 ("taken" = CLO alone)
        "golden_sql": (
            "SELECT COUNT(*) AS CASUAL_LEAVE FROM ORBHRM.PYLEVDTL "
            "WHERE PYLEVCDE='LV013' AND PYLEVSTS='CLO' "
            "AND PYFRMDTE >= DATE '2023-01-01' AND PYFRMDTE < DATE '2024-01-01'"
        ),
        "category": "simple",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "status-vocabulary"],
    },
    {
        "id": "HL13",
        "question": "Which division has the most employees? Show the division name.",
        # 2 rows — a genuine tie at 23
        "golden_sql": (
            "SELECT c.PYCODDES AS DIVISION_NAME, COUNT(*) AS EMPLOYEE_COUNT "
            "FROM ORBHRM.PYEMPMAS e "
            + _LOOKUP.format(a="c", col="e.PYDIVCDE")
            + " GROUP BY c.PYCODDES HAVING COUNT(*) = "
              "(SELECT MAX(N) FROM (SELECT COUNT(*) AS N FROM ORBHRM.PYEMPMAS e2 "
              "JOIN ORBHRM.PYCODMAS c2 ON c2.PYHDRCDE || c2.PYSOFCDE = e2.PYDIVCDE "
              "AND c2.PYCOMCDE='999' GROUP BY c2.PYCODDES))"
        ),
        "category": "nested",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "ranking", "tie"],
    },
    {
        "id": "HL14",
        "question": "How many leave applications were cancelled?",
        # 643. There is no rejected state; CAN is cancellation, not rejection.
        "golden_sql": "SELECT COUNT(*) AS CANCELLED FROM ORBHRM.PYLEVDTL WHERE PYLEVSTS='CAN'",
        "category": "simple",
        "baseline_grade": "NA",
        "tags": ["status-vocabulary"],
    },
    {
        "id": "HL15",
        "question": "How many employees are in the Software Operations division?",
        # 1
        "golden_sql": (
            "SELECT COUNT(*) AS EMPLOYEES FROM ORBHRM.PYEMPMAS e "
            + _LOOKUP.format(a="c", col="e.PYDIVCDE")
            + " WHERE UPPER(c.PYCODDES) = 'SOFTWARE OPERATIONS'"
        ),
        "category": "join",
        "baseline_grade": "NA",
        "tags": ["code-lookup", "named-entity"],
    },
]


def cases_for(
    *,
    category: str | None = None,
    exclude_tags: set[str] | None = None,
    only_ids: set[str] | None = None,
) -> list[dict]:
    """
    Filter helper, signature-compatible with the other golden sets so the
    runner takes any of them without branching on which one it got.
    """
    out = GOLDEN_CASES
    if category:
        out = [c for c in out if c["category"] == category]
    if only_ids:
        out = [c for c in out if c["id"] in only_ids]
    if exclude_tags:
        out = [c for c in out if not (set(c["tags"]) & exclude_tags)]
    return list(out)
