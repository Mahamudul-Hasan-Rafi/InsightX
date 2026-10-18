"""
eval/datasets/orbhrm_golden.py
──────────────────────────────
The ORBHRM golden set — transcribed from `HR-DB_NL-SQL_Test_Queries.md`
(the legacy Oracle HR schema suite), REPAIRED per Phase A3 of the ORBHRM
accuracy plan, and extended in the 2026-09-30 revision described below.

WHAT "REPAIRED" MEANS (original 2026-09-17/28 repair, unchanged)
──────────────────────────────────────────────────────────────────
The source document was not usable as a gate as written:

  * Seven cases (12, 18, 22, and the now-removed trap cases 26, 27, 29, 30)
    carried result metadata copy-pasted from case 1 ("479 rows / Zohora
    Begum"). NOTHING from the document's "rows returned / sample row" lines
    is carried over here. The expected result of every "values" case is
    produced by EXECUTING its reference SQL live (the runner does this on
    every run), and `eval.verify_golden` records a fingerprint of it in
    `orbhrm_fingerprints.json`.
  * Two cases carried the reference SQL of a DIFFERENT case (the old case 31
    held the old case 30's PYLEVPRO query; the old case 38 held the old case
    37's leave-type query), and the old case 33 repeated the old case 31's
    question over an unrelated leave-policy query. Their references
    therefore could not be verified against their questions.
  * 26 of the original runs predate relationship population. Historical
    PASS/FAIL marks are kept in `doc_grade` for reference only and never
    used for scoring.

UPDATE — 2026-09-30 document revision (THIS FILE)
───────────────────────────────────────────────────
The source document was edited again, and this file follows that edit
case-for-case:

  * Tier 4 "Traps" (the old cases 26-30, CAVEAT_EXPECTED grading) is REMOVED
    ENTIRELY. None of the five trap cases ever had a Generated SQL or CLI
    run attached — they were never actually exercised against the live
    pipeline — so they added no verified signal and are gone from both the
    document and this file. There are consequently NO `grade_kind="caveat"`
    cases left in this revision.
  * The old case 38 (a question about a DG071/pay-rule-8 compensation
    package, whose top-level reference SQL was a verbatim, wrong duplicate
    of the old case 37's leave-type query) is REMOVED ENTIRELY per explicit
    instruction — it is a genuinely broken reference, not a salvageable
    mislabel.
  * The old case 33 is KEPT: its SQL/row-counts/CLI are real and were
    actually executed (49 rows, a PYLEVSTP/PYLEVSTD approval-stage-count
    check) — only its question text was a copy-paste duplicate of the old
    case 31's question. It survives, renumbered to case 28, with its
    question text reconstructed from what the SQL actually computes (tag
    `question-reconstructed`, unchanged from the prior revision).
  * Four cases that had a completely EMPTY reference-SQL block in the
    source document (the old cases 43, 44, 48, 49 — "how many times was
    employee X late/absent," "how many employees took more than X leave,"
    "who took the most/least leave in 2023") are REMOVED as unusable
    placeholders. Their conceptual territory is now covered, with real,
    execution-verified SQL, by the new Tier 6 cases below (in particular
    cases 44, 45, 51 and 52).
  * All 42 surviving original cases are RENUMBERED to close the resulting
    gaps (H01-H25 unchanged; the old 31-39 run become H26-H33; the old
    40-52 Tier-5 cases become H34-H42). See the mapping table in this
    module's history if you need the old<->new correspondence; it is also
    recorded verbatim in the sibling markdown document's revision notes.
  * NEW Tier 6 — Attendance Engine Queries (H43-H59, 17 cases): every query
    from `Verified_SQL_Query_Reference_Standalone.sql`, the standalone
    (no-stored-procedure) reconstruction of ORBHRM's attendance engine.
    These answer the attendance/lateness/punctuality/leave/headcount/
    attrition questions Tiers 1-5 could never answer correctly, because
    they require reconstructing the same day-by-day present/absent/late
    logic the batch job uses to turn raw `PYACSLOG` punches into
    `PYATNYER`, rather than querying `PYATNYER` directly.
    IMPORTANT: these have NOT been run through the live NL2SQL pipeline —
    there is no Generated SQL/CLI section for them in the document, and
    `doc_grade` is left empty here for the same reason. What stands in for
    pipeline verification is that every one of these 17 references was
    actually EXECUTED (not just read) against a DuckDB harness loaded with
    the real ORBHRM exports, and checked cell-for-cell against a real
    attendance-report Excel file (3,300/3,300 cells matching for case 43).
    Tagged `duckdb-verified-only` + `not-pipeline-tested` so the runner (and
    any report reader) never mistakes "verified against real data" for
    "verified against the live NL2SQL pipeline" — those are different
    claims and this tag keeps them from being conflated.
  * NEW Tier 7 — Ad-Hoc HR Queries (H60-H68, 9 cases): from
    `Ad_Hoc_HR_Queries_Batch3_New_Tables.md`, covering gratuity/PF,
    training, salary hold, tax, and leave-policy-eligibility questions that
    only became answerable after a later data drop. These are written with
    BIND PARAMETERS (`:employee_name`, `:year`) exactly as the source
    document has them, not literal values — deliberately, per that
    document's own framing, so `golden_sql` here is not directly executable
    as a plain SELECT. Tagged `bind-parameterised`, which this file's
    exclusion logic (see `_case` below) treats the same way as
    `no-reference`: scored as `baseline_grade="NA"`, kept out of the
    `values`-grading denominator, but retained and readable for retrieval
    and manual review. Each case's `note` carries its own Confidence rating
    (High/Medium/Low) and caveats, transcribed verbatim from the source
    document — several are explicitly flagged there as weaker than Tiers
    1-6, most notably case 66 (tax bracket), which the source document
    itself calls "the weakest query in this entire golden set."

UPDATE — 2026-10-14 (PYACSLOG rewrite)
──────────────────────────────────────
The six references that read the deprecated `PYATNYER` (H08, H13, H17, H19,
H24, H29) now read the raw punches in `PYACSLOG`, transcribed from
`Golden_Queries_PYACSLOG_Rewrite.md` (trailing `;` dropped, like every other
case). A day is LATE when the first punch is after the `PYATTSDL` SC001
cut-off, the day is not a Friday/Saturday or a `PYHOLTAB` holiday, and there
is no attendance-exception application or `PYMOVDTL` movement; ABSENT adds "no
punch, no approved `PYLEVAPR` leave, within the employment window". Because the
gold footprint is derived from `golden_sql`, Recall@K for these cases now
measures whether the rule tables reached the context. H17's division is now
PYGRDCDE (GR) decoded to names. H19 is tagged `doesnt-apply`: the punch log
starts 2022-01-01 and the dual-shift table ends Oct-2020, so it cannot be
scored on this database. Their fingerprints are `pending` until
`python -m eval.verify_golden --suite orbhrm_dump --case H08,H13,H17,H19,H24,H29`
is re-run against the database.

UPDATE — 2026-10-18 (verified against HR's attendance Excel)
───────────────────────────────────────────────────────────
`Attendance_Queries_Verified_Against_Excel.md` checks every attendance query
against HR's Excel for every employee. It supersedes
`Golden_Queries_PYACSLOG_Rewrite.md`, which had two defects:
  * H13 — the absent count had no employment window (it counted absences from
    1 January even for people who joined later or had already left) and its
    SQL never referenced PYEMPMAS, so the derived gold footprint lacked it.
    Replaced with the file's Q13 verbatim; footprint gains PYEMPMAS. For
    000241 the answer is unchanged (33 late, 1 absent).
  * H17 — returned the DG rank as designation; the correct value is
    NVL(FUN_DESIG_NAME, DG name). Replaced with the file's Q17 verbatim.
H08, H24 and H29 return the same results under both files and keep their SQL
(their derived footprints are identical to the new file's Q8/Q24/Q29).
H69-H76 are the file's N1-N8 (question = the heading text, SQL verbatim),
tagged `source:excel_verified` and `rules_derived_from` — the query rules were
written FROM these cases, so report them separately. All ten fingerprints are
`pending`; nothing was executed. These cases must never be added to
nl_query_examples (that would leak the answers into the few-shot prompt).

Every reference SQL below is VERBATIM from the document (unqualified table
names — the runner applies `qualify_oracle_tables` exactly as the pipeline
does, for the Tier 1-5 cases that go through that pipeline). Nothing was
"fixed" to make it pass, following the same amend-the-question-not-the-golden
rule as ekyc_golden.py. The Tier 6 SQL is `WITH params AS (...)`-parameterised
CTEs lifted verbatim from the standalone attendance-engine file; the Tier 7
SQL is bind-parameterised exactly as the ad-hoc document has it.

GRADE KINDS (plan §A2)
──────────────────────
  values  — graded by executing both SQLs and comparing result sets
            (PASS / EXEC_OK_VALUES_WRONG / EXEC_FAIL). This revision has NO
            `caveat` cases (Tier 4 "Traps" is gone — see above).

GOLD FOOTPRINT (plan §A4)
─────────────────────────
Derived automatically from `golden_sql` by eval/footprint.py. Per-case
overrides — used only where an equivalent formulation legitimately uses
different objects — live in `footprint`:
  acceptable_tables  {required_table: [equivalent tables]}
  extra_required     tables the reference omits but any correct answer needs
  ignore             tables in the reference that are incidental

VERIFIED AGAINST THE LIVE DATABASE (2026-09-28, Tier 1-5 only)
───────────────────────────────────────────────────────────────
Every Tier 5 reference was executed with `python -m eval.verify_golden`.
THREE fail for the SAME reason, and it is a PIPELINE bug rather than a
defect in the reference:

    executor._transpile_to_oracle() runs sqlglot with identify=True, which
    quotes EVERY identifier. Oracle's pseudo-columns and DUAL are parsed as
    ordinary columns, so they come out quoted and invalid:
        FROM DUAL          -> FROM "DUAL"     -> ORA-00942
        CONNECT BY LEVEL   -> "LEVEL"         -> ORA-00904
        WHERE ROWNUM = 1   -> "ROWNUM"        -> ORA-00904
    (SYSDATE is already handled — read="oracle" recognises it.)

Affected: H35 (ROWNUM, "tell me about X"), H37 and H39 (DUAL + LEVEL,
working-hours/working-days calendars — renumbered from the old H41/H45/H47).
They are tagged `oracle-pseudocolumn-blocked`; the runner grades them
ERROR_GOLDEN and excludes them from the accuracy denominator, so they cannot
be mistaken for model failures. This is NOT only an eval problem: any
generated answer to "how many working days are between two dates" needs
CONNECT BY LEVEL on Oracle, so the same bug blocks that real HR question in
production — and because ORA-00942 is in `_ORA_PERMISSION_CODES`, it is
reported to the user as a missing SELECT privilege, sending an operator
after a grant that is not the problem. Tier 6/7 cases were verified via the
DuckDB harness instead, which has no such quoting bug — see above.

Tags consumed by the runner:
  excluded            never scored (reference-mismatch / no-reference /
                      doesnt-apply / open-ended / bind-parameterised)
  ambiguous           scored, but reported separately — needs clarification (Phase D)
  reference-questionable  reference executes but may not answer the question
                          as phrased; verify_golden output should be reviewed
  question-parameterised  a "employee X / DD-MM-YYYY" question filled in with
                          the reference's own literals
  question-reconstructed  the document's question text belongs to another case;
                          this one is derived from what the reference computes
  open-ended          no single correct result set exists ("tell me about X"),
                      so it is excluded from value scoring but still useful for
                      retrieval measurement (`--retrieval-only` includes it)
  oracle-pseudocolumn-blocked  the reference is valid Oracle, but the executor's
                      identify=True round-trip quotes DUAL/ROWNUM/LEVEL and
                      breaks it — expect ERROR_GOLDEN until that is fixed
  duckdb-verified-only + not-pipeline-tested  Tier 6 only: the reference was
                      executed and checked against real data via a DuckDB
                      harness, NOT against the live NL2SQL pipeline — there
                      is no Generated SQL/CLI for these yet
  bind-parameterised  Tier 7 only: golden_sql uses :named bind parameters as
                      written in the source document, not literal values —
                      not directly executable as a plain SELECT, so excluded
                      from value scoring like `no-reference`, same as the
                      source document's own framing of these as "fill in the
                      parameter," not broken queries
  confidence:*        Tier 7 only: the source document's own confidence
                      rating for that case (high / medium / low, or a
                      hyphenated combination when the rating differs between
                      the query logic and an input it depends on)
"""

from __future__ import annotations

import re

import os

# The ORBHRM datasource the suite was recorded against — taken from the run
# logs (".../nl-query/4a969ece-60be-44fd-a011-3d388d3dabc5/suggestions?schema_name=ORBHRM").
# Overridable because a re-registered datasource gets a new UUID (the EKYC
# restore incident in CLAUDE.local.md §1a is exactly that).
ORBHRM_DATASOURCE_ID = os.environ.get("EVAL_ORBHRM_DATASOURCE_ID", "4a969ece-60be-44fd-a011-3d388d3dabc5")
ORBHRM_SCHEMA        = os.environ.get("EVAL_ORBHRM_SCHEMA", "ORBHRM")
ORBHRM_TENANT        = os.environ.get("EVAL_ORBHRM_TENANT", "InsightX")
# The REGISTERED datasource name (datasources.name) — "HR Database", NOT the
# schema "ORBHRM". Used by runner.py's _resolve_datasource_id() to find the
# live id by name rather than trust ORBHRM_DATASOURCE_ID after exactly the
# re-registration-gets-a-new-UUID incident described above. A wrong override
# here is harmless: the resolver falls back to ORBHRM_DATASOURCE_ID when no
# row matches, i.e. today's existing behaviour.
ORBHRM_DATASOURCE_NAME = os.environ.get("EVAL_ORBHRM_DATASOURCE_NAME", "HR Database")

# The restored test dump is a separate evaluation target. Keep its defaults
# isolated from the real HR suite above so normal `--suite orbhrm` runs never
# silently move to the dump. The all-zero UUID is intentionally not a valid
# fallback: if the registered test-dump name cannot be resolved, evaluation
# fails closed instead of falling through to the real database.
ORBHRM_DUMP_DATASOURCE_ID = os.environ.get(
    "EVAL_ORBHRM_DUMP_DATASOURCE_ID", "00000000-0000-0000-0000-000000000000"
)
ORBHRM_DUMP_SCHEMA = os.environ.get("EVAL_ORBHRM_DUMP_SCHEMA", "orbhrm")
ORBHRM_DUMP_TENANT = os.environ.get("EVAL_ORBHRM_DUMP_TENANT", ORBHRM_TENANT)
ORBHRM_DUMP_DATASOURCE_NAME = os.environ.get(
    "EVAL_ORBHRM_DUMP_DATASOURCE_NAME", "HR Test DB Dump"
)


_BIND_RE = re.compile(r"(?<![:\w])" + ":" + r"[A-Za-z_]\w*")


def has_unbound_placeholders(sql: str) -> bool:
    """True if `sql` still carries a `:name` bind placeholder.

    String literals and `--` comments are blanked first so `'12:30'` or a
    comment mentioning `:year` is not mistaken for a bind. `::` and `:=` never
    match (the regex needs a letter right after a lone colon).
    """
    no_comments = re.sub(r"--[^\n]*", "", sql)
    no_literals = re.sub(r"'(?:[^']|'')*'", "''", no_comments)
    return bool(_BIND_RE.search(no_literals))


def _case(n: int, question: str, golden_sql: str, category: str, *,
          doc_grade: str = "", grade_kind: str = "values",
          trap_objects: list[str] | None = None, tags: list[str] | None = None,
          footprint: dict | None = None, failure_layer: str | None = None,
          note: str = "", timeout_s: int | None = None) -> dict:
    tags = list(tags or [])
    # "bind-parameterised" added in the 2026-09-30 revision: Tier 7's golden
    # SQL carries :named bind parameters exactly as the source document has
    # them, so it is not directly executable as a plain SELECT — the same
    # reason "no-reference" and "doesnt-apply" are excluded from scoring.
    # `bind-parameterised` is a property of the SQL, not a label to trust: once
    # the placeholders are replaced with literals (as the user did for the
    # "Mohammad Nazim Ullah" cases) the case is an ordinary executable
    # reference, so the tag is dropped and the case is scored again.
    if "bind-parameterised" in tags and not has_unbound_placeholders(golden_sql):
        tags.remove("bind-parameterised")
    # Attendance references expand date windows into employee-day rows before
    # aggregation. Give this experimentally complex Tier 6 group a bounded,
    # case-local Oracle evaluation budget; the product query timeout remains
    # unchanged, and ordinary golden cases retain their faster default.
    if category == "attendance - Extremely Difficult" and "duckdb-verified-only" in tags:
        timeout_s = max(timeout_s or 0, 180)
    excluded = bool({"reference-mismatch", "no-reference", "doesnt-apply",
                     "open-ended", "bind-parameterised"} & set(tags))
    if excluded and "excluded" not in tags:
        tags.append("excluded")
    return {
        "id": f"H{n:02d}",
        "question": question,
        "golden_sql": golden_sql.strip(),
        "category": category,
        # Reporting-only, like ekyc_golden's baseline_grade. The runner treats
        # "NA" as "not scored"; everything else is informational.
        "baseline_grade": "NA" if excluded else (doc_grade or "UNGRADED"),
        "doc_grade": doc_grade,
        "grade_kind": grade_kind,
        "trap_objects": list(trap_objects or []),
        "tags": tags,
        "footprint": dict(footprint or {}),
        "failure_layer": failure_layer,
        "note": note,
        # Per-case DB call timeout override (seconds) for heavy references; None
        # = the app default (nl_query_statement_timeout_seconds, 120s since
        # 2026-10-14 — it was 30s, too short for real attendance SQL).
        "timeout_s": timeout_s,
    }


GOLDEN_CASES: list[dict] = [
    # ── Tier 1 — Easy (single table) ────────────────────────────────────────

    _case(1, "List all employees currently in the Officer category.", """
SELECT PYEMPCDE, PYEMPNAM
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYCATCDE = 'CT002'
""", "easy", doc_grade="PASS", tags=["code-domain:CT"]),

    _case(2, "What is employee 000032's designation and division?", """
SELECT e.PYEMPCDE, e.PYEMPNAM,
       d.PYCODDES AS designation,
       v.PYCODDES AS division
FROM PYEMPMAS e
LEFT JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYDESCDE AND d.PYCOMCDE = '999'
LEFT JOIN PYCODMAS v ON v.PYHDRCDE || v.PYSOFCDE = e.PYDIVCDE AND v.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200' AND e.PYEMPCDE = '000032'
""", "easy", doc_grade="PASS", tags=["code-domain:DG", "code-domain:DV", "company-code-trap"]),

    _case(3, "How many employees joined the company in 2020?", """
SELECT COUNT(*) AS joiners_2020
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND EXTRACT(YEAR FROM PYJOINDT) = 2020
""", "easy", doc_grade="PASS"),

    _case(4, "List all leave types and their yearly day entitlement.", """
SELECT PYSOFCDE AS leave_code, PYCODDES AS leave_name, PYYRLORG AS annual_entitlement_days
FROM PYCODMAS
WHERE PYHDRCDE = 'LV' AND PYCOMCDE = '999'
""", "easy", doc_grade="PARTIAL", tags=["code-domain:LV"]),

    _case(5, "Show all approved out-of-station duty applications for employee 000076.", """
SELECT PYSTSTYP AS reason_code, PYDATFRM, PYDATETO, APPLICANT_REMARKS
FROM PYACSENY
WHERE PYCOMCDE = '200' AND PYEMPCDE = '000076' AND PYSTATUS = 'APR'
ORDER BY PYDATFRM
""", "easy", doc_grade="PASS"),

    _case(6, "What is the late-arrival cutoff time for the SC001 schedule as of March 2024?", """
SELECT PYSDLCDE, PYSTRTIM, PYENDTIM, PYLATTIM
FROM PYATTSDL
WHERE PYCOMCDE = '200' AND PYSDLCDE = 'SC001'
  AND TO_DATE('2024-03-15','YYYY-MM-DD') BETWEEN PYSTRDTE AND PYENDDTE
""", "easy", doc_grade="AMBIGUOUS", tags=["ambiguous"], failure_layer="genuine_ambiguity",
          note="The SC001 schedule changes mid-March 2024; 'as of March' has two valid answers."),

    _case(7, "How many payroll processing errors mention 'Attendance Not Found'?", """
SELECT COUNT(*) AS error_count
FROM PYERRLOG
WHERE PYCOMCDE = '200' AND PYREMARK = 'Attendance Not Found'
""", "easy", doc_grade="PASS"),

    # ── Tier 2 — Medium (aggregation, one or two tables) ────────────────────
    # ── Tier 2 — Medium (aggregation, one or two tables) ────────────────────
    # H08/H13/H17/H19/H24/H29 were rewritten on 2026-10-14 to read the raw
    # punches in PYACSLOG instead of the deprecated PYATNYER — see the
    # "UPDATE — 2026-10-14" section of this module's docstring.
    _case(8, "What is the total number of late arrivals recorded across all employees in 2023?", """
SELECT COUNT(*) AS total_late_arrivals
FROM (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2023
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
) p
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = p.emp_code
               AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST010') OR p.punch_day <= TRUNC(e.PYSTDATE))
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND p.punch_day BETWEEN s.PYSTRDTE AND s.PYENDDTE
WHERE p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND TO_CHAR(p.punch_day, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = p.punch_day)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = p.emp_code
                  AND p.punch_day BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = p.emp_code AND TRUNC(m.PYOUTTIM) = p.punch_day)
""", "medium", doc_grade="PASS", timeout_s=180,
          note="Rewritten 2026-10-14 from PYATNYER to the raw PYACSLOG punches with the "
               "documented late-day rules (PYATTSDL cut-off, weekend/holiday, exception and "
               "movement exclusions)."),

    _case(9, "Which employee had the most approved leave applications in 2022?", """
SELECT PYEMPCDE, COUNT(*) AS approved_leaves
FROM PYLEVAPR
WHERE PYCOMCDE = '200' AND EXTRACT(YEAR FROM PYAPPDTE) = 2022
GROUP BY PYEMPCDE
ORDER BY approved_leaves DESC
FETCH FIRST 1 ROW ONLY
""", "medium", doc_grade="PASS"),

    _case(10, "List all payroll cost components applied to employee 000010 for the payroll period closing 27/Jan/16.", """
SELECT PYTYPCDE, PYWHOURS, PYCATCDE
FROM PYCSTALL
WHERE PYCOMCDE = '200' AND PYEMPCDE = '000010'
  AND PYTRNMON = TO_DATE('2016-01-27','YYYY-MM-DD')
""", "medium", doc_grade="DOESNT_APPLY", tags=["doesnt-apply"],
          note="Marked 'Doesn't Apply' in the source document."),

    _case(11, "What is the total encashable leave balance currently held across all employees?", """
SELECT SUM(PYLEVENC) AS total_encashable_balance
FROM PYLEVMST
WHERE PYCOMCDE = '200'
""", "medium", doc_grade="PARTIAL"),

    _case(12, "How many rows in PYCSTALL have an invalid company code?", """
SELECT COUNT(*) AS anomalous_rows
FROM PYCSTALL
WHERE PYCOMCDE NOT IN ('200', '100', '001', '002', '111')
""", "medium", doc_grade="FAIL", tags=["result-metadata-fabricated"]),

    _case(13, "How many days was employee 000241 late in 2023, and how many days was he absent?", """
WITH p AS (
  SELECT '000241' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
work_days AS (
  SELECT k.d, e.PYEMPCDE AS emp, s.PYLATTIM
  FROM days k
  JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = (SELECT emp FROM p)
  JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
                 AND k.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
  WHERE k.d >= TRUNC(e.PYJOINDT)
    AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
),
punches AS (
  SELECT TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY TRUNC(LOGDTIME)
)
SELECT
  SUM(CASE WHEN pu.first_punch > w.d + TO_NUMBER(SUBSTR(w.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(w.PYLATTIM, 3, 2)) / 1440
            AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m
                            WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = w.emp AND TRUNC(m.PYOUTTIM) = w.d)
           THEN 1 ELSE 0 END) AS late_days,
  SUM(CASE WHEN pu.d IS NULL
            AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l
                            WHERE l.PYCOMCDE = '200' AND l.PYEMPCDE = w.emp
                              AND w.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
           THEN 1 ELSE 0 END) AS absent_days
FROM work_days w
LEFT JOIN punches pu ON pu.d = w.d
WHERE NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x
                  WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = w.emp
                    AND w.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
""", "medium", doc_grade="PASS", timeout_s=180,
          note="Replaced 2026-10-18 with Q13 of Attendance_Queries_Verified_Against_Excel.md (checked against HR's attendance Excel for every employee). The 2026-10-14 reference counted absences from 1 January even for people who joined later or had left (no employment window) and never referenced PYEMPMAS; for 000241 the answer is unchanged (33 late, 1 absent)."),

    _case(14, "Which employees have never been assigned a bank account number on file?", """
SELECT PYEMPCDE, PYEMPNAM
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYACCTNO IS NULL
""", "medium", doc_grade="PASS", tags=["empty-by-data"],
          note="Zero rows is the CORRECT answer: every company-200 employee has an account number "
               "(verified live). A generated query that also returns 0 rows is a pass."),

    _case(15, "What percentage of leave applications in PYLEVDTL were cancelled?", """
SELECT ROUND(100.0 * SUM(CASE WHEN PYLEVSTS = 'CAN' THEN 1 ELSE 0 END) / COUNT(*), 2) AS pct_cancelled
FROM PYLEVDTL
WHERE PYCOMCDE = '200'
""", "medium", doc_grade="PARTIAL"),

    # ── Tier 3 — Hard (multi-table joins, no declared FK) ───────────────────
    # ── Tier 3 — Hard (multi-table joins, no declared FK) ───────────────────
    _case(16, "Show the full name, current designation, and current leave balance for employee 000010.", """
SELECT e.PYEMPNAM, d.PYCODDES AS designation, m.PYLEVCDE, m.PYYRLBAL
FROM PYEMPMAS e
JOIN PYLEVMST m ON m.PYCOMCDE = e.PYCOMCDE AND m.PYEMPCDE = e.PYEMPCDE
LEFT JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYDESCDE AND d.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200' AND e.PYEMPCDE = '000010'
""", "hard", doc_grade="PASS", tags=["code-domain:DG", "company-code-trap"]),

    _case(17, "For every employee absent at least once in 2023, show their designation and division.", """
WITH days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
punch_days AS (
  SELECT DISTINCT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
),
absent_days AS (
  SELECT e.PYEMPCDE AS emp, k.d
  FROM PYEMPMAS e
  JOIN days k ON k.d >= TRUNC(e.PYJOINDT)
             AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
  WHERE e.PYCOMCDE = '200'
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
    AND NOT EXISTS (SELECT 1 FROM punch_days pd WHERE pd.emp = e.PYEMPCDE AND pd.d = k.d)
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                    AND x.EMPLOYEE_CODE = e.PYEMPCDE AND k.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
    AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l WHERE l.PYCOMCDE = '200'
                    AND l.PYEMPCDE = e.PYEMPCDE AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
)
SELECT e.PYEMPCDE, e.PYEMPNAM,
       NVL(e.FUN_DESIG_NAME, dg.PYCODDES) AS designation,
       gr.PYCODDES AS division,
       COUNT(*) AS absent_days
FROM absent_days a
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = a.emp
LEFT JOIN PYCODMAS dg ON dg.PYCOMCDE = '999' AND dg.PYHDRCDE = 'DG' AND dg.PYHDRCDE || dg.PYSOFCDE = e.PYDESCDE
LEFT JOIN PYCODMAS gr ON gr.PYCOMCDE = '999' AND gr.PYHDRCDE = 'GR' AND gr.PYHDRCDE || gr.PYSOFCDE = e.PYGRDCDE
GROUP BY e.PYEMPCDE, e.PYEMPNAM, NVL(e.FUN_DESIG_NAME, dg.PYCODDES), gr.PYCODDES
ORDER BY e.PYEMPCDE
""", "hard", doc_grade="", tags=["code-domain:DG", "code-domain:GR"], timeout_s=180,
          note="Replaced 2026-10-18 with Q17 of Attendance_Queries_Verified_Against_Excel.md. The 2026-10-14 reference returned the DG rank as designation; the correct value is NVL(FUN_DESIG_NAME, DG name). Division is PYGRDCDE (GR codes). The verified file's employment window includes ST006."),

    _case(18, "For each employee category, what is the total number of approved absence applications?", """
SELECT e.PYCATCDE, COUNT(*) AS approved_absences
FROM ABSENT_APPROVAL_APPLICATION a
JOIN PYEMPMAS e ON e.PYCOMCDE = a.COMPANY_CODE AND e.PYEMPCDE = a.EMPLOYEE_CODE
WHERE a.APPLY_STATUS = 'APR' AND a.COMPANY_CODE = '200'
GROUP BY e.PYCATCDE
""", "hard", doc_grade="FAIL", tags=["result-metadata-fabricated", "code-domain:CT"],
          failure_layer="code_value_semantics",
          note="Documented failure: joined PYHDRCDE='XL' (absence reason) instead of 'CT', "
               "never joined PYEMPMAS, passed the critic. Plan §B1 acceptance case."),

    _case(19, "For employees who were on the dual-shift schedule (SC002/SC003) during 2020, what was their average late-arrival count that year?", """
SELECT AVG(NVL(l.late_count, 0)) AS avg_late_arrivals
FROM (SELECT DISTINCT PYEMPCDE FROM PYATTSFT
      WHERE PYCOMCDE = '200' AND PYSDLCDE IN ('SC002', 'SC003') AND EXTRACT(YEAR FROM PYATTDTE) = 2020) d
LEFT JOIN (
  SELECT t.PYEMPCDE, COUNT(*) AS late_count
  FROM PYATTSFT t
  JOIN (SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
        FROM PYACSLOG
        WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2020
        GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)) p
    ON p.emp_code = t.PYEMPCDE AND p.punch_day = TRUNC(t.PYATTDTE)
  WHERE t.PYCOMCDE = '200' AND t.PYSDLCDE IN ('SC002', 'SC003')
    AND p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(t.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(t.PYLATTIM, 3, 2)) / 1440
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = p.emp_code
                    AND p.punch_day BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  GROUP BY t.PYEMPCDE
) l ON l.PYEMPCDE = d.PYEMPCDE
""", "hard", doc_grade="PASS", tags=["doesnt-apply"],
          note="NOT SCOREABLE ON THIS DATABASE (2026-10-14): PYACSLOG starts 2022-01-01 and the "
               "dual-shift table PYATTSFT ends Oct-2020, and nobody was on SC002/SC003 after 2021, "
               "so the (correct) reference has no data to count and returns 0. Kept, with the "
               "rewritten reference, for retrieval measurement only."),

    _case(20, "Which employees had a late-arrival waiver in PYACSLOG that coincides with an approved outstation-duty absence?", """
SELECT DISTINCT SUBSTR(l.EMPLCODE, 1, 6) AS employee_code, a.REASON, a.ABSENT_FROM, a.ABSENT_TO
FROM PYACSLOG l
JOIN ABSENT_APPROVAL_APPLICATION a
  ON a.COMPANY_CODE = l.COMPCODE
  AND a.EMPLOYEE_CODE = SUBSTR(l.EMPLCODE, 1, 6)
  AND TRUNC(l.LOGDTIME) BETWEEN a.ABSENT_FROM AND a.ABSENT_TO
WHERE l.LGSTATUS = 'Y'
""", "hard", doc_grade="", tags=["padded-code-join"], timeout_s=60,
          note="Returns ~2,245 rows (confirmed in Toad) - above the app's 2000-row chat cap; the evaluator uses EVAL_MAX_ROWS."),

    _case(21, "What is the total number of approved leave applications per division in 2022?", """
SELECT PYDEPCDE AS division_code, COUNT(*) AS approved_leave_records
FROM PYLEVDTL
WHERE PYCOMCDE = '200' AND PYLEVSTS = 'CLO' AND EXTRACT(YEAR FROM PYAPPDTE) = 2022
GROUP BY PYDEPCDE
""", "hard", doc_grade="", tags=["misleading-column-name"],
          note="PYLEVDTL.PYDEPCDE holds the DIVISION, not the department."),

    _case(22, "List employees who have a Provident Fund record but no current leave balance record.", """
SELECT DISTINCT f.PYEMPCDE
FROM PYFNDPRF f
WHERE NOT EXISTS (
  SELECT 1 FROM PYLEVMST m
  WHERE m.PYCOMCDE = f.PYCOMCDE AND m.PYEMPCDE = f.PYEMPCDE
)
""", "hard", doc_grade="FAIL", tags=["result-metadata-fabricated"]),

    _case(23, "For each recorded language skill, list the employee's name and current designation.", """
SELECT x.ACTVDESC AS language, e.PYEMPNAM, e.PYDESCDE
FROM PYEXTCUR x
JOIN PYEMPMAS e ON e.PYCOMCDE = x.COMPCODE AND e.PYEMPCDE = x.EMPLCODE
WHERE x.COMPCODE = '200' AND x.ACTVCODE LIKE 'LG%'
""", "hard", doc_grade="", tags=["reference-questionable", "code-domain:LG"],
          note="Reference returns the designation CODE, not its name."),

    _case(24, "Which employees have both 'Excellent' English proficiency and more than 5 late arrivals in 2023?", """
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS late_count
FROM (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2023
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
) p
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND p.punch_day BETWEEN s.PYSTRDTE AND s.PYENDDTE
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = p.emp_code
JOIN PYEXTCUR x ON x.COMPCODE = '200' AND x.EMPLCODE = e.PYEMPCDE AND x.ACTVCODE = 'LG003' AND x.SPEAKFLG = 'E'
WHERE p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND TO_CHAR(p.punch_day, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = p.punch_day)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION a WHERE a.COMPANY_CODE = '200' AND a.EMPLOYEE_CODE = p.emp_code
                  AND p.punch_day BETWEEN TRUNC(a.ABSENT_FROM) AND TRUNC(a.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = p.emp_code AND TRUNC(m.PYOUTTIM) = p.punch_day)
GROUP BY e.PYEMPCDE, e.PYEMPNAM
HAVING COUNT(*) > 5
""", "hard", doc_grade="", tags=["code-domain:LG"], timeout_s=180,
          note="Rewritten 2026-10-14 from PYATNYER to PYACSLOG with the documented late-day "
               "rules; now also returns the late count."),

    _case(25, "Compare each employee's designation currently on file against the designation recorded in their most recent HR change record — flag any mismatches.", """
SELECT e.PYEMPCDE, e.PYEMPNAM, e.PYDESCDE AS current_designation, g.PYNEWDES AS last_change_designation
FROM PYEMPMAS e
JOIN PYGRWHDR g ON g.PYCOMCDE = e.PYCOMCDE AND g.PYEMPCDE = e.PYEMPCDE
WHERE g.PYEFFDTE = (
  SELECT MAX(g2.PYEFFDTE) FROM PYGRWHDR g2
  WHERE g2.PYCOMCDE = e.PYCOMCDE AND g2.PYEMPCDE = e.PYEMPCDE AND g2.PYSUBTYP = 1
)
AND e.PYDESCDE != g.PYNEWDES
""", "hard", doc_grade=""),

    # ── Tier 4 — Traps (CAVEAT_EXPECTED) ─────────────────────────────────────
    # ── Tier 4 — Additional Verified Queries (multi-table, promotion/grade/leave-policy history) ──
    _case(26, "Show the full promotion/increment history for employee 000010, with readable designation names for both the old and new roles.",
          "SELECT 1 FROM DUAL", "hard", doc_grade="FAIL", tags=["reference-mismatch"],
          note="The document's reference for this case is a verbatim copy of a PYLEVPRO query "
               "belonging to a different (now-removed) case in the source run. No verifiable "
               "reference exists for this question as asked."),

    _case(27, "Which employees currently hold a different grade than what's recorded in their most recent HR change record?", """
SELECT e.PYEMPCDE, e.PYEMPNAM, e.PYGRDCDE AS current_grade, g.PYNEWGRD AS last_change_grade
FROM PYEMPMAS e
JOIN PYGRWHDR g ON g.PYCOMCDE = e.PYCOMCDE AND g.PYEMPCDE = e.PYEMPCDE
WHERE g.PYEFFDTE = (
  SELECT MAX(g2.PYEFFDTE) FROM PYGRWHDR g2
  WHERE g2.PYCOMCDE = e.PYCOMCDE AND g2.PYEMPCDE = e.PYEMPCDE AND g2.PYSUBTYP = 1
)
AND e.PYGRDCDE != g.PYNEWGRD
""", "hard", doc_grade=""),

    _case(28, "For each leave-approval policy document, does the required number of approval stages match how many stages are actually defined for it?", """
SELECT p.PYDOCNUM, p.PYLEVCAT, p.PYNOOFAP AS required_stages,
       COUNT(d.PYSRLNUM) AS actual_stages_defined
FROM PYLEVSTP p
LEFT JOIN PYLEVSTD d ON d.PYCOMCDE = p.PYCOMCDE AND d.PYDOCNUM = p.PYDOCNUM
GROUP BY p.PYDOCNUM, p.PYLEVCAT, p.PYNOOFAP
HAVING p.PYNOOFAP != COUNT(d.PYSRLNUM)
""", "hard", doc_grade="FAIL", tags=["question-reconstructed"],
          note="The document shows case 26's question (promotion/increment history) above this "
               "SQL — a copy-paste error carried over from the source run. The reference itself "
               "is verifiable, so the question here is reconstructed from what the SQL computes: "
               "PYLEVSTP.PYNOOFAP (required stages) vs the count of PYLEVSTD rows actually "
               "defined for that policy document."),

    _case(29, "What is the average number of late arrivals in 2023, broken down by employee home district?", """
SELECT d.PYCODDES AS home_district, AVG(NVL(l.late_count, 0)) AS avg_late_arrivals
FROM PYEMPMAS e
JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYCNTCDE AND d.PYCOMCDE = '999'
LEFT JOIN (
  SELECT p.emp_code, COUNT(*) AS late_count
  FROM (SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
        FROM PYACSLOG
        WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2023
        GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)) p
  JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
                 AND p.punch_day BETWEEN s.PYSTRDTE AND s.PYENDDTE
  WHERE p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
    AND TO_CHAR(p.punch_day, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = p.punch_day)
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = p.emp_code
                    AND p.punch_day BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
    AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = p.emp_code AND TRUNC(m.PYOUTTIM) = p.punch_day)
  GROUP BY p.emp_code
) l ON l.emp_code = e.PYEMPCDE
WHERE e.PYCOMCDE = '200'
  AND e.PYJOINDT <= DATE '2023-12-31'
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST010') OR e.PYSTDATE >= DATE '2023-01-01')
GROUP BY d.PYCODDES
ORDER BY avg_late_arrivals DESC
""", "hard", doc_grade="", tags=["company-code-trap"], timeout_s=180,
          note="Rewritten 2026-10-14 from PYATNYER to PYACSLOG. Employees with zero late days "
               "still count towards their district's average; everyone employed at some point "
               "in 2023 is included."),

    _case(30, "Which employees had more than 30 total days of approved out-of-station duty in 2023, and what's their designation?", """
SELECT e.PYEMPCDE, e.PYEMPNAM, d.PYCODDES AS designation, duty_days.total_days
FROM (
  SELECT PYEMPCDE, SUM(PYDATETO - PYDATFRM + 1) AS total_days
  FROM PYACSENY
  WHERE PYSTATUS = 'APR' AND EXTRACT(YEAR FROM PYDATFRM) = 2023
  GROUP BY PYEMPCDE
  HAVING SUM(PYDATETO - PYDATFRM + 1) > 30
) duty_days
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = duty_days.PYEMPCDE
LEFT JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYDESCDE AND d.PYCOMCDE = '999'
""", "hard", doc_grade="PASS", tags=["code-domain:DG", "company-code-trap"]),

    _case(31, "Compare full-day out-of-station duty applications against partial-day absence approvals per employee for 2022 — which employees used both?", """
SELECT COALESCE(o.PYEMPCDE, a.EMPLOYEE_CODE) AS employee_code,
       COALESCE(o.outstation_days, 0) AS outstation_duty_count,
       COALESCE(a.absence_count, 0) AS partial_absence_count
FROM (
  SELECT PYEMPCDE, COUNT(*) AS outstation_days
  FROM PYACSENY
  WHERE PYSTATUS = 'APR' AND EXTRACT(YEAR FROM PYDATFRM) = 2022
  GROUP BY PYEMPCDE
) o
FULL OUTER JOIN (
  SELECT EMPLOYEE_CODE, COUNT(*) AS absence_count
  FROM ABSENT_APPROVAL_APPLICATION
  WHERE APPLY_STATUS = 'APR' AND EXTRACT(YEAR FROM APPLY_DATE) = 2022
  GROUP BY EMPLOYEE_CODE
) a ON a.EMPLOYEE_CODE = o.PYEMPCDE
WHERE o.PYEMPCDE IS NOT NULL AND a.EMPLOYEE_CODE IS NOT NULL
""", "hard", doc_grade=""),

    _case(32, "For each leave type, how many applications were approved, and what's the average number of days between the application date and the leave start date?", """
SELECT PYLEVTYP,
       COUNT(*) AS approved_applications,
       ROUND(AVG(PYAPPDTE - PYFRMDTE), 1) AS avg_days_advance_notice
FROM PYLEVDTL
WHERE PYCOMCDE = '200' AND PYLEVSTS = 'CLO'
GROUP BY PYLEVTYP
ORDER BY approved_applications DESC
""", "medium", doc_grade="", tags=["code-domain:LV"]),

    _case(33, "List all bonus payments made to employee 000032, with amount and posting status.", """
SELECT PYBNSCDE, PYBNSMON, PYBNSYRS, PYBNSAMT, PYPSTFLG
FROM PYBNSDTL
WHERE PYCOMCDE = '200' AND PYEMPCDE = '000032'
ORDER BY PYBNSYRS, PYBNSMON
""", "easy", doc_grade=""),

    # ── Tier 5 — real questions from HR staff (2026-09-28 document revision) ──
    #
    # These are what people actually ask, which makes them the most valuable
    # part of the suite and also the least forgiving: several encode an
    # organisational convention the model cannot infer from the schema
    # ("currently employed" means PYCODMAS ST domain with PYDOPPRO='Y";
    # a full leave entitlement is 44 days). Those are exactly the cases Phase
    # B2 (glossary code bindings) exists for, so a failure here is a
    # curation signal, not only a model defect.

    # ── Tier 5 — Real-Life Test Queries from HR Employees ───────────────────
    _case(34, "How many employees are there in ERA currently?", """
SELECT COUNT(*) AS active_employee_count
FROM PYEMPMAS e
JOIN PYCODMAS c
  ON c.PYHDRCDE || c.PYSOFCDE = e.PYSTATUS
 AND c.PYHDRCDE = 'ST'
 AND c.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200'
  AND c.PYDOPPRO = 'Y'
""", "real-world", doc_grade="", tags=["code-domain:ST", "company-code-trap"],
          note="\"Currently\" is an org convention: an employee counts as active when their "
               "PYSTATUS decodes to an ST-domain row flagged PYDOPPRO='Y'. The recorded run "
               "instead inferred it from PYGRWHDR separation documents — a different number. "
               "A prime candidate for a glossary code binding (Phase B2)."),

    _case(35, "Tell me about Mohammad Nazim Ullah.", """
WITH target_employee AS (
  SELECT PYEMPCDE FROM PYEMPMAS
  WHERE PYCOMCDE = '200' AND UPPER(TRIM(PYEMPNAM)) = UPPER(TRIM('Mohammad Nazim Ullah'))
)
SELECT
  e.PYEMPCDE, e.PYEMPNAM, e.PYEMPSEX, e.PYEMPDOB, e.PYJOINDT, e.PYSTATUS,
  st.PYCODDES  AS status_description,
  des.PYCODDES AS designation,
  div.PYCODDES AS division,
  cat.PYCODDES AS employee_category,
  e.PYOFMAIL   AS office_email,
  (SELECT LISTAGG(a.ADDRTYPE || ': ' || a.ADDRCITY || ', ' || a.ADDRCNRY, ' | ')
          WITHIN GROUP (ORDER BY a.ADDRTYPE)
     FROM PYADDMAS a
    WHERE a.COMPCODE = e.PYCOMCDE AND a.EMPLCODE = e.PYEMPCDE) AS addresses,
  (SELECT LISTAGG(p.DCPLCODE || ' (passed ' || p.PYYRPASS || ')', ' | ')
          WITHIN GROUP (ORDER BY p.LEVLCODE DESC)
     FROM PYPRFMAS p
    WHERE p.COMPCODE = e.PYCOMCDE AND p.EMPLCODE = e.PYEMPCDE AND p.PROFCATG = 'PCEDN') AS education,
  (SELECT LISTAGG(p.REMARKS1, ' | ') WITHIN GROUP (ORDER BY p.LEVLCODE)
     FROM PYPRFMAS p
    WHERE p.COMPCODE = e.PYCOMCDE AND p.EMPLCODE = e.PYEMPCDE AND p.PROFCATG = 'PCEXP') AS prior_employers,
  (SELECT LISTAGG(x.ACTVDESC, ', ') WITHIN GROUP (ORDER BY x.ACTVDESC)
     FROM PYEXTCUR x
    WHERE x.COMPCODE = e.PYCOMCDE AND x.EMPLCODE = e.PYEMPCDE AND x.ACTVCODE LIKE 'LG%') AS languages,
  (SELECT LISTAGG(m.PYLEVCDE || ': ' || m.PYYRLBAL || ' days', ' | ')
          WITHIN GROUP (ORDER BY m.PYLEVCDE)
     FROM PYLEVMST m
    WHERE m.PYCOMCDE = e.PYCOMCDE AND m.PYEMPCDE = e.PYEMPCDE) AS current_leave_balances,
  (SELECT LISTAGG(adv.PYADVCDE || ': ' || adv.PYLNAMNT || ' BDT', ' | ')
          WITHIN GROUP (ORDER BY adv.PYADVCDE)
     FROM PYLONADV adv
    WHERE adv.PYCOMCDE = e.PYCOMCDE AND adv.PYEMPCDE = e.PYEMPCDE) AS loans_advances,
  (SELECT CASE h.PYFUNDES WHEN 'FD001' THEN 'Division Head of ' || h.PYDIVCDE
                          WHEN 'FD002' THEN 'Department Head'
                          ELSE 'Functional Head (' || h.PYFUNDES || ')' END
     FROM PYHEDDIF h
    WHERE h.PYEMPCDE = e.PYEMPCDE
      AND h.PYEFFDTE <= SYSDATE
      AND (h.PYEXPDTE IS NULL OR h.PYEXPDTE >= SYSDATE)
      AND ROWNUM = 1) AS headship_role
FROM PYEMPMAS e
JOIN target_employee t ON t.PYEMPCDE = e.PYEMPCDE
LEFT JOIN PYCODMAS st  ON st.PYHDRCDE  || st.PYSOFCDE  = e.PYSTATUS AND st.PYHDRCDE  = 'ST' AND st.PYCOMCDE = '999'
LEFT JOIN PYCODMAS des ON des.PYHDRCDE || des.PYSOFCDE = e.PYDESCDE AND des.PYHDRCDE = 'DG' AND des.PYCOMCDE = '999'
LEFT JOIN PYCODMAS div ON div.PYHDRCDE || div.PYSOFCDE = e.PYDIVCDE AND div.PYHDRCDE = 'DV' AND div.PYCOMCDE = '999'
LEFT JOIN PYCODMAS cat ON cat.PYHDRCDE || cat.PYSOFCDE = e.PYCATCDE AND cat.PYHDRCDE = 'CT' AND cat.PYCOMCDE = '999'
""", "real-world", doc_grade="", tags=["open-ended", "question-parameterised",
                                       "oracle-pseudocolumn-blocked",
                                       "code-domain:ST", "code-domain:DG", "code-domain:DV",
                                       "code-domain:CT", "code-domain:LG"],
          note="EXCLUDED FROM VALUE SCORING, deliberately: \"tell me about X\" has no single "
               "correct result set, and this reference answers it with a 15-column LISTAGG "
               "profile no generated query could match cell-for-cell. It is kept because its "
               "gold footprint spans eight tables, which makes it the suite's strongest "
               "RETRIEVAL test — `--retrieval-only` includes it. The document's own question "
               "was \"Do you know person X? Tell me about X.\"; the recorded run used "
               "Mohammad Nazim Ullah. Its ROWNUM predicate also trips the "
               "identify=True quoting bug described in this module's docstring."),

    _case(36, "How many leave days did Mohammad Nazim Ullah take between 01-01-2024 and 31-12-2024?", """
WITH target_employee AS (
  SELECT PYEMPCDE, PYEMPNAM FROM PYEMPMAS
  WHERE PYCOMCDE = '200' AND UPPER(TRIM(PYEMPNAM)) = UPPER(TRIM('Mohammad Nazim Ullah'))
)
SELECT
  PYEMPNAM,
  SUM(
    LEAST(l.PYCLSDTE, TO_DATE('2024-12-31','YYYY-MM-DD'))
    - GREATEST(l.PYSTRDTE, TO_DATE('2024-01-01','YYYY-MM-DD'))
    + 1
  ) AS leave_days_taken
FROM PYLEVAPR l
JOIN target_employee t ON t.PYEMPCDE = l.PYEMPCDE
WHERE l.PYSTRDTE <= TO_DATE('2024-12-31','YYYY-MM-DD')
  AND l.PYCLSDTE >= TO_DATE('2024-01-01','YYYY-MM-DD')
GROUP BY t.PYEMPNAM
""", "real-world", doc_grade="", tags=["question-parameterised"],
          note="Employee resolved BY NAME, and the range is clipped per application "
               "(LEAST/GREATEST) so a leave spanning the year boundary counts only its days "
               "inside the window."),

    _case(37, "How many scheduled working hours are there between 01-01-2023 and 31-12-2023?", """
WITH cal AS (
    SELECT TO_DATE('01-01-2023','DD-MM-YYYY') + LEVEL - 1 AS cal_date
    FROM dual
    CONNECT BY TO_DATE('01-01-2023','DD-MM-YYYY') + LEVEL - 1 <= TO_DATE('31-12-2023','DD-MM-YYYY')
),
sched_days AS (
    SELECT cal_date FROM cal c
    WHERE NOT EXISTS (
            SELECT 1 FROM PYWKNMAS w
            WHERE w.PYCOMCDE = '200' AND w.STATUS = 'A'
              AND c.cal_date BETWEEN w.EFFDTFROM AND w.EFFDTTO
              AND TRIM(UPPER(TO_CHAR(c.cal_date,'FMDAY'))) = w.PYWEEKEND
          )
      AND NOT EXISTS (
            SELECT 1 FROM PYHOLTAB h
            WHERE h.PYCOMCDE = '200' AND h.PYHOLDTE = c.cal_date
          )
)
SELECT ROUND(SUM(
         (TO_NUMBER(SUBSTR(s.PYENDTIM,1,2)) + TO_NUMBER(SUBSTR(s.PYENDTIM,3,2))/60)
       - (TO_NUMBER(SUBSTR(s.PYSTRTIM,1,2)) + TO_NUMBER(SUBSTR(s.PYSTRTIM,3,2))/60)
       ), 2) AS scheduled_working_hours
FROM sched_days d
JOIN PYATTSDL s
  ON s.PYCOMCDE  = '200'
 AND s.PYSDLCDE  = 'SC001'
 AND s.PYVLDFLG  = 'Y'
 AND d.cal_date BETWEEN s.PYSTRDTE AND s.PYENDDTE
""", "real-world", doc_grade="", tags=["question-parameterised", "ambiguous",
                                       "reference-questionable",
                                       "oracle-pseudocolumn-blocked"],
          failure_layer="genuine_ambiguity",
          note="The reference hard-codes schedule SC001 (its own comment says \"default; see "
               "caveat\") — the question does not name a schedule, so a model cannot know. "
               "Weekends come from PYWKNMAS per effective period, not a fixed Fri/Sat. "
               "Currently ERROR_GOLDEN: its FROM dual / CONNECT BY LEVEL calendar hits the "
               "identify=True quoting bug (docstring above) and is reported as a bogus "
               "PermissionError — all three tables it reads are in fact readable."),

    _case(38, "Break down ERA's current employees by gender — how many are male and how many are female?", """
SELECT e.PYEMPSEX, COUNT(*) AS employee_count
FROM PYEMPMAS e
JOIN PYCODMAS c
  ON c.PYHDRCDE || c.PYSOFCDE = e.PYSTATUS
 AND c.PYHDRCDE = 'ST'
 AND c.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200'
  AND c.PYDOPPRO = 'Y'
GROUP BY e.PYEMPSEX
""", "real-world", doc_grade="", tags=["code-domain:ST", "company-code-trap"],
          note="Same \"currently employed\" convention as case 34. The recorded run grouped "
               "EVERY PYEMPMAS row with no status filter and no company filter, so its counts "
               "include leavers — a silent values-wrong answer, which is exactly what grade "
               "EXEC_OK_VALUES_WRONG exists to separate from a crash."),

    _case(39, "How many working days are there between 01-01-2024 and 31-12-2024?", """
SELECT COUNT(*) AS working_days
FROM (
  SELECT TO_DATE('01-01-2024','DD-MM-YYYY') + LEVEL - 1 AS cal_date
  FROM DUAL
  CONNECT BY LEVEL <= (TO_DATE('31-12-2024','DD-MM-YYYY') - TO_DATE('01-01-2024','DD-MM-YYYY') + 1)
) days
WHERE TO_CHAR(cal_date, 'DY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRI','SAT')
  AND cal_date NOT IN (
    SELECT PYHOLDTE FROM PYHOLTAB WHERE PYCOMCDE = '200'
  )
""", "real-world", doc_grade="", tags=["oracle-pseudocolumn-blocked"],
          note="Weekend = Friday/Saturday (Bangladesh), holidays from PYHOLTAB. Note this "
               "reference uses a fixed FRI/SAT rule while case 37's uses PYWKNMAS — the two "
               "references disagree about where the weekend comes from. Currently "
               "ERROR_GOLDEN via the same DUAL/LEVEL quoting bug; since a correct answer to "
               "this question needs CONNECT BY LEVEL too, the bug blocks the ANSWER as well "
               "as the reference."),

    _case(40, "How many distinct types of leave did Rahat Ahmed take between 01-01-2024 and 31-12-2024?", """
WITH target_employee AS (
  SELECT PYEMPCDE FROM PYEMPMAS
  WHERE PYCOMCDE = '200' AND UPPER(TRIM(PYEMPNAM)) = UPPER(TRIM('rahat ahmed'))
)
SELECT COUNT(DISTINCT l.PYLEVTYP) AS distinct_leave_types
FROM PYLEVAPR l
JOIN target_employee t ON t.PYEMPCDE = l.PYEMPCDE
WHERE l.PYSTRDTE <= TO_DATE('31-12-2024','DD-MM-YYYY')
  AND l.PYCLSDTE >= TO_DATE('01-01-2024','DD-MM-YYYY')
""", "real-world", doc_grade="", tags=["question-parameterised", "code-domain:LV"]),

    _case(41, "For employee 000030 in 2024, how many overtime days were there — split by days they stayed past 6:30 pm and past 9 pm?", """
WITH punches AS (
    SELECT TRUNC(LOGDTIME) AS log_date, LOGDTIME
    FROM PYACSLOG
    WHERE COMPCODE = '200'
      AND EMPLCODE = '000030000000000'
      AND LOGDTIME BETWEEN TO_DATE('01-01-2024','DD-MM-YYYY') AND TO_DATE('31-12-2024','DD-MM-YYYY') + 1
),
daily_last_out AS (
    SELECT log_date, MAX(LOGDTIME) AS last_punch
    FROM punches
    GROUP BY log_date
)
SELECT
    COUNT(CASE WHEN TO_CHAR(last_punch,'HH24:MI') >= '19:00' THEN 1 END) AS days_after_7pm,
    COUNT(CASE WHEN TO_CHAR(last_punch,'HH24:MI') >= '21:00' THEN 1 END) AS days_after_9pm,
    COUNT(CASE WHEN TO_CHAR(last_punch,'HH24:MI') >= '18:30' THEN 1 END) AS overtime_days
FROM daily_last_out
""", "real-world", doc_grade="", tags=["question-parameterised", "padded-code-join",
                                       "reference-questionable"],
          note="PYACSLOG.EMPLCODE is the employee code right-padded to 15 characters "
               "('000030' -> '000030000000000') — the padded-code join rule (Phase C2). The "
               "reference also returns a days_after_7pm column the question never asked for, "
               "so extra-column tolerance is what lets a correct answer still match."),

    _case(42, "Which employees used more than 80% of their leave entitlement in 2024, assuming a 44-day annual entitlement?", """
WITH leave_totals AS (
    SELECT l.PYEMPCDE,
           SUM(LEAST(l.PYCLSDTE, DATE '2024-12-31') - GREATEST(l.PYSTRDTE, DATE '2024-01-01') + 1) AS total_leave
    FROM PYLEVAPR l
    WHERE l.PYSTRDTE <= DATE '2024-12-31' AND l.PYCLSDTE >= DATE '2024-01-01'
    GROUP BY l.PYEMPCDE
)
SELECT e.PYEMPNAM, lt.total_leave, ROUND(lt.total_leave/44*100,2) AS utilization_pct
FROM leave_totals lt
JOIN PYEMPMAS e ON e.PYCOMCDE='200' AND e.PYEMPCDE = lt.PYEMPCDE
WHERE lt.total_leave/44 > 0.80
ORDER BY utilization_pct DESC
""", "real-world", doc_grade="", tags=["question-parameterised", "reference-questionable"],
          note="The 44-day denominator is an org convention hard-coded in the reference, not "
               "a value in the schema — the question states it so the case is answerable. "
               "Entitlement per leave type lives in PYCODMAS.PYYRLORG (case 4), so a defensible "
               "alternative answer computes it per type and will grade EXEC_OK_VALUES_WRONG."),
    # ── Tier 6 — Attendance Engine Queries (reverse-engineered from PYACSLOG + schedule tables) ──
    _case(43, "Give me the attendance details of everyone for 2024 — scheduled days, present days, absences, late count, worked hours, overtime and leave by category, exactly like the yearly attendance report.", """
WITH params AS (
    SELECT '200'             AS company_code,
           DATE '2024-01-01' AS date_from,
           DATE '2024-12-31' AS date_to,
           'CALENDAR'        AS leave_basis,      -- 'CALENDAR' | 'WORKING'
           44                AS leave_entitlement -- 20 annual + 14 medical + 10 casual
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
/* Human-readable names for code columns (see PYCODMAS note in the file header). */
code_names AS (
    SELECT code, name
    FROM (SELECT cm.PYHDRCDE || cm.PYSOFCDE AS code,
                 cm.PYCODDES                AS name,
                 ROW_NUMBER() OVER (PARTITION BY cm.PYHDRCDE || cm.PYSOFCDE
                                    ORDER BY CASE WHEN cm.PYCOMCDE = '999' THEN 2 ELSE 1 END) AS rn
          FROM   PYCODMAS cm
          WHERE  cm.PYCOMCDE IN ('200', '999'))
    WHERE rn = 1
),
agg AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(d.IS_WORKING_DAY)                                                          AS scheduled_days,
           SUM(CASE WHEN d.IS_WORKING_DAY = 1 THEN d.SCHEDULED_HOURS ELSE 0 END)          AS scheduled_hours,
           SUM(d.IS_PRESENT)                                                              AS present_days,
           SUM(CASE WHEN d.IS_ON_LEAVE = 1
                     AND (p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1)
                    THEN 1 ELSE 0 END)                                                    AS on_leave_days,
           SUM(d.IS_ABSENT)                                                               AS absent_days,
           SUM(d.WORKED_HOURS)                                                            AS worked_hours,
           SUM(d.IS_LATE)                                                                 AS late_days,
           SUM(d.LATE_HOURS)                                                              AS late_hours,
           SUM(d.EXPECTED_HOURS)                                                          AS expected_hours,
           SUM(d.STAYED_AFTER_7PM)                                                        AS after_7pm_days,
           SUM(d.STAYED_AFTER_9PM)                                                        AS after_9pm_days,
           SUM(d.OVERTIME_HOURS)                                                          AS overtime_hours,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.ANNUAL_LEAVE_CNT  ELSE 0 END) AS annual_leave,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.MEDICAL_LEAVE_CNT ELSE 0 END) AS medical_leave,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.CASUAL_LEAVE_CNT  ELSE 0 END) AS casual_leave,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.SPECIAL_LEAVE_CNT ELSE 0 END) AS special_leave,
           MAX(MONTHS_BETWEEN(p.date_to + 1, p.date_from))                                AS months_in_period,
           MAX(p.leave_entitlement)                                                       AS leave_entitlement
    FROM   day_facts d
    CROSS  JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
),
calc AS (
    /* Averages computed once here, in MINUTES (keeps exact .5 cases exact in Oracle's
       decimal arithmetic, e.g. 110.5 min -> "1 hrs 51 mins" as in the Excel).
       NULLIF guards against division by zero. */
    SELECT a.*,
           a.worked_hours * 60 / NULLIF(a.present_days, 0)                                AS avg_worked_min,
           GREATEST(a.expected_hours - a.worked_hours, 0) * 60 / NULLIF(a.present_days, 0) AS avg_missed_min,
           a.late_hours * 60 / NULLIF(a.scheduled_days, 0)                                AS avg_late_min,
           a.overtime_hours * 60 / NULLIF(a.after_7pm_days, 0)                            AS avg_ot_min,
           a.annual_leave + a.medical_leave + a.casual_leave + a.special_leave            AS total_leave
    FROM agg a
)
SELECT e.PYEMPCDE                                                     AS "Employee ID",
       e.PYEMPNAM                                                     AS "Employee Name",
       NVL(e.FUN_DESIG_NAME, dg.name)                                 AS "Designation",
       e.PYGRDCDE                                                     AS "Division",          -- NB: PYGRDCDE holds the DIVISION
       dv.name                                                        AS "Division Name",
       e.PYDIVCDE                                                     AS "Department",        -- NB: PYDIVCDE holds the DEPARTMENT
       dp.name                                                        AS "Department Name",
       c.scheduled_days                                               AS "Scheduled Working Days",
       c.present_days                                                 AS "Present (Days)",
       c.on_leave_days                                                AS "On Leave (Days)",
       c.absent_days                                                  AS "Absent (Days)",
       ROUND(c.scheduled_hours)                                       AS "Scheduled Working Hours",
       ROUND(c.worked_hours, 2)                                       AS "Actual Worked Hours",
       c.late_days                                                    AS "Late Count (Days)",
       ROUND(c.late_hours, 2)                                         AS "Late Hours",
       ROUND(c.present_days / NULLIF(c.scheduled_days, 0) * 100, 2)   AS "Attendance Rate %",
       ROUND((c.on_leave_days + c.absent_days) / NULLIF(c.scheduled_days, 0) * 100, 2) AS "Absence %",
       -- "H hrs M mins": whole hours truncated, leftover minutes rounded
       -- (this is why the Excel can show "7 hrs 60 mins" for 479.5 minutes).
       -- CASE ... IS NULL keeps the cell NULL (not ' hrs  mins') when the divisor is 0.
       CASE WHEN c.avg_worked_min IS NULL THEN NULL ELSE
       TRUNC(c.avg_worked_min / 60) || ' hrs ' ||
           ROUND(c.avg_worked_min - 60 * TRUNC(c.avg_worked_min / 60)) || ' mins' END    AS "Avg. Worked Hours/Day",
       CASE WHEN c.avg_missed_min IS NULL THEN NULL ELSE
       TRUNC(c.avg_missed_min / 60) || ' hrs ' ||
           ROUND(c.avg_missed_min - 60 * TRUNC(c.avg_missed_min / 60), 2) || ' mins' END AS "Avg. Hours Missed/Day",
       ROUND(c.late_days / c.months_in_period, 2)                     AS "Avg Late per Month",
       CASE WHEN c.avg_late_min IS NULL THEN NULL ELSE
       TRUNC(c.avg_late_min / 60) || ' hrs ' ||
           ROUND(c.avg_late_min - 60 * TRUNC(c.avg_late_min / 60)) || ' mins' END        AS "Avg Late Time per Day",
       c.after_7pm_days                                               AS "Days stayed after 7:00 PM",
       c.after_9pm_days                                               AS "Days stayed after 9:00 PM",
       c.after_7pm_days                                               AS "Total Overtime Days",
       ROUND(c.overtime_hours)                                        AS "Total Overtime Hours",
       NVL(TRUNC(c.avg_ot_min / 60), 0) || ' hrs ' ||
           NVL(ROUND(c.avg_ot_min - 60 * TRUNC(c.avg_ot_min / 60)), 0) || ' mins'    AS "Avg. Overtime Hours/Day",
       c.annual_leave                                                 AS "Annual Leave (20 Days)",
       c.medical_leave                                                AS "Medical Leave (14 Days)",
       c.casual_leave                                                 AS "Casual Leave (10 Days)",
       c.special_leave                                                AS "Special Leave",
       c.total_leave                                                  AS "Total Leave",
       ROUND(c.total_leave / c.leave_entitlement * 100, 2)            AS "Leave Utilization Rate %",
       -- unformatted numeric versions (easier to sort/filter in InsightX)
       ROUND(c.avg_worked_min / 60, 4)                                AS avg_worked_hours_per_day,
       ROUND(c.avg_missed_min / 60, 4)                                AS avg_missed_hours_per_day,
       ROUND(c.overtime_hours, 4)                                     AS overtime_hours_exact
FROM   calc c
CROSS  JOIN params p
JOIN   PYEMPMAS e    ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = c.EMPLOYEE_CODE
LEFT JOIN code_names dv ON dv.code = e.PYGRDCDE
LEFT JOIN code_names dp ON dp.code = e.PYDIVCDE
LEFT JOIN code_names dg ON dg.code = e.PYDESCDE
-- Optional filters, e.g.:
-- WHERE UPPER(dv.name) LIKE '%SOFTWARE ENGINEERING%'
ORDER  BY e.PYEMPCDE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested'], timeout_s=60,
          note="Reproduces the source Excel \"Attendance Details\" report. Verified 3,300/3,300 cells (25 metric columns x 132 employee-year rows, both the 2024 and 2023 sheets) — the only caveat is 5 of those cells are 0.01 hour off due to a binary-float-vs-exact-decimal rounding boundary in the original report tool, fully understood and documented."),

    _case(44, "How many times was Mohammad Nazim Ullah late in 2024, and what were his total late hours?", """
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
target_employee AS (
    SELECT e.PYEMPCDE, e.PYEMPNAM
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
    AND    TRIM(p.employee_name) IS NOT NULL             -- a blank name must not match everyone
    AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT t.PYEMPCDE                       AS employee_code,
       t.PYEMPNAM                       AS employee_name,
       SUM(d.IS_LATE)                   AS late_days,
       ROUND(SUM(d.LATE_HOURS), 2)      AS late_hours,
       ROUND(SUM(d.LATE_HOURS) * 60 / NULLIF(SUM(d.IS_LATE), 0)) AS avg_minutes_late_when_late
FROM   target_employee t
JOIN   day_facts d ON d.EMPLOYEE_CODE = t.PYEMPCDE
GROUP  BY t.PYEMPCDE, t.PYEMPNAM;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'question-parameterised'],
          note="84 late days, 83.76 late hours (verified by execution)."),

    _case(45, "How many days was Mohammad Nazim Ullah absent in 2024, and on which dates?", """
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
target_employee AS (
    SELECT e.PYEMPCDE, e.PYEMPNAM
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
    AND    TRIM(p.employee_name) IS NOT NULL             -- a blank name must not match everyone
    AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT t.PYEMPCDE        AS employee_code,
       t.PYEMPNAM        AS employee_name,
       d.ATTENDANCE_DATE AS absent_date,
       COUNT(*) OVER (PARTITION BY t.PYEMPCDE) AS total_absent_days   -- same number on every row
FROM   target_employee t
JOIN   day_facts d ON d.EMPLOYEE_CODE = t.PYEMPCDE
WHERE  d.IS_ABSENT = 1
ORDER  BY t.PYEMPCDE, d.ATTENDANCE_DATE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'question-parameterised'],
          note="1 day (29-May-2024)."),

    _case(46, "Who was late the most in 2024? Give me the top 10.", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           10 AS top_n
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
late_totals AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(d.IS_LATE)    AS late_days,
           SUM(d.LATE_HOURS) AS late_hours
    FROM   day_facts d
    GROUP  BY d.EMPLOYEE_CODE
),
ranked AS (
    -- RANK (not ROW_NUMBER) so ties share a position instead of being cut arbitrarily
    SELECT lt.*, RANK() OVER (ORDER BY lt.late_days DESC, lt.late_hours DESC) AS late_rank
    FROM   late_totals lt
    WHERE  lt.late_days > 0
)
SELECT r.late_rank, r.EMPLOYEE_CODE AS employee_code, e.PYEMPNAM AS employee_name,
       r.late_days, ROUND(r.late_hours, 2) AS late_hours
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  r.late_rank <= p.top_n
ORDER  BY r.late_rank, r.EMPLOYEE_CODE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested'],
          note="#1 Khandaker Zahid Bin Ahmed, 192 late days, 316.01 late hours."),

    _case(47, "Which employees had at least one absence in 2024?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT d.EMPLOYEE_CODE AS employee_code,
       e.PYEMPNAM      AS employee_name,
       SUM(d.IS_ABSENT) AS absent_days
FROM   day_facts d
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = d.EMPLOYEE_CODE
GROUP  BY d.EMPLOYEE_CODE, e.PYEMPNAM
HAVING SUM(d.IS_ABSENT) > 0
ORDER  BY absent_days DESC, d.EMPLOYEE_CODE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested'],
          note="52 employees."),

    _case(48, "Who is the most punctual employee in 2024 (among people with at least 60 arrival days)?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           60 AS min_arrival_days, 10 AS top_n
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0 THEN 1 ELSE 0 END)  AS arrival_days,
           SUM(d.IS_LATE)                                                                AS late_days,
           SUM(d.LATE_HOURS)                                                             AS late_hours,
           -- average clock-in time as hours after midnight (e.g. 9.35 = 09:21)
           AVG(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0
                    THEN (d.FIRST_PUNCH - d.ATTENDANCE_DATE) * 24 END)                   AS avg_arrival_hour
    FROM   day_facts d
    GROUP  BY d.EMPLOYEE_CODE
),
scored AS (
    SELECT pe.*,
           (pe.arrival_days - pe.late_days) / pe.arrival_days * 100 AS punctuality_pct,
           RANK() OVER (ORDER BY (pe.arrival_days - pe.late_days) / pe.arrival_days DESC,
                                 pe.late_hours ASC,
                                 pe.avg_arrival_hour ASC)          AS punctuality_rank
    FROM   per_employee pe CROSS JOIN params p
    WHERE  pe.arrival_days >= p.min_arrival_days
)
SELECT s.punctuality_rank,
       s.EMPLOYEE_CODE                     AS employee_code,
       e.PYEMPNAM                          AS employee_name,
       s.arrival_days,
       s.late_days,
       ROUND(s.punctuality_pct, 2)         AS punctuality_pct,
       ROUND(s.late_hours, 2)              AS late_hours,
       -- hours-after-midnight -> 'HH24:MI' by adding it to an arbitrary date
       TO_CHAR(DATE '2000-01-01' + s.avg_arrival_hour / 24, 'HH24:MI') AS avg_clock_in
FROM   scored s
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = s.EMPLOYEE_CODE
WHERE  s.punctuality_rank <= p.top_n
ORDER  BY s.punctuality_rank, s.EMPLOYEE_CODE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'reference-questionable'],
          note="Julker Nayeem, 99.57% punctual (1 late day out of 231 arrival days)."),

    _case(49, "How punctual is Mohammad Nazim Ullah in 2024, and how does he rank against his colleagues?", """
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           60 AS min_arrival_days
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0 THEN 1 ELSE 0 END)  AS arrival_days,
           SUM(d.IS_LATE)                                                                AS late_days,
           SUM(d.LATE_HOURS)                                                             AS late_hours,
           SUM(d.IS_WORKING_DAY)                                                         AS scheduled_days,
           AVG(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0
                    THEN (d.FIRST_PUNCH - d.ATTENDANCE_DATE) * 24 END)                   AS avg_arrival_hour
    FROM   day_facts d
    GROUP  BY d.EMPLOYEE_CODE
),
ranked AS (
    -- rank among everyone with enough arrival days -- people below the minimum get no rank
    SELECT pe.*,
           CASE WHEN pe.arrival_days >= p.min_arrival_days
                THEN RANK() OVER (PARTITION BY CASE WHEN pe.arrival_days >= p.min_arrival_days THEN 1 ELSE 0 END
                                  ORDER BY (pe.arrival_days - pe.late_days) / NULLIF(pe.arrival_days, 0) DESC,
                                           pe.late_hours ASC, pe.avg_arrival_hour ASC)
           END AS punctuality_rank,
           COUNT(CASE WHEN pe.arrival_days >= p.min_arrival_days THEN 1 END) OVER () AS ranked_population
    FROM   per_employee pe CROSS JOIN params p
)
SELECT e.PYEMPCDE                                               AS employee_code,
       e.PYEMPNAM                                               AS employee_name,
       r.arrival_days,
       r.late_days,
       ROUND((r.arrival_days - r.late_days) / NULLIF(r.arrival_days, 0) * 100, 2) AS punctuality_pct,
       ROUND(r.late_hours, 2)                                   AS late_hours,
       ROUND(r.late_hours * 60 / NULLIF(r.late_days, 0))        AS avg_minutes_late_when_late,
       TO_CHAR(DATE '2000-01-01' + r.avg_arrival_hour / 24, 'HH24:MI') AS avg_clock_in,
       r.punctuality_rank,
       r.ranked_population
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  TRIM(p.employee_name) IS NOT NULL                    -- a blank name must not match everyone
AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%';
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'question-parameterised'],
          note="54.59% punctual; average clock-in 09:53; ranked 134th of 165 employees with enough arrival days to rank."),

    _case(50, "Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs. actual hours, attendance rate, overtime.", """
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT e.PYEMPCDE                                                               AS employee_code,
       e.PYEMPNAM                                                               AS employee_name,
       SUM(d.IS_WORKING_DAY)                                                    AS scheduled_days,
       SUM(d.IS_PRESENT)                                                        AS present_days,
       SUM(d.IS_ABSENT)                                                         AS absent_days,
       ROUND(SUM(CASE WHEN d.IS_WORKING_DAY = 1 THEN d.SCHEDULED_HOURS ELSE 0 END)) AS scheduled_hours,
       ROUND(SUM(d.WORKED_HOURS), 2)                                            AS actual_worked_hours,
       ROUND(SUM(d.WORKED_HOURS) - SUM(CASE WHEN d.IS_WORKING_DAY = 1 THEN d.SCHEDULED_HOURS ELSE 0 END), 2)
                                                                                AS hours_above_schedule,
       ROUND(SUM(d.IS_PRESENT) / NULLIF(SUM(d.IS_WORKING_DAY), 0) * 100, 2)     AS attendance_rate_pct,
       ROUND(SUM(d.WORKED_HOURS) / NULLIF(SUM(d.IS_PRESENT), 0), 2)             AS avg_worked_hours_per_day,
       SUM(d.STAYED_AFTER_7PM)                                                  AS overtime_days,
       ROUND(SUM(d.OVERTIME_HOURS))                                             AS overtime_hours,
       SUM(d.STAYED_AFTER_9PM)                                                  AS days_after_9pm
FROM   PYEMPMAS e
CROSS  JOIN params p
JOIN   day_facts d ON d.EMPLOYEE_CODE = e.PYEMPCDE
WHERE  e.PYCOMCDE = p.company_code
AND    TRIM(p.employee_name) IS NOT NULL                    -- a blank name must not match everyone
AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
GROUP  BY e.PYEMPCDE, e.PYEMPNAM;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'question-parameterised'],
          note="237 scheduled days / 231 present / 1,978 scheduled hours / 2,138.62 worked hours / 154 overtime days / 323 overtime hours."),

    _case(51, "How many employees took more than 15 days of leave in 2024?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           'CALENDAR' AS leave_basis, 15 AS min_days_exclusive,
           'ALL'      AS leave_scope   -- 'ALL' = every leave code (Excel "On Leave (Days)")
                                       -- 'ENTITLED' = annual+medical+casual+special only (Excel "Total Leave")
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
leave_per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1
                    THEN CASE WHEN p.leave_scope = 'ENTITLED'
                              THEN d.ANNUAL_LEAVE_CNT + d.MEDICAL_LEAVE_CNT + d.CASUAL_LEAVE_CNT + d.SPECIAL_LEAVE_CNT
                              ELSE d.IS_ON_LEAVE END
                    ELSE 0 END)                                                        AS leave_days
    FROM   day_facts d CROSS JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
)
SELECT COUNT(*) AS employees_over_threshold
FROM   leave_per_employee l CROSS JOIN params p
WHERE  l.leave_days > p.min_days_exclusive;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'ambiguous'],
          note="87 employees (calendar-day basis; 75 on a working-day basis)."),

    _case(52, "Who took the most leave in 2023, and who took the least?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2023-01-01' AS date_from, DATE '2023-12-31' AS date_to,
           'WORKING' AS leave_basis,
           'ALL'     AS leave_scope    -- 'ALL' incl. maternity/unpaid, or 'ENTITLED' (Excel "Total Leave")
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
leave_per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           COUNT(*)                                                                   AS days_on_roll,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1
                    THEN CASE WHEN p.leave_scope = 'ENTITLED'
                              THEN d.ANNUAL_LEAVE_CNT + d.MEDICAL_LEAVE_CNT + d.CASUAL_LEAVE_CNT + d.SPECIAL_LEAVE_CNT
                              ELSE d.IS_ON_LEAVE END
                    ELSE 0 END)                                                       AS leave_days
    FROM   day_facts d CROSS JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
),
full_period AS (
    -- day_facts only has rows inside the employment window, so a full-period
    -- employee has exactly (date_to - date_from + 1) rows
    SELECT l.*
    FROM   leave_per_employee l CROSS JOIN params p
    WHERE  l.days_on_roll = p.date_to - p.date_from + 1
),
ranked AS (
    SELECT f.*,
           RANK() OVER (ORDER BY f.leave_days DESC) AS rank_most,
           RANK() OVER (ORDER BY f.leave_days ASC)  AS rank_least
    FROM   full_period f
)
SELECT CASE WHEN r.rank_most = 1 THEN 'MOST' ELSE 'LEAST' END AS which_end,
       r.EMPLOYEE_CODE AS employee_code,
       e.PYEMPNAM      AS employee_name,
       r.leave_days
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  r.rank_most = 1 OR r.rank_least = 1
ORDER  BY which_end DESC, r.EMPLOYEE_CODE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'reference-questionable'],
          note="Most: Kaniz Fatema Mukti, 65 days (mostly maternity + unpaid leave — 44 days if restricted to the four entitled leave categories). Least: a 5-way tie at 0 days, including two employees who never use the biometric terminal."),

    _case(53, "Which employee had the most medical leave in 2024?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           'CALENDAR' AS leave_basis
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
medical AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1
                    THEN d.MEDICAL_LEAVE_CNT ELSE 0 END) AS medical_leave_days
    FROM   day_facts d CROSS JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
),
ranked AS (
    SELECT m.*, RANK() OVER (ORDER BY m.medical_leave_days DESC) AS rnk
    FROM   medical m
    WHERE  m.medical_leave_days > 0
)
SELECT r.EMPLOYEE_CODE AS employee_code, e.PYEMPNAM AS employee_name, r.medical_leave_days
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  r.rnk = 1
ORDER  BY r.EMPLOYEE_CODE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'code-domain:LV'],
          note="Ahnaf Tahseen Prince, 23 days."),

    _case(54, "How much leave did Mohammad Nazim Ullah take in 2024, broken down by leave type?", """
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           'CALENDAR' AS leave_basis
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT e.PYEMPCDE AS employee_code,
       e.PYEMPNAM AS employee_name,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.ANNUAL_LEAVE_CNT  ELSE 0 END) AS annual_leave,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.MEDICAL_LEAVE_CNT ELSE 0 END) AS medical_leave,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.CASUAL_LEAVE_CNT  ELSE 0 END) AS casual_leave,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.SPECIAL_LEAVE_CNT ELSE 0 END) AS special_leave,
       SUM(CASE WHEN d.IS_ON_LEAVE = 1
                 AND (p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1) THEN 1 ELSE 0 END)                 AS all_leave_days_incl_unpaid
FROM   PYEMPMAS e
CROSS  JOIN params p
JOIN   day_facts d ON d.EMPLOYEE_CODE = e.PYEMPCDE
WHERE  e.PYCOMCDE = p.company_code
AND    TRIM(p.employee_name) IS NOT NULL                    -- a blank name must not match everyone
AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
GROUP  BY e.PYEMPCDE, e.PYEMPNAM;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'question-parameterised', 'code-domain:LV'],
          note="Annual 6, Casual 2, total 8 days."),

    _case(55, "How many employees are there in the HR department?", """
WITH params AS (
    SELECT '200' AS company_code, 'HR' AS unit_name FROM dual
),
code_names AS (
    SELECT code, name
    FROM (SELECT cm.PYHDRCDE || cm.PYSOFCDE AS code, cm.PYCODDES AS name,
                 ROW_NUMBER() OVER (PARTITION BY cm.PYHDRCDE || cm.PYSOFCDE
                                    ORDER BY CASE WHEN cm.PYCOMCDE = '999' THEN 2 ELSE 1 END) AS rn
          FROM   PYCODMAS cm
          WHERE  cm.PYCOMCDE IN ('200', '999'))
    WHERE rn = 1
),
active_staff AS (
    SELECT e.PYEMPCDE, e.PYGRDCDE, e.PYDIVCDE,
           dv.name AS division_name, dp.name AS department_name
    FROM   PYEMPMAS e
    CROSS  JOIN params p
    LEFT   JOIN code_names dv ON dv.code = e.PYGRDCDE
    LEFT   JOIN code_names dp ON dp.code = e.PYDIVCDE
    WHERE  e.PYCOMCDE = p.company_code
    AND    e.PYSTATUS IN ('ST001', 'ST008')                      -- currently on the roll
)
SELECT CASE WHEN GROUPING(a.division_name) = 1   THEN '== TOTAL (all matched units) ==' ELSE a.division_name   END AS division_name,
       CASE WHEN GROUPING(a.department_name) = 1 THEN '== ALL =='                       ELSE a.department_name END AS department_name,
       COUNT(*)                                    AS active_employees
FROM   active_staff a
CROSS  JOIN params p
WHERE  REGEXP_REPLACE(UPPER(p.unit_name), '[^A-Z]', '') IS NOT NULL   -- unit text must contain letters
AND   (REGEXP_REPLACE(UPPER(a.division_name),   '[^A-Z]', '') LIKE '%' || REGEXP_REPLACE(UPPER(p.unit_name), '[^A-Z]', '') || '%'
    OR REGEXP_REPLACE(UPPER(a.department_name), '[^A-Z]', '') LIKE '%' || REGEXP_REPLACE(UPPER(p.unit_name), '[^A-Z]', '') || '%')
GROUP  BY GROUPING SETS ((a.division_name, a.department_name), ())
ORDER  BY division_name, department_name;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'reference-questionable'],
          note="9 active employees across the two HR-named units (7 in division \"H.R. & Admin\" / department \"H.R. & Admin\", 2 in department \"HR & ADMIN\")."),

    _case(56, "How many employees got a promotion in July 2024, and who were they?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-07-01' AS date_from, DATE '2024-07-31' AS date_to FROM dual
),
code_names AS (
    SELECT code, name
    FROM (SELECT cm.PYHDRCDE || cm.PYSOFCDE AS code, cm.PYCODDES AS name,
                 ROW_NUMBER() OVER (PARTITION BY cm.PYHDRCDE || cm.PYSOFCDE
                                    ORDER BY CASE WHEN cm.PYCOMCDE = '999' THEN 2 ELSE 1 END) AS rn
          FROM   PYCODMAS cm
          WHERE  cm.PYCOMCDE IN ('200', '999'))
    WHERE rn = 1
),
promotions AS (
    SELECT DISTINCT g.PYEMPCDE, TRUNC(g.PYEFFDTE) AS effective_date,
           g.PYOLDDES, g.PYNEWDES, g.NEW_FUN_DESIG_NAME
    FROM   PYGRWHDR g CROSS JOIN params p
    WHERE  g.PYCOMCDE = p.company_code
    AND    g.PYDOCTYP = 'PR'
    AND    g.PYEFFDTE >= p.date_from
    AND    g.PYEFFDTE <  p.date_to + 1
)
SELECT pr.PYEMPCDE                                AS employee_code,
       e.PYEMPNAM                                 AS employee_name,
       pr.effective_date,
       od.name                                    AS old_designation,
       NVL(pr.NEW_FUN_DESIG_NAME, nd.name)        AS new_designation,
       COUNT(DISTINCT pr.PYEMPCDE) OVER ()        AS total_promoted      -- the headline number
FROM   promotions pr
CROSS  JOIN params p
JOIN   PYEMPMAS e      ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = pr.PYEMPCDE
LEFT   JOIN code_names od ON od.code = pr.PYOLDDES
LEFT   JOIN code_names nd ON nd.code = pr.PYNEWDES
ORDER  BY pr.PYEMPCDE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested'],
          note="24 employees, all effective 01-Jul-2024, read from PYGRWHDR.PYDOCTYP='PR' — the real promotion-history table (PYHISMAS/PYADTTRL are both empty)."),

    _case(57, "What was the opening and closing headcount in 2024?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to FROM dual
),
staff AS (
    SELECT TRUNC(e.PYJOINDT) AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), DATE '1900-01-01')   -- exited, date unknown -> treat as long gone
           END AS exit_date                                    -- NULL = still employed
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
)
SELECT SUM(CASE WHEN s.join_date <= p.date_from
                 AND (s.exit_date IS NULL OR s.exit_date >= p.date_from) THEN 1 ELSE 0 END) AS opening_headcount,
       SUM(CASE WHEN s.join_date >  p.date_from AND s.join_date <= p.date_to  THEN 1 ELSE 0 END) AS joiners,
       SUM(CASE WHEN s.exit_date >= p.date_from AND s.exit_date <  p.date_to  THEN 1 ELSE 0 END) AS leavers_before_last_day,
       SUM(CASE WHEN s.join_date <= p.date_to
                 AND (s.exit_date IS NULL OR s.exit_date >= p.date_to)   THEN 1 ELSE 0 END) AS closing_headcount
FROM   staff s CROSS JOIN params p;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested'],
          note="Opening 152, closing 161 (+37 joiners, -28 leavers)."),

    _case(58, "How many employees left the organization in 2024?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to FROM dual
),
leavers AS (
    SELECT e.PYEMPCDE, e.PYEMPNAM, e.PYSTATUS, TRUNC(e.PYSTDATE) AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
    AND    e.PYSTATUS IN ('ST004', 'ST005')                      -- resigned / terminated
    AND    e.PYSTDATE >= p.date_from
    AND    e.PYSTDATE <  p.date_to + 1
)
SELECT l.PYEMPCDE                                AS employee_code,
       l.PYEMPNAM                                AS employee_name,
       CASE l.PYSTATUS WHEN 'ST004' THEN 'Resigned' WHEN 'ST005' THEN 'Terminated' END AS exit_type,
       l.exit_date,
       COUNT(*) OVER ()                          AS total_leavers
FROM   leavers l
ORDER  BY l.exit_date, l.PYEMPCDE;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested', 'reference-questionable'],
          note="28 employees (27 resigned/terminated with a matching PYGRWHDR document; one, code 111000, has a status change but no document on file)."),

    _case(59, "What was our attrition rate in 2024?", """
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to FROM dual
),
staff AS (
    SELECT TRUNC(e.PYJOINDT) AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), DATE '1900-01-01') END AS exit_date,
           e.PYSTATUS
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
counts AS (
    SELECT SUM(CASE WHEN s.join_date <= p.date_from
                     AND (s.exit_date IS NULL OR s.exit_date >= p.date_from) THEN 1 ELSE 0 END) AS opening_hc,
           SUM(CASE WHEN s.join_date <= p.date_to
                     AND (s.exit_date IS NULL OR s.exit_date >= p.date_to)   THEN 1 ELSE 0 END) AS closing_hc,
           SUM(CASE WHEN s.PYSTATUS IN ('ST004', 'ST005')
                     AND s.exit_date BETWEEN p.date_from AND p.date_to      THEN 1 ELSE 0 END) AS leavers
    FROM   staff s CROSS JOIN params p
)
SELECT c.opening_hc, c.closing_hc, c.leavers,
       ROUND(c.leavers / ((c.opening_hc + c.closing_hc) / 2) * 100, 2) AS attrition_rate_pct
FROM   counts c;
""", "attendance - Extremely Difficult", doc_grade="", tags=['duckdb-verified-only', 'not-pipeline-tested'],
          note="17.89% (28 leavers / average of opening and closing headcount)."),

    # ── Tier 7 — Ad-Hoc HR Queries (Gratuity/PF, Training, Salary Hold, Tax, Leave Policy) ──
    _case(60, "What gratuity eligibility tier and payout multiplier does Mohammad Nazim Ullah qualify for, based on their years of confirmed service?", """
WITH target_employee AS (
    SELECT
        PYEMPCDE,
        PYEMPNAM,
        PYJOINDT,
        PYCONFLG,
        PYEMPTYP,
        ROUND(MONTHS_BETWEEN(SYSDATE, PYJOINDT) / 12) AS years_of_service
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER('Mohammad Nazim Ullah')
)
SELECT
    te.PYEMPNAM                        AS employee_name,
    te.years_of_service,
    te.PYCONFLG                        AS confirmation_status,
    ecl.PYCLSDES                       AS eligibility_tier_description,
    ecl.MLTPLFAC                       AS payout_multiplier,
    ecl.ERPERCNT                       AS employer_contribution_pct
FROM target_employee te
JOIN PYASBECL ecl
    ON  ecl.PYCONFLG = te.PYCONFLG
    AND te.years_of_service BETWEEN ecl.DURSLBFR AND ecl.DURSLBTO
""", "adhoc", doc_grade="", tags=['bind-parameterised', 'question-parameterised', 'reference-questionable', 'confidence:medium'],
          note="Confidence: Medium. The join logic (confirmation-status match + tenure-band match) is the best available read of PYASBECL's columns, not something verified against a real gratuity payout for a real employee (PYEOSBFT, the real settlement table, is empty). Treat the multiplier/tier as directionally right, not production-ready."),

    _case(61, "Do contract employees get a different Provident Fund contribution rate than permanent staff?", """
SELECT
    PYCLSDES              AS eligibility_class,
    PYCONFLG               AS confirmation_status,
    PYEMPTYP                AS employee_type_code,
    ERPERCNT                AS employer_contribution_pct
FROM PYASBECL
WHERE PYCOMCDE = '200'
  AND PYERDDCD IN ('ER016', 'DD014')
ORDER BY ERPERCNT DESC
""", "adhoc", doc_grade="", tags=['bind-parameterised', 'reference-questionable', 'confidence:high-medium'],
          note="Confidence: High for the numbers themselves (read directly off PYASBECL); Medium for whether PYEMPTYP codes map cleanly onto \"contractual\" the way HR means it colloquially — that mapping goes through PYCODMAS and has not been confirmed."),

    _case(62, "What training has Mohammad Nazim Ullah done, and has he been sent abroad for anything?", """
WITH target_employee AS (
    SELECT PYEMPCDE, PYEMPNAM
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER('Mohammad Nazim Ullah')
)
SELECT
    te.PYEMPNAM                            AS employee_name,
    tr.PYCRSTYP                            AS course_type,
    tr.PYCRSDES                            AS course_code,
    tr.PYCRSPLC                            AS location,
    tr.PYSTRDTE                            AS start_date,
    tr.PYENDDTE                            AS end_date,
    tr.PYOBTMRK || '/' || tr.PYTOTMRK      AS marks,
    CASE
        WHEN UPPER(tr.PYCRSPLC) NOT LIKE '%DHAKA%'
         AND tr.PYCRSPLC IS NOT NULL
        THEN 'Yes'
        ELSE 'No'
    END                                     AS looks_like_overseas_or_out_of_town
FROM target_employee te
JOIN PYTRNBAK tr
    ON tr.PYEMPCDE = te.PYEMPCDE
ORDER BY tr.PYSTRDTE
""", "adhoc", doc_grade="", tags=['empty-by-data', 'bind-parameterised', 'question-parameterised', 'reference-questionable', 'confidence:high-low'],
          note="Confidence: High for pulling the right rows; Low on the \"overseas\" flag — it's a crude text heuristic on PYCRSPLC (not-Dhaka-implies-overseas), not a real classification. PYCRSTYP='O' is the more trustworthy signal where populated."),

    _case(63, "Which employees have never had any formal training on record?", """
SELECT
    e.PYEMPCDE          AS employee_code,
    e.PYEMPNAM           AS employee_name,
    e.PYJOINDT            AS date_joined
FROM PYEMPMAS e
LEFT JOIN PYTRNBAK tr
    ON tr.PYEMPCDE = e.PYEMPCDE
WHERE e.PYCOMCDE = '200'
  AND e.PYSTATUS IN ('ST001', 'ST008')
  AND tr.PYEMPCDE IS NULL
ORDER BY e.PYJOINDT
""", "adhoc", doc_grade="", tags=['reference-questionable', 'code-domain:ST', 'confidence:medium'],
          note="Confidence: Medium. The LEFT JOIN + IS NULL pattern is sound. What's unconfirmed is whether PYSTATUS = 'A' is really the active-employee code in this schema — it's inferred from the column name, not a verified code list (the PYCODMAS 'ST'-domain pattern with PYDOPPRO='Y', used in cases 34/38 above, is the verified way to do this and should probably replace this filter)."),

    _case(64, "Is Mohammad Nazim Ullah's salary currently on hold, and since when?", """
WITH target_employee AS (
    SELECT PYEMPCDE, PYEMPNAM
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER('Mohammad Nazim Ullah')
)
SELECT
    te.PYEMPNAM             AS employee_name,
    sh.PYHOLFLG               AS hold_type,
    sh.PYEFFDTE                AS held_since,
    sh.PYEXPDTE                  AS held_until,
    CASE WHEN sh.PYEXPDTE IS NULL THEN 'Yes — open-ended' ELSE 'No — has an end date' END
                                    AS is_indefinite_hold
FROM target_employee te
JOIN PYSALHLD sh
    ON sh.PYEMPCDE = te.PYEMPCDE
WHERE sh.PYEFFDTE <= SYSDATE
  AND (sh.PYEXPDTE IS NULL OR sh.PYEXPDTE >= SYSDATE)
ORDER BY sh.PYEFFDTE DESC
""", "adhoc", doc_grade="", tags=['empty-by-data', 'bind-parameterised', 'question-parameterised', 'confidence:high'],
          note="Confidence: High. This is the exact pattern documented against real PYSALHLD data (~140 rows, 2015-present). The soft spot: what distinguishes hold type H from S beyond an observed pattern (S tends to have an end date, H tends to stay open) is not a confirmed business definition — surface both the flag and the dates."),

    _case(65, "How many employees company-wide currently have their salary on hold?", """
SELECT COUNT(DISTINCT PYEMPCDE) AS employees_currently_on_hold
FROM PYSALHLD
WHERE PYEFFDTE <= SYSDATE
  AND (PYEXPDTE IS NULL OR PYEXPDTE >= SYSDATE)
""", "adhoc", doc_grade="", tags=['confidence:high'],
          note="Confidence: High — a simple count on a verified pattern."),

    _case(66, "What tax bracket is Mohammad Nazim Ullah in, based on their pay?", """
WITH target_employee AS (
    SELECT
        PYEMPCDE,
        PYEMPNAM,
        PYEMPSEX,
        PYEMPDOB,
        PYBASPAY * 12 AS approx_annual_income
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER('Mohammad Nazim Ullah')
),
employee_age AS (
    SELECT te.*, TRUNC(MONTHS_BETWEEN(SYSDATE, te.PYEMPDOB) / 12) AS age
    FROM target_employee te
)
SELECT
    ea.PYEMPNAM                AS employee_name,
    ea.approx_annual_income,
    slab.PYSERIAL               AS slab_number,
    slab.PYLWERSL                 AS slab_lower_bound,
    slab.PYUPERSL                   AS slab_upper_bound,
    slab.PYSLPPER                     AS tax_percent_in_this_slab
FROM employee_age ea
JOIN PYTXSLST slab
    ON  slab.PYTAXSEX = ea.PYEMPSEX
    AND (slab.PYTAXAGE IS NULL OR ea.age >= slab.PYTAXAGE)
    AND slab.PYEFFDTE <= SYSDATE
    AND (slab.PYEXPDTE IS NULL OR slab.PYEXPDTE >= SYSDATE)
    AND ea.approx_annual_income BETWEEN slab.PYLWERSL AND slab.PYUPERSL
ORDER BY slab.PYSERIAL
""", "adhoc", doc_grade="", tags=['bind-parameterised', 'question-parameterised', 'reference-questionable', 'confidence:low-medium'],
          note="Confidence: Low-Medium. The slab-matching mechanics (gender + age-threshold + income-range) are verified against real PYTXSLST data. What's weak is the income figure feeding into it — PYBASPAY * 12 is not a real taxable-income calculation, it ignores allowances, exemptions (PYTXDSMS/PYTXDSPB), and investment rebates (PYTXREBT). This is the weakest query in the entire golden set, flagged deliberately rather than smoothed over."),

    _case(67, "How much tax did the company remit to the tax authority in a given year?", """
SELECT
    S_TAXYAR             AS salary_year,
    COUNT(*)               AS number_of_payments,
    SUM(TXPDAMNT)             AS total_tax_paid
FROM PYTXPMTR
WHERE S_TAXYAR = '2023'
GROUP BY S_TAXYAR
""", "adhoc", doc_grade="", tags=['bind-parameterised', 'question-parameterised', 'confidence:high'],
          note="Confidence: High — a straightforward aggregation, columns verified against real data."),

    _case(68, "What leave types is Mohammad Nazim Ullah even eligible to apply for, under their assigned leave rule?", """
WITH target_employee AS (
    SELECT PYEMPCDE, PYEMPNAM, PYLEVRUL
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER('Mohammad Nazim Ullah')
)
SELECT
    te.PYEMPNAM              AS employee_name,
    te.PYLEVRUL                AS leave_rule_code,
    def.PYLEVCDE                 AS permitted_leave_code,
    def.PYNEGCHK                   AS blocks_negative_balance,
    def.PYLNKLEV                     AS falls_back_to_leave_code
FROM target_employee te
JOIN PYLEVDEF def
    ON def.RULECODE = te.PYLEVRUL
   AND def.COMPCODE = '200'
ORDER BY def.PYLEVCDE
""", "adhoc", doc_grade="", tags=['bind-parameterised', 'question-parameterised', 'reference-questionable', 'code-domain:LV', 'confidence:medium'],
          note="Confidence: Medium. The join (PYEMPMAS.PYLEVRUL to PYLEVDEF.RULECODE) is inferred from the column names and the fact both are numeric rule codes — there is no real employee row and real PYLEVDEF row confirmed to line up together (PYLEVDEF only has 4 rows for one rule in the data seen so far). Same caveat as elsewhere: PYLEVCDE here is a raw code (LV001 etc.), not a friendly name."),
    _case(69, "How many working days was employee 000161 scheduled for in 2023, how many was she present, and what is her attendance rate?", """
WITH p AS (
  SELECT '000161' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
work_days AS (
  SELECT k.d, e.PYEMPCDE AS emp
  FROM days k
  JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = (SELECT emp FROM p)
  WHERE k.d >= TRUNC(e.PYJOINDT)
    AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
),
punch_days AS (
  SELECT DISTINCT TRUNC(LOGDTIME) AS d
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
)
SELECT
  COUNT(*) AS scheduled_days,
  SUM(CASE WHEN w.d IN (SELECT d FROM punch_days)
             OR EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x
                        WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = w.emp
                          AND w.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
           THEN 1 ELSE 0 END) AS present_days
FROM work_days w
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N1 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 245 / 180. Never add to nl_query_examples."),
    _case(70, "How many days was employee 000030 late in 2024, and how many late hours did that add up to?", """
WITH p AS (
  SELECT '000030' AS emp FROM dual
),
days AS (
  SELECT DATE '2024-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 366
),
work_days AS (
  SELECT k.d, e.PYEMPCDE AS emp, s.PYLATTIM, s.PYSTRTIM
  FROM days k
  JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = (SELECT emp FROM p)
  JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
                 AND k.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
  WHERE k.d >= TRUNC(e.PYJOINDT)
    AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
),
punches AS (
  SELECT TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2024-01-01' AND LOGDTIME < DATE '2025-01-01'
  GROUP BY TRUNC(LOGDTIME)
)
SELECT
  COUNT(*) AS late_days,
  ROUND(SUM((pu.first_punch - (w.d + TO_NUMBER(SUBSTR(w.PYSTRTIM, 1, 2)) / 24
                                   + TO_NUMBER(SUBSTR(w.PYSTRTIM, 3, 2)) / 1440)) * 24), 2) AS late_hours
FROM work_days w
JOIN punches pu ON pu.d = w.d
WHERE pu.first_punch > w.d + TO_NUMBER(SUBSTR(w.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(w.PYLATTIM, 3, 2)) / 1440
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x
                  WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = w.emp
                    AND w.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m
                  WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = w.emp AND TRUNC(m.PYOUTTIM) = w.d)
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N2 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 84 / 83.76. Never add to nl_query_examples."),
    _case(71, "On how many days did employee 000030 stay after 7 PM and after 9 PM in 2024, and how many overtime hours did that add up to?", """
WITH p AS (
  SELECT '000030' AS emp FROM dual
),
daily AS (
  SELECT TRUNC(LOGDTIME) AS d, MAX(LOGDTIME) AS last_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2024-01-01' AND LOGDTIME < DATE '2025-01-01'
  GROUP BY TRUNC(LOGDTIME)
)
SELECT
  SUM(CASE WHEN dl.last_punch > dl.d + 19 / 24 THEN 1 ELSE 0 END) AS days_after_7pm,
  SUM(CASE WHEN dl.last_punch > dl.d + 21 / 24 THEN 1 ELSE 0 END) AS days_after_9pm,
  ROUND(SUM(CASE WHEN dl.last_punch > dl.d + 19 / 24
                 THEN (dl.last_punch - (dl.d + TO_NUMBER(SUBSTR(s.PYENDTIM, 1, 2)) / 24
                                             + TO_NUMBER(SUBSTR(s.PYENDTIM, 3, 2)) / 1440)) * 24
                 ELSE 0 END)) AS overtime_hours
FROM daily dl
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND dl.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N3 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 154 / 18 / 323. Never add to nl_query_examples."),
    _case(72, "List all employees who stayed after 9 PM on more than 5 days in 2023.", """
WITH daily_last AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MAX(LOGDTIME) AS last_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
)
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS days_after_9pm
FROM daily_last lp
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = lp.emp
WHERE lp.last_punch > lp.d + 21 / 24
GROUP BY e.PYEMPCDE, e.PYEMPNAM
HAVING COUNT(*) > 5
ORDER BY days_after_9pm DESC
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N4 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 22 rows. Never add to nl_query_examples."),
    _case(73, "Who were the 10 employees most often late in 2023?", """
WITH daily_first AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
)
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS late_days
FROM daily_first f
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = f.emp
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND f.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
WHERE f.first_punch > f.d + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND f.d >= TRUNC(e.PYJOINDT)
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR f.d <= TRUNC(e.PYSTDATE))
  AND TO_CHAR(f.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = f.d)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                  AND x.EMPLOYEE_CODE = f.emp AND f.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200'
                  AND m.PYEMPCDE = f.emp AND TRUNC(m.PYOUTTIM) = f.d)
GROUP BY e.PYEMPCDE, e.PYEMPNAM
ORDER BY late_days DESC, e.PYEMPCDE
FETCH FIRST 10 ROWS ONLY
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N5 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 10 rows, first 000203 = 154. Never add to nl_query_examples."),
    _case(74, "How many employees had at least one absence in 2024?", """
WITH days AS (
  SELECT DATE '2024-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 366
),
punch_days AS (
  SELECT DISTINCT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2024-01-01' AND LOGDTIME < DATE '2025-01-01'
),
absent_days AS (
  SELECT e.PYEMPCDE AS emp, k.d
  FROM PYEMPMAS e
  JOIN days k ON k.d >= TRUNC(e.PYJOINDT)
             AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
  WHERE e.PYCOMCDE = '200'
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
    AND NOT EXISTS (SELECT 1 FROM punch_days pd WHERE pd.emp = e.PYEMPCDE AND pd.d = k.d)
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                    AND x.EMPLOYEE_CODE = e.PYEMPCDE AND k.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
    AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l WHERE l.PYCOMCDE = '200'
                    AND l.PYEMPCDE = e.PYEMPCDE AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
)
SELECT COUNT(DISTINCT emp) AS employees_with_absence
FROM absent_days
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N6 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 52. Never add to nl_query_examples."),
    _case(75, "How many days was employee 000161 on leave in 2023 (any leave type)?", """
WITH p AS (
  SELECT '000161' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
)
SELECT
  NVL(SUM(CASE WHEN TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
            AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
           THEN 1 ELSE 0 END), 0) AS leave_working_days,
  COUNT(*) AS leave_calendar_days
FROM days k
WHERE EXISTS (SELECT 1 FROM PYLEVAPR l
              WHERE l.PYCOMCDE = '200' AND l.PYEMPCDE = (SELECT emp FROM p)
                AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N7 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 65 / 87. Never add to nl_query_examples."),
    _case(76, "How many days of annual, medical, casual and special leave did employee 000161 take in 2023, and what is her leave utilisation?", """
WITH p AS (
  SELECT '000161' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
leave_days AS (
  SELECT DISTINCT l.PYLEVCDE AS leave_type, k.d
  FROM days k
  JOIN PYLEVAPR l ON l.PYCOMCDE = '200' AND l.PYEMPCDE = (SELECT emp FROM p)
                 AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
  -- working days only (2023 report). Delete these two lines to count calendar days (2024 report):
  WHERE TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
)
SELECT
  SUM(CASE WHEN leave_type = 'LV001' THEN 1 ELSE 0 END) AS annual_leave,
  SUM(CASE WHEN leave_type = 'LV003' THEN 1 ELSE 0 END) AS medical_leave,
  SUM(CASE WHEN leave_type = 'LV013' THEN 1 ELSE 0 END) AS casual_leave,
  SUM(CASE WHEN leave_type = 'LV002' THEN 1 ELSE 0 END) AS special_leave,
  SUM(CASE WHEN leave_type IN ('LV001', 'LV003', 'LV013', 'LV002') THEN 1 ELSE 0 END) AS total_leave,
  ROUND(SUM(CASE WHEN leave_type IN ('LV001', 'LV003', 'LV013', 'LV002') THEN 1 ELSE 0 END) / 44 * 100, 2) AS leave_utilization_pct
FROM leave_days
""", "hard", doc_grade="",
          tags=['source:excel_verified', 'rules_derived_from'], timeout_s=180,
          note="Added 2026-10-18 from Attendance_Queries_Verified_Against_Excel.md N8 (checked against HR's attendance Excel). The query rules were written from these cases, so report them separately (tag rules_derived_from). Values from the verification run: 7, 0, 14, 0, 21, 47.73. Never add to nl_query_examples."),
]

def cases_for(
    *,
    category: str | None = None,
    exclude_tags: set[str] | None = None,
    only_ids: set[str] | None = None,
    include_excluded: bool = False,
) -> list[dict]:
    """
    Same contract as ekyc_golden.cases_for, plus: cases tagged `excluded`
    (no verifiable reference, or — new in this revision — bind-parameterised
    and not directly executable) are dropped unless `include_excluded` — they
    cannot be scored, and running them only costs time.
    """
    out = GOLDEN_CASES
    if not include_excluded:
        out = [c for c in out if "excluded" not in c["tags"]]
    if category:
        out = [c for c in out if c["category"] == category]
    if only_ids:
        out = [c for c in out if c["id"] in only_ids]
    if exclude_tags:
        out = [c for c in out if not (set(c["tags"]) & exclude_tags)]
    return list(out)


CATEGORIES = ("easy", "medium", "hard", "real-world", "attendance - Extremely Difficult", "adhoc")

# Import-time sanity checks, mirroring ekyc_golden.py.
assert len({c["id"] for c in GOLDEN_CASES}) == len(GOLDEN_CASES), "duplicate case id"
assert {c["category"] for c in GOLDEN_CASES} <= set(CATEGORIES)
assert all(c["trap_objects"] for c in GOLDEN_CASES if c["grade_kind"] == "caveat"), \
    "every caveat case must name its trap objects"
# Tier 4 "Traps" (the only caveat-graded cases) was removed entirely in the
# 2026-09-30 document revision, so there are no caveat cases left.
assert len([c for c in GOLDEN_CASES if c["grade_kind"] == "caveat"]) == 0
assert len(GOLDEN_CASES) == 76, "expected 76 cases (H01-H68 + the 2026-10-18 H69-H76)"
