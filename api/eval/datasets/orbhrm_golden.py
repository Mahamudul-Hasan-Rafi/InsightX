"""
eval/datasets/orbhrm_golden.py
───────────────────────────────
The ORBHRM golden set — 20 (question, verified SQL) pairs against the legacy
Oracle HR schema.

WHY THIS EXISTS
───────────────
Every retrieval measurement in this project has been taken on ORBHRM, while
the only correctness gate was on EKYC. That is backwards: the hybrid retrieval
work, the heading vector, the topic-aware follow-up fix and the whole
column-pruning design are all justified by ORBHRM numbers that no end-to-end
gate could confirm or refute.

ORBHRM is also the harder and more representative schema. EKYC has readable
camelCase identifiers ("applicant", "districtName"); ORBHRM has 8-character
Oracle codes (PYEMPCDE, PYGRDCD1, PYDIVCDE) where the disambiguating signal
lives entirely in the annotator's prose. If NL-to-SQL works here it works
anywhere in this product.

HOW THESE WERE PRODUCED — no SQL below was written from memory
──────────────────────────────────────────────────────────────
Every statement was EXECUTED against the live ORBHRM datasource through the
pipeline's own executor (so Oracle quoting and transpilation match production
exactly), and every one returned a non-empty result. The counts recorded in
the comments are what the database actually returned.

Four of them independently reproduce facts verified earlier by hand against
Oracle directly, which is the closest thing to an external check available:

    511 employees in PYEMPMAS          (matches the table's own annotation)
    3 holidays in March 2023
    6 holidays in April 2023
    563 late arrivals in May 2023

THE JOIN THAT MAKES THIS SCHEMA HARD
────────────────────────────────────
PYCODMAS is a DISCRIMINATED lookup: one table holding every code domain, keyed
by (PYHDRCDE, PYSOFCDE), with the human-readable label in PYCODDES. The
foreign key is the CONCATENATION:

    PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE  =  PYEMPMAS.PYDIVCDE

Measured: a naive `PYSOFCDE = PYDIVCDE` join matches ZERO rows, while the
concatenated form matches all 79 distinct division codes and all 70 distinct
designation codes. `table_relationships` stores one column per side and cannot
express this — which is exactly what `table_relationships.join_rule` (the
0014_orbhrm_value_grounding revision on the sibling branch) was added for.

Any case tagged `composite-join` is therefore testing whether the model was
given, and used, that rule. A model that emits `PYSOFCDE = PYDIVCDE` returns
an empty result rather than an error, so these cases fail SILENTLY — which is
precisely the failure mode worth gating on.

TWO TRAPS THIS SCHEMA SETS
──────────────────────────
  * PYATNYER.PYJOINDT is populated for only 8.6% of rows; PYEMPMAS.PYJOINDT
    is 100% populated. A join-date filter MUST read the master, not the
    attendance table. H11 exists to catch that.
  * PYLATDTL looks like the late-arrival table by name but its own annotation
    says it is "NOT the general source for late-arrival counts" — PYATNYER
    .PYLATEFL is. H05/H07/H14 exist to catch that.

Flags PYPRESEN / PYLATEFL / PYABSENT / PYEARLEX are 0/1 NUMBER, not 'Y'/'N'.
PYATNYER spans 2015-01-01 .. 2025-02-16 (352,868 rows).

Each case:
  id             — stable identifier, used by --case and in scorecards
  question       — the natural-language input given to the pipeline
  golden_sql     — verified-correct SQL, executed to produce expected results
  category       — simple | join | nested | analytical
  baseline_grade — NA throughout: unlike EKYC there is no prior human-graded
                   run for this schema, and inventing one would put a number
                   in the scorecard that nothing measured.
  tags           — free-form; `known-failure` and `near-dup-fewshot` are
                   consumed by the runner (tuning-split exclusion).
"""

from __future__ import annotations

# The ORBHRM datasource. The id is recorded for provenance only — the runner
# resolves the datasource BY NAME, because this project has already had a gate
# silently disarmed by a datasource being deleted and re-registered under a new
# uuid (see _resolve_ekyc_datasource_id in eval/runner.py).
ORBHRM_DATASOURCE_NAME = "HR Database"
ORBHRM_DATASOURCE_ID   = "4a969ece-60be-44fd-a011-3d388d3dabc5"
ORBHRM_SCHEMA          = "ORBHRM"
ORBHRM_TENANT          = "InsightX"


GOLDEN_CASES: list[dict] = [
    # ── simple ───────────────────────────────────────────────────────────────
    {
        "id": "H01",
        "question": "How many employees are there in the employee master?",
        "golden_sql": "SELECT COUNT(*) AS EMPLOYEE_COUNT FROM ORBHRM.PYEMPMAS",
        "category": "simple",
        "baseline_grade": "NA",
        # Returns 511. This is the case migration 026 was written for: the
        # whole-document vector ranked PYEMPMAS 24th of 29 because its own
        # description was diluted by 8,152 chars of column prose.
        "tags": ["count", "retrieval-canary"],
    },
    {
        "id": "H02",
        "question": "How many holidays were there in March 2023?",
        "golden_sql": "SELECT COUNT(*) AS HOLIDAY_COUNT FROM ORBHRM.PYHOLTAB WHERE PYHOLDTE >= DATE '2023-03-01' AND PYHOLDTE < DATE '2023-04-01'",
        "category": "simple",
        "baseline_grade": "NA",
        # Returns 3. Verified independently against Oracle by hand.
        "tags": ["count", "date-filter"],
    },
    {
        "id": "H03",
        "question": "How many days was employee 000323 present in May 2023?",
        "golden_sql": "SELECT COUNT(*) AS PRESENT_DAYS FROM ORBHRM.PYATNYER WHERE PYEMPCDE = '000323' AND PYPRESEN = 1 AND PYATNDTE >= DATE '2023-05-01' AND PYATNDTE < DATE '2023-06-01'",
        "category": "simple",
        "baseline_grade": "NA",
        # Returns 16. PYPRESEN is 0/1 NUMBER, not a 'Y'/'N' flag.
        "tags": ["count", "date-filter", "flag-column"],
    },
    {
        "id": "H04",
        "question": "How many employees joined in 2023?",
        "golden_sql": "SELECT COUNT(*) AS JOINED_2023 FROM ORBHRM.PYEMPMAS WHERE PYJOINDT >= DATE '2023-01-01' AND PYJOINDT < DATE '2024-01-01'",
        "category": "simple",
        "baseline_grade": "NA",
        # Returns 38. Must read PYEMPMAS.PYJOINDT (100% populated), never
        # PYATNYER.PYJOINDT (8.6% populated) — see the module docstring.
        "tags": ["count", "date-filter", "sparse-column-trap"],
    },
    {
        "id": "H05",
        "question": "How many late arrivals were recorded in May 2023?",
        "golden_sql": "SELECT COUNT(*) AS LATE_ARRIVALS FROM ORBHRM.PYATNYER WHERE PYLATEFL = 1 AND PYATNDTE >= DATE '2023-05-01' AND PYATNDTE < DATE '2023-06-01'",
        "category": "simple",
        "baseline_grade": "NA",
        # Returns 563. Verified independently against Oracle by hand.
        # PYLATDTL is the decoy table here — see the module docstring.
        "tags": ["count", "date-filter", "decoy-table"],
    },
    {
        "id": "H16",
        "question": "How many different leave types are there?",
        "golden_sql": "SELECT COUNT(DISTINCT PYLEVTYP) AS LEAVE_TYPES FROM ORBHRM.PYLEVAPR",
        "category": "simple",
        "baseline_grade": "NA",
        # Returns 18.
        "tags": ["count", "distinct"],
    },
    {
        "id": "H18",
        "question": "How many holidays were there in April 2023?",
        "golden_sql": "SELECT COUNT(*) AS HOLIDAY_COUNT FROM ORBHRM.PYHOLTAB WHERE PYHOLDTE >= DATE '2023-04-01' AND PYHOLDTE < DATE '2023-05-01'",
        "category": "simple",
        "baseline_grade": "NA",
        # Returns 6. Deliberately near-identical to H02: this pair is the
        # follow-up canary ("and in April?"), the exact shape that measured
        # PYHOLTAB at rank 22 when retrieval saw only the fragment.
        "tags": ["count", "date-filter", "followup-canary"],
    },

    # ── join ─────────────────────────────────────────────────────────────────
    {
        "id": "H06",
        "question": "List each division name with the number of employees.",
        "golden_sql": "SELECT c.PYCODDES AS DIVISION_NAME, COUNT(*) AS EMPLOYEE_COUNT FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = e.PYDIVCDE GROUP BY c.PYCODDES ORDER BY EMPLOYEE_COUNT DESC",
        "category": "join",
        "baseline_grade": "NA",
        # Top row: DOTNET DEV. PLATFORMS | 23, and 78 rows.
        #
        # NOTE, and it applies to H13 and H19 too: PYEMPMAS holds 79 distinct
        # division CODES which resolve to 78 distinct NAMES — two codes share a
        # label. Grouping by name (78) and grouping by code (79) are both
        # defensible readings of "each division name"; the golden groups by
        # name because that is what the question selects. A model that groups
        # by code returns 79 rows and fails on the count, which would be a
        # false negative rather than a real error.
        "tags": ["composite-join", "group-by", "name-not-code"],
    },
    {
        "id": "H07",
        "question": "Show late arrivals by division name for May 2023.",
        "golden_sql": "SELECT c.PYCODDES AS DIVISION_NAME, COUNT(*) AS LATE_ARRIVALS FROM ORBHRM.PYATNYER a JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = a.PYDIVCDE WHERE a.PYLATEFL = 1 AND a.PYATNDTE >= DATE '2023-05-01' AND a.PYATNDTE < DATE '2023-06-01' GROUP BY c.PYCODDES ORDER BY LATE_ARRIVALS DESC",
        "category": "join",
        "baseline_grade": "NA",
        # Top row: FINTECH | 52. PYATNYER carries BOTH PYDIVCDE and PYGRDCD1,
        # and both join to PYCODMAS on the same key — so "by division" versus
        # "by grade" is decided ONLY by the column description. Picking the
        # wrong one returns a populated, plausible, wrong answer.
        "tags": ["composite-join", "date-filter", "ambiguous-fk", "name-not-code"],
    },
    {
        "id": "H08",
        "question": "List all employees with their designation.",
        "golden_sql": "SELECT e.PYEMPNAM AS EMPLOYEE_NAME, c.PYCODDES AS DESIGNATION FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = e.PYDESCDE ORDER BY e.PYEMPNAM",
        "category": "join",
        "baseline_grade": "NA",
        # First row: Aleya Khatun | ASSTT. PROGRAMMER. 70 designations resolve.
        "tags": ["composite-join", "name-not-code"],
    },
    {
        "id": "H09",
        "question": "Which designation had the most absences in 2023? Show the designation name.",
        "golden_sql": "SELECT c.PYCODDES AS DESIGNATION, COUNT(*) AS ABSENCE_DAYS FROM ORBHRM.PYATNYER a JOIN ORBHRM.PYEMPMAS e ON e.PYEMPCDE = a.PYEMPCDE JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = e.PYDESCDE WHERE a.PYABSENT = 1 AND a.PYATNDTE >= DATE '2023-01-01' AND a.PYATNDTE < DATE '2024-01-01' GROUP BY c.PYCODDES HAVING COUNT(*) = (SELECT MAX(CNT) FROM (SELECT COUNT(*) AS CNT FROM ORBHRM.PYATNYER a2 JOIN ORBHRM.PYEMPMAS e2 ON e2.PYEMPCDE = a2.PYEMPCDE JOIN ORBHRM.PYCODMAS c2 ON c2.PYHDRCDE || c2.PYSOFCDE = e2.PYDESCDE WHERE a2.PYABSENT = 1 AND a2.PYATNDTE >= DATE '2023-01-01' AND a2.PYATNDTE < DATE '2024-01-01' GROUP BY c2.PYCODDES))",
        "category": "join",
        "baseline_grade": "NA",
        # Returns exactly one row: CONSULTANT | 66.
        #
        # CORRECTED ON AUDIT. This first shipped as ORDER BY ... DESC returning
        # all 22 designations, which does not answer "which designation had THE
        # MOST" — and contradicted H12, the identical question shape for
        # employees, which correctly returns one row. A model answering
        # correctly with a single row would have been failed by the golden.
        # Three-table join; the designation lives on the master, not on the
        # attendance row.
        "tags": ["composite-join", "three-table", "name-not-code"],
    },
    {
        "id": "H17",
        "question": "Show the number of leave applications by division name for April 2023.",
        "golden_sql": "SELECT c.PYCODDES AS DIVISION_NAME, COUNT(*) AS LEAVE_APPLICATIONS FROM ORBHRM.PYLEVAPR l JOIN ORBHRM.PYEMPMAS e ON e.PYEMPCDE = l.PYEMPCDE JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = e.PYDIVCDE WHERE l.PYAPPDTE >= DATE '2023-04-01' AND l.PYAPPDTE < DATE '2023-05-01' GROUP BY c.PYCODDES ORDER BY LEAVE_APPLICATIONS DESC",
        "category": "join",
        "baseline_grade": "NA",
        # Top row: DOTNET DEV. PLATFORMS | 17. PYLEVAPR has several date
        # columns (PYAPPDTE / PYFRMDTE / PYENDDTE / PYSTRDTE / PYCLSDTE);
        # "applications in April" is the APPLICATION date.
        "tags": ["composite-join", "three-table", "ambiguous-date-column"],
    },

    # ── nested ───────────────────────────────────────────────────────────────
    {
        "id": "H10",
        "question": "How many employees in the employee master have no attendance records at all in 2023?",
        "golden_sql": "SELECT COUNT(*) AS EMPLOYEES_WITHOUT_ATTENDANCE FROM ORBHRM.PYEMPMAS e WHERE NOT EXISTS (SELECT 1 FROM ORBHRM.PYATNYER a WHERE a.PYEMPCDE = e.PYEMPCDE AND a.PYATNDTE >= DATE '2023-01-01' AND a.PYATNDTE < DATE '2024-01-01')",
        "category": "nested",
        "baseline_grade": "NA",
        # Returns 346. An anti-join: an INNER JOIN cannot express it, and both
        # tables must be retrieved for the correlated subquery to be written.
        "tags": ["anti-join", "not-exists", "two-table"],
    },
    {
        "id": "H11",
        "question": "Which employees who joined in 2021 had more than 100 present days in 2023?",
        "golden_sql": "SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS PRESENT_DAYS FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYATNYER a ON a.PYEMPCDE = e.PYEMPCDE WHERE e.PYJOINDT >= DATE '2021-01-01' AND e.PYJOINDT < DATE '2022-01-01' AND a.PYPRESEN = 1 AND a.PYATNDTE >= DATE '2023-01-01' AND a.PYATNDTE < DATE '2024-01-01' GROUP BY e.PYEMPCDE, e.PYEMPNAM HAVING COUNT(*) > 100 ORDER BY PRESENT_DAYS DESC",
        "category": "nested",
        "baseline_grade": "NA",
        # First row: 000372 | SAYED HOSSAIN KHAN | 114. THE sparse-column trap:
        # the join year must come from PYEMPMAS.PYJOINDT (100% populated), not
        # PYATNYER.PYJOINDT (8.6%). Reading the wrong one returns far too few
        # rows and nothing errors. A prior run of this question answered 0
        # against a truth of 18 because PYEMPMAS never reached the model.
        "tags": ["having", "two-table", "sparse-column-trap", "retrieval-canary"],
    },
    {
        "id": "H12",
        "question": "Who had the most absences in 2023? Show the employee name.",
        "golden_sql": "SELECT e.PYEMPNAM AS EMPLOYEE_NAME, COUNT(*) AS ABSENCE_DAYS FROM ORBHRM.PYATNYER a JOIN ORBHRM.PYEMPMAS e ON e.PYEMPCDE = a.PYEMPCDE WHERE a.PYABSENT = 1 AND a.PYATNDTE >= DATE '2023-01-01' AND a.PYATNDTE < DATE '2024-01-01' GROUP BY e.PYEMPNAM HAVING COUNT(*) = (SELECT MAX(CNT) FROM (SELECT COUNT(*) AS CNT FROM ORBHRM.PYATNYER a2 WHERE a2.PYABSENT = 1 AND a2.PYATNDTE >= DATE '2023-01-01' AND a2.PYATNDTE < DATE '2024-01-01' GROUP BY a2.PYEMPCDE))",
        "category": "nested",
        "baseline_grade": "NA",
        # Returns MOHSIN KOBIR | 66. Asks for a NAME, so PYEMPMAS is required
        # even though PYATNYER carries a PYEMPNAM of its own.
        "tags": ["subquery", "two-table", "name-not-code"],
    },
    {
        "id": "H20",
        "question": "How many employees were both late and left early on the same day during 2023?",
        "golden_sql": "SELECT COUNT(*) AS EMPLOYEES FROM ORBHRM.PYEMPMAS e WHERE EXISTS (SELECT 1 FROM ORBHRM.PYATNYER a WHERE a.PYEMPCDE = e.PYEMPCDE AND a.PYLATEFL = 1 AND a.PYEARLEX = 1 AND a.PYATNDTE >= DATE '2023-01-01' AND a.PYATNDTE < DATE '2024-01-01')",
        "category": "nested",
        "baseline_grade": "NA",
        # Returns 119. "Same day" is two flags on ONE row, not a self-join.
        "tags": ["exists", "two-flag-same-row", "flag-column"],
    },

    # ── analytical ───────────────────────────────────────────────────────────
    {
        "id": "H13",
        "question": "Rank divisions by their employee count.",
        "golden_sql": "SELECT c.PYCODDES AS DIVISION_NAME, COUNT(*) AS EMPLOYEE_COUNT, RANK() OVER (ORDER BY COUNT(*) DESC) AS RNK FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = e.PYDIVCDE GROUP BY c.PYCODDES ORDER BY RNK",
        "category": "analytical",
        "baseline_grade": "NA",
        # Top row: DOTNET DEV. PLATFORMS | 23 | 1.
        "tags": ["window", "composite-join", "name-not-code"],
    },
    {
        "id": "H14",
        "question": "Show the top 3 employees by late arrivals in January 2023 with their names.",
        "golden_sql": "SELECT e.PYEMPNAM AS EMPLOYEE_NAME, COUNT(*) AS LATE_COUNT FROM ORBHRM.PYATNYER a JOIN ORBHRM.PYEMPMAS e ON e.PYEMPCDE = a.PYEMPCDE WHERE a.PYLATEFL = 1 AND a.PYATNDTE >= DATE '2023-01-01' AND a.PYATNDTE < DATE '2023-02-01' GROUP BY e.PYEMPNAM ORDER BY LATE_COUNT DESC FETCH FIRST 3 ROWS ONLY",
        "category": "analytical",
        "baseline_grade": "NA",
        # Top row: Mr. Md. Serajul Islam | 18. The row limit IS stated in the
        # question, unlike EKYC's P05/P24/P30 which had to be amended for
        # carrying limits nothing asked for.
        "tags": ["top-n", "two-table", "date-filter", "name-not-code"],
    },
    {
        "id": "H15",
        "question": "Show the monthly count of present days in 2023.",
        "golden_sql": "SELECT TO_CHAR(PYATNDTE,'YYYY-MM') AS MONTH, COUNT(*) AS PRESENT_DAYS FROM ORBHRM.PYATNYER WHERE PYPRESEN = 1 AND PYATNDTE >= DATE '2023-01-01' AND PYATNDTE < DATE '2024-01-01' GROUP BY TO_CHAR(PYATNDTE,'YYYY-MM') ORDER BY MONTH",
        "category": "analytical",
        "baseline_grade": "NA",
        # Returns SIX rows, not twelve: 2023-01 (3463) through 2023-06 (2285).
        # PYATNYER simply holds no present-day rows after 2023-06, so six IS
        # the correct answer to "in 2023" — verified directly, not assumed. It
        # is recorded here because 6/12 reads like a broken case otherwise, and
        # because a model that pads the missing months would be wrong.
        # Still a time series, so it also exercises line_chart detection.
        "tags": ["group-by-month", "time-series", "flag-column"],
    },
    {
        "id": "H19",
        "question": "What percentage of employees is in each division? Show the division name.",
        "golden_sql": "SELECT c.PYCODDES AS DIVISION_NAME, COUNT(*) AS EMPLOYEE_COUNT, ROUND(100 * RATIO_TO_REPORT(COUNT(*)) OVER (), 2) AS PCT FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = e.PYDIVCDE GROUP BY c.PYCODDES ORDER BY EMPLOYEE_COUNT DESC",
        "category": "analytical",
        "baseline_grade": "NA",
        # Top row: DOTNET DEV. PLATFORMS | 23 | 4.5.
        "tags": ["window", "ratio", "composite-join", "name-not-code"],
    },
]


def cases_for(
    *,
    category: str | None = None,
    exclude_tags: set[str] | None = None,
    only_ids: set[str] | None = None,
) -> list[dict]:
    """
    Filter helper, signature-compatible with ekyc_golden.cases_for so the
    runner can take either dataset without branching on which one it got.
    """
    out = GOLDEN_CASES
    if category:
        out = [c for c in out if c["category"] == category]
    if only_ids:
        out = [c for c in out if c["id"] in only_ids]
    if exclude_tags:
        out = [c for c in out if not (set(c["tags"]) & exclude_tags)]
    return list(out)
