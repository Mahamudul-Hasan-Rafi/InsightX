"""
scripts/seed_orbhrm_dialect.py
───────────────────────────────
Seed the curated SQL dialect for the ORBHRM (HR Database) datasource, and
repair the four PYCODMAS relationship rows whose join override is NULL.

    cd api
    python -m scripts.seed_orbhrm_dialect --dry-run
    python -m scripts.seed_orbhrm_dialect --apply

WHY THE JOIN OVERRIDES ARE PART OF *THIS* SCRIPT
────────────────────────────────────────────────
Writing the dialect alone would make the prompt WORSE, not better. The
"Join Relationships" block is rendered from `table_relationships`, and on this
datasource all four PYEMPMAS->PYCODMAS rows carry `join_condition IS NULL`, so
that block prints the bare column pair:

    ORBHRM.PYEMPMAS.PYDIVCDE = ORBHRM.PYCODMAS.PYSOFCDE      <- matches 0 rows

Adding a prose rule that says to concatenate, while leaving that line in place,
hands the model two contradictory joins in one prompt and leaves it to choose.
The 2026-10-18 datasource review called this out directly: do not leave verified
relationship overrides empty while adding contradictory joins in prose.

So the override and the prose ship together, saying the same thing, and the
override is what the retrieval layer can later derive code-domain grounding
from — prose cannot be derived from.

WHAT THIS SCRIPT DELIBERATELY DOES NOT SEED
───────────────────────────────────────────
Business policy the DATA cannot establish, per the same review:
  * "rejected means cancelled"      - distinct workflow states
  * "approved means closed only"    - SETTLED 2026-10-18: approved is
                                      PYLEVSTS IN ('APR','CLO'), both states
  * "sick leave always means LV003" - recorded as a reporting note with its
                                      exceptions preserved, not as a synonym
The dialect states what was measured and asks for confirmation where the
measurement does not settle the question. A curated default that silently
picks one reading is exactly the failure this whole effort is meant to remove.

EVIDENCE
────────
Every number below was measured against 10.11.204.76:1525/orbhrm on
2026-10-18 and independently reproduced by eval/orbhrm_dialect_audit.py
(45 read-only checks, artifacts/dialect-review-2026-10-18/orbhrm-audit.json).
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import text

from app.db.session import AsyncSessionLocal

# HR Database -> 10.11.204.76:1525/orbhrm, schema ORBHRM.
# NOT "HR Test DB Dump" (10.11.204.205), which is a different physical
# database and already carries its own join overrides.
DATASOURCE_ID = "4a969ece-60be-44fd-a011-3d388d3dabc5"
TENANT_ID     = "InsightX"
SCHEMA_NAME   = "ORBHRM"
VERSION       = 10
UPDATED_BY    = "seed_orbhrm_dialect.py v10 (repair an orphaned sentence from the v7 edit)"


# ─────────────────────────────────────────────────────────────────────────────
# A. Engine-syntax addendum — facts true of THIS database, appended to (never
#    replacing) the shared Oracle notes.
# ─────────────────────────────────────────────────────────────────────────────
SYNTAX_NOTES = """\
  - ORBHRM identifiers are UPPERCASE. All 239 tables and views in this schema
    carry uppercase names (verified 2026-10-18), so ORBHRM.PYEMPMAS unquoted
    and "ORBHRM"."PYEMPMAS" are equivalent. Never lowercase a name here.
  - Filter dates on real per-day columns: PYATNDTE, PYAPPDTE, PYFRMDTE,
    PYENDDTE, PYJOINDT. PYSALYER labels a payroll period, not a calendar day."""


# ─────────────────────────────────────────────────────────────────────────────
# B. Datasource rules — the semantic layer.
# ─────────────────────────────────────────────────────────────────────────────
BUSINESS_RULES = """\
THE FOUR MISTAKES THAT PRODUCE A WRONG NUMBER ON THIS DATABASE
Each of these runs cleanly, returns a plausible figure and raises nothing.
They are listed first because they are the ones that actually happen.

1. PYLEVSTS = 'APR' for "approved". Approved is PYLEVSTS IN ('APR','CLO').
   Approved applications for 2022 are 1,585 with IN and ZERO with = 'APR'.
2. A PYCODMAS join without PYCOMCDE = '999'. The same code carries a
   different label in another company's vocabulary, so the query returns the
   WRONG NAME rather than an error.
3. Filtering leave on PYAPRDTE. It is populated on 23% of rows: 147 where
   PYAPPDTE gives 1,585. Use PYAPPDTE for applications, PYFRMDTE for leave
   taken.
4. Counting PYEMPMAS without PYSTATUS for a CURRENT headcount question. The
   master is historical - 336 of its 511 rows are resigned.

Every one of the four is explained with its evidence further down. If this
list and the detail below ever disagree, the detail below is the authority.

HOW TO USE THESE RULES
These rules constrain WHICH rows, codes and joins are correct. They do not
change the shape of the result: where a rule says to state, report or disclose
something, that belongs in the written answer, not as an extra SELECT column.
They also do not argue for a narrower projection - a question asking for a
share or a percentage still warrants the underlying count beside it.

These rules are measured facts about this database. A filter they require -
PYCOMCDE = '999' on a PYCODMAS lookup especially - is a correctness condition,
not an unrequested restriction, and must not be removed on review.

DECODING CODES (PYCODMAS)
PYCODMAS is one discriminated lookup table: PYHDRCDE is the domain, PYSOFCDE
the code within that domain, PYCODDES the label. The shared lookup vocabulary
is company 999 (9,974 rows across 76 domains), where domain+code is unique.

Scope every lookup join with PYCODMAS.PYCOMCDE = '999'. This is not only about
duplicate rows - the same code carries a DIFFERENT LABEL in another company's
vocabulary, so an unscoped join silently returns the wrong name:
    DG009  = WEB DEVELOPER (999)    vs  ASSISTANT OFFICER (200)
    DG010  = SENIOR OFFICER (999)   vs  ASSISTANT OFFICER (CASH) (200)
    DG011  = ASST. TECHNICIAN (999) vs  ASSISTANT OFFICER (FD) (200)
    DV0302 = OCAS (999)             vs  Netspark (company 0)
Employee-master codes are the company-999 vocabulary. If a question names a job
title or division that exists only under another company's vocabulary, say the
label was not found in the employee vocabulary rather than matching it.

Each referencing column has its OWN declared format. Verified across all 511
employee-master and all 16,817 leave-detail rows:

  Concatenated - join on PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = <column>:
    PYEMPMAS.PYDIVCDE (DV)   PYDESCDE (DG)   PYGRDCDE (GR)   PYCATCDE (CT)
    PYEMPMAS.PYSTATUS (ST)   PYEMPTYP (TY)
    PYLEVDTL.PYLEVCDE (LV)   PYDEPCDE (DV)   PYDGSCDE (DG)

  Bare code - join on PYCODMAS.PYSOFCDE = <column> with an explicit
  PYCODMAS.PYHDRCDE for the domain:
    PYEMPMAS.PYEMPSEX (SX: M, F, B)

Use the format declared for the column you are decoding. Applying the wrong
one matches zero rows and returns an empty answer rather than an error, so it
cannot be detected after the fact.

COLUMNS THAT LOOK RIGHT AND ARE NOT
PYEMPMAS.PYDEPCDE holds the single value '201' in all 511 rows and matches no
PYCODMAS entry; it does not identify a department in this snapshot. Division
for an employee is PYEMPMAS.PYDIVCDE. Note that PYLEVDTL.PYDEPCDE is
a DIFFERENT column that DOES decode - despite the name it holds DV
division codes and resolves all 16,817 leave rows.
PYEMPMAS.PYDIVCOD is NOT the division name despite the name. It holds 6
distinct values that are locations (BARISHAL and similar). A division named in
a question is resolved through PYDIVCDE and the DV domain, never by matching
PYDIVCOD.
PYEMPMAS.CONTRTYP is NULL in all 511 rows and carries no information; there is
no PYCONTRTYP column at all. Employment type is PYEMPTYP, decoded with the TY
domain - contract staff are PYEMPTYP = 'TY002'.

HEADCOUNT
PYEMPMAS is a HISTORICAL master, not a list of current staff. 511 rows:
PYSTATUS ST004 RESIGNED 336, ST001 ACTIVE 164, ST010 ON HOLD 6,
ST005 TERMINATED 3, ST008 NEW JOINED 2.
When the question asks for a CURRENT TOTAL of staff and nothing else - "how
many employees are there", "what is our headcount" - filter
PYSTATUS = 'ST001'.

That is a default for that ONE question shape, not a filter to add elsewhere.
Do NOT apply it to: a breakdown, distribution, ranking or per-group count by
division, designation, grade, gender or any other dimension; employee-master
inventory questions; questions about former or resigned employees; historical
attendance or leave; or any count for a past period. If the question does not
ask for a current total, leave PYSTATUS alone.
A review of this query must not ADD this filter to SQL whose question did not
ask for a current total - a missing PYSTATUS condition is only a defect for
that one question shape.

LEAVE SOURCE
PYLEVDTL is the authoritative table for every leave question - applications,
leave taken, counts, breakdowns, status filters and date filters alike (owner
decision, 2026-10-18).
Do NOT answer a leave question from PYLEVAPR. It carries no status column at
all, so "approved", "cancelled" or "taken" cannot be expressed against it and a
count from it silently mixes every workflow state. Measured on the same
questions, the two tables disagree: medical leave in 2024 is 211 in PYLEVDTL
and 172 in PYLEVAPR.

LEAVE DATES - WHICH COLUMN TO FILTER ON
PYLEVDTL carries several dates and they are not interchangeable:
  PYAPPDTE  date the application was made   16,817 of 16,817 rows populated
  PYFRMDTE  date the leave starts           16,817 of 16,817 rows populated
  PYAPRDTE  date it was approved             3,854 of 16,817 rows (23%)
Use PYAPPDTE for a question about APPLICATIONS in a period - "how many leave
applications in 2022", "applications by division last year".
Use PYFRMDTE for a question about LEAVE TAKEN or absence during a period -
"how much leave did X take in 2023", "who was on leave in April".
NEVER filter on PYAPRDTE. It is populated for under a quarter of rows, so a
filter on it silently discards the rest and returns a plausible small number:
approved applications in 2022 are 1,585 by PYAPPDTE and 147 by PYAPRDTE.

DIVISION FOR A LEAVE QUESTION
Group by PYLEVDTL.PYDEPCDE - the division recorded on the application itself,
populated on all 16,817 rows and decoded with the DV domain. That is the
division the employee was in when they applied, which is what a report about a
past period needs. Joining through PYEMPMAS instead substitutes the employee's
CURRENT division and changes the answer: approved applications by division for
2022 is 25 groups by PYDEPCDE and 44 through the employee master.

RETURN LABELS, NOT RAW CODES
When a question asks to list or break down BY a coded attribute - gender,
division, designation, grade, category, leave type, employment type - decode it
through PYCODMAS and return the LABEL. "M" and "F" are not an answer to "break
down employees by gender"; MALE and FEMALE are.

Small domains listed in full so no literal has to be guessed. THIS LIST IS
EXHAUSTIVE: TY, SX and CT are the ONLY domains whose code values appear
anywhere in these rules. For ANY other coded column - designation (DG, 792
values), division (DV, 376), grade (GR, 48), leave type (LV, 16), status (ST,
10) - you have NOT been given the codes. Resolve those by JOINING PYCODMAS and
matching PYCODDES on the label; never write a literal for them. A guessed code
is rejected before execution and the question goes unanswered.

Listed in full:
  TY employment type - 001 REGULAR, 002 CONTRACT
  SX gender (BARE code, no concatenation) - M MALE, F FEMALE, B BOTH
  CT category - 001 EXECUTIVE, 002 OFFICER, 003 SUPPORT STAFF

LEAVE TYPE
PYLEVDTL.PYLEVCDE carries LV-domain codes and resolves all 15,517 of its
non-null values. 1,300 of 16,817 rows have it NULL, so a leave-type breakdown
built on PYLEVCDE alone silently omits those records - report the unclassified
count alongside the breakdown, or state the exclusion.
PYLEVTYP holds a different, inconsistent vocabulary (CL001, EL001, SL001,
QL001, and sometimes an LV code). Do not substitute it for PYLEVCDE and do not
treat it as a fallback: no reconciliation rule between the two is approved.

LEAVE STATUS (PYLEVDTL.PYLEVSTS), all companies, measured 2026-10-18:
  CLO 15,819   CAN 643   RAS 332 (raised/submitted)   APR 23
"Taken", "availed" and "completed" mean CLO alone.
"APPROVED" IS NOT 'APR' ALONE. Writing PYLEVSTS = 'APR' is the single most
damaging mistake available on this table: approved applications for 2022 are
1,585 with IN ('APR','CLO') and ZERO with = 'APR'. The query runs, returns 0,
and reads as "there were none". Always use PYLEVSTS IN ('APR','CLO').
"APPROVED" means PYLEVSTS IN ('APR','CLO') - both states have passed approval;
CLO has additionally been completed, APR has not yet closed. This is the
organisation's confirmed definition (owner decision, 2026-10-18), not an
inference from the counts.
This column has no separate rejected state. Do not map "rejected" onto CAN -
cancellation and rejection are different outcomes. If a question asks for
rejected applications, say the schema records no rejection state.

SICK LEAVE
LV003 is labelled MEDICAL LEAVE and carries 299 applications. LV004 (SICK
LEAVE WITH HALF PAY) and LV005 (SICK LEAVE WITHOUT PAY) are defined but hold
no records in this snapshot. For an unqualified "sick leave" request, say which
code the answer used. An explicit half-pay or unpaid sick-leave request must
still use LV004 or LV005 - a code with no records is not an invalid code.

ATTENDANCE
PYATNYER is daily attendance: 352,868 rows, 2015-01-01 to 2025-02-16, with 0/1
flags - PYPRESEN present, PYLATEFL late, PYEARLEX early exit, PYONLEAV on
leave, PYHOLDAY holiday, PYABSENT absent.
It is NOT one row per employee per day: 122 (employee, date) groups hold two
rows each. Count DAYS with COUNT(DISTINCT TRUNC(PYATNDTE)) and RECORDS with
COUNT(*), and say which the answer reports.
PYATNYER.PYDIVCDE is the division recorded at the time and is non-null in
250,594 rows (~71%); PYEMPMAS.PYDIVCDE is the current division. Choose by
whether the question is about the past or about now.

COVERAGE LIMITS
PYLATDTL coverage ends in November 2023 (latest start 2023-11-01, latest close
2023-11-30) while PYATNYER runs to 2025-02-16. For any later period, late
arrivals come from PYATNYER.PYLATEFL.
PYEMPMAS.PYBASPAY is 1 in all 511 rows and cannot support meaningful salary
analysis in this snapshot. Report that limitation rather than a computed
figure; any other salary source requires separate verification."""


# ─────────────────────────────────────────────────────────────────────────────
# The four relationship rows whose join override is NULL on this datasource.
# Each condition is the one measured to resolve all 511 employee rows exactly
# once; the bare column pair currently rendered resolves none.
# ─────────────────────────────────────────────────────────────────────────────
def _lookup_condition(column: str, domain: str) -> str:
    return (
        f"ORBHRM.PYCODMAS.PYHDRCDE || ORBHRM.PYCODMAS.PYSOFCDE "
        f"= ORBHRM.PYEMPMAS.{column} "
        f"AND ORBHRM.PYCODMAS.PYHDRCDE = '{domain}' "
        f"AND ORBHRM.PYCODMAS.PYCOMCDE = '999'"
    )


JOIN_OVERRIDES: list[tuple[str, str, str]] = [
    # (from_column, domain, human label)
    ("PYDIVCDE", "DV", "division"),
    ("PYDESCDE", "DG", "designation"),
    ("PYGRDCDE", "GR", "grade"),
    ("PYCATCDE", "CT", "category"),
]


async def main(apply: bool) -> int:
    async with AsyncSessionLocal() as db:
        ds = (await db.execute(
            text("SELECT name, default_schema, host, port, database_name "
                 "FROM datasources WHERE id = CAST(:ds AS uuid) AND tenant_id = :tid"),
            {"ds": DATASOURCE_ID, "tid": TENANT_ID},
        )).mappings().fetchone()
        if ds is None:
            print(f"ERROR: datasource {DATASOURCE_ID} not found for tenant {TENANT_ID}.")
            return 2
        print(f"Target : {ds['name']} -> {ds['host']}:{ds['port']}/{ds['database_name']} "
              f"schema={ds['default_schema']}")
        print(f"Dialect: {len(SYNTAX_NOTES)} syntax chars, "
              f"{len(BUSINESS_RULES)} rule chars, version {VERSION}")

        # ── Relationship overrides ──────────────────────────────────────────
        print("\nJoin overrides (table_relationships.join_condition):")
        for column, domain, label in JOIN_OVERRIDES:
            row = (await db.execute(
                text("""
                    SELECT id, join_condition FROM table_relationships
                    WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
                      AND UPPER(schema_name) = :schema
                      AND UPPER(from_table) = 'PYEMPMAS' AND UPPER(from_column) = :col
                      AND UPPER(to_table)   = 'PYCODMAS'
                """),
                {"ds": DATASOURCE_ID, "tid": TENANT_ID, "schema": SCHEMA_NAME, "col": column},
            )).mappings().fetchone()
            if row is None:
                print(f"  {column:<10} ({label:<11}) SKIP  - no relationship row")
                continue
            if row["join_condition"]:
                print(f"  {column:<10} ({label:<11}) KEEP  - already set, not overwritten")
                continue
            print(f"  {column:<10} ({label:<11}) {'SET  ' if apply else 'WOULD SET'}")
            if apply:
                await db.execute(
                    text("UPDATE table_relationships SET join_condition = :cond "
                         "WHERE id = :rid"),
                    {"cond": _lookup_condition(column, domain), "rid": row["id"]},
                )

        # ── Dialect upsert ──────────────────────────────────────────────────
        existing = (await db.execute(
            text("SELECT version FROM datasource_dialects "
                 "WHERE datasource_id = CAST(:ds AS uuid) AND UPPER(schema_name) = :schema"),
            {"ds": DATASOURCE_ID, "schema": SCHEMA_NAME},
        )).scalar()
        print(f"\nDialect row: {'UPDATE from v' + str(existing) if existing else 'INSERT new'}")

        if apply:
            await db.execute(
                text("""
                    INSERT INTO datasource_dialects
                        (datasource_id, tenant_id, schema_name, syntax_notes,
                         business_rules, version, updated_by, is_active)
                    VALUES
                        (CAST(:ds AS uuid), :tid, :schema, :syntax, :rules,
                         :version, :by, TRUE)
                    ON CONFLICT (datasource_id, schema_name) DO UPDATE SET
                        syntax_notes   = EXCLUDED.syntax_notes,
                        business_rules = EXCLUDED.business_rules,
                        version        = EXCLUDED.version,
                        updated_by     = EXCLUDED.updated_by,
                        is_active      = TRUE,
                        updated_at     = NOW()
                """),
                {"ds": DATASOURCE_ID, "tid": TENANT_ID, "schema": SCHEMA_NAME,
                 "syntax": SYNTAX_NOTES, "rules": BUSINESS_RULES,
                 "version": VERSION, "by": UPDATED_BY},
            )
            await db.commit()
            print("\nAPPLIED.")
            print("NOTE: the generation context is cached per datasource — bump the "
                  "context version or wait for the TTL before measuring.")
        else:
            print("\nDRY RUN — nothing written. Re-run with --apply.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="write the changes (default is a dry run)")
    parser.add_argument("--dry-run", action="store_true", help="explicit no-op default")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(apply=args.apply)))
