"""
eval/curation/approve_code_domain_labels.py
───────────────────────────────────────────
Give all 76 PYCODMAS code domains an APPROVED human label, then re-embed them.

    cd api
    python -m eval.curation.approve_code_domain_labels            # dry run
    python -m eval.curation.approve_code_domain_labels --apply

WHY THE LABEL IS NOT COSMETIC
─────────────────────────────
`rendering.domain_heading` only ever prints an APPROVED label, falling back to
"PYHDRCDE=LV (unlabelled)". That made the label look like a title — but a
domain's embedded document is built from the same metadata, so the label is
also the primary SEMANTIC SIGNAL the retriever matches a question against.

MEASURED 2026-10-22, with grounding on and all 76 domains unlabelled:

    "Who are the executives?"                        -> 0 domains retrieved
    "How many medical leave applications ...?"        -> 0 domains retrieved
    "What's our headcount by designation?"            -> 1 domain, and it was XX

CT holds EXECUTIVE / OFFICER / SUPPORT STAFF and LV holds the leave types, so
both should have matched easily. They did not, because with no label the
document is a bare list of up to 120 code values and the question's own words
("executives", "designation") never appear in it. XX matched instead — a
meta-domain whose values are literally the NAMES of the other domains, which is
exactly the text a vague question looks most like.

So these labels are what makes grounding work at all, not decoration.

LABELS ARE READ OFF THE DATA, NOT GUESSED
─────────────────────────────────────────
Each label below was written after looking at that domain's actual values. Two
worth calling out because the obvious name would be wrong:

  * GR is NOT "grade" despite PYEMPMAS.PYGRDCDE and the dialect's wording. Its
    values are ADMIN, STELAR, HIKMAH, ORBITS-HR alongside SOFTWARE ENGINEERING
    — team/product groups. Labelled accordingly.
  * XX is a CATALOGUE of the other domains' names ("ADVANCE HEADER CODE",
    "TYPE OF EMPLOYEE HEADER"). Labelling it honestly as meta is what should
    stop it winning unrelated questions.

`label_status` is set to 'approved' because a human wrote these from the data.
No LLM proposal was involved, so nothing unreviewed can reach a prompt.
"""
from __future__ import annotations

import argparse
import asyncio

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"

LABELS: dict[str, str] = {
    # people and organisation
    "DG": "Designations (job titles)",
    "JB": "Job titles (alternate designation vocabulary)",
    "RC": "Recruitment designations",
    "DV": "Divisions and departments",
    "BN": "Bank branches",
    "GR": "Grade, team or product group",
    "CT": "Employee categories (executive, officer, support staff)",
    "TY": "Employment type (regular or contract)",
    "ST": "Employment status",
    "SX": "Gender",
    "FD": "Functional head and headship roles",
    "PT": "Position types",
    "LC": "Operational zones",
    # leave, attendance, time
    "LV": "Leave types as recorded on leave applications",
    "LT": "Leave types (policy vocabulary)",
    "SC": "Attendance schedules and shifts",
    "AT": "Attendance type",
    "XL": "Attendance exception reasons",
    "OT": "Overtime types",
    # payroll, tax, money
    "ER": "Earning components (payroll)",
    "DD": "Deduction components (payroll)",
    "AD": "Advance and loan types",
    "AE": "Bank account and advance types",
    "OC": "Account operation types",
    "TX": "Income-tax categories by employee level",
    "RP": "Tax report types",
    "PS": "Pay scale applicability",
    "CM": "Banks and financial companies",
    # separation and movement
    "ES": "Separation reasons by tenure",
    "GT": "Gratuity trigger events",
    "AP": "Increment and promotion actions",
    "DS": "Travel and duty-station routes",
    "VS": "Visa status",
    "DT": "Identity and permit document types",
    # education, skills, training
    "IN": "Educational institutions (schools, colleges, madrasas)",
    "DB": "Universities and degree-awarding bodies",
    "SD": "Academic subjects and disciplines",
    "SB": "Professional and academic qualifications",
    "EL": "Education levels",
    "GA": "Academic grades (letter grades)",
    "CL": "Course completion and examination levels",
    "TS": "Training courses and programmes",
    "TT": "Training topics",
    "SK": "Technical skill areas",
    "LG": "Languages",
    "EX": "Extra-curricular categories",
    # appraisal
    "OV": "Overall performance ratings",
    "PG": "Performance grades",
    "RT": "Rating types",
    "AR": "Appraisal section headings",
    "PR": "Appraisal forms by employee level",
    "WT": "Appraisal weightage definitions",
    "MG": "Appraisal statements: managerial competencies",
    "EC": "Appraisal statements: core competencies",
    "AL": "Appraisal statements: attendance and attitude",
    "SU": "Appraisal statements: supervisory judgement",
    "OF": "Appraisal statements: on-the-job performance",
    # personal details
    "MS": "Marital status",
    "RG": "Religions",
    "BG": "Blood groups",
    "NT": "Nationalities",
    "RL": "Family relationships for dependants",
    "AC": "Accommodation types",
    "AY": "Address types",
    # geography
    "CR": "Countries",
    "DI": "Administrative divisions of Bangladesh",
    "DK": "Districts in the Dhaka region",
    "CG": "Districts in the Chittagong region",
    "RJ": "Districts in the Rajshahi region",
    "KL": "Districts in the Khulna region",
    "BL": "Districts in the Barisal region",
    "SL": "Districts in the Sylhet region",
    # business / other
    "TG": "Business targets",
    # meta — see the module docstring
    "XX": "Header-code catalogue (meta: the names of the other code domains)",
    # single-value placeholders, labelled honestly so they cannot win a match
    "TK": "Unused placeholder domain (single 'not applicable' value)",
    "SP": "Unused placeholder domain (single 'not applicable' value)",
}


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal
    from app.modules.code_domains.indexer import reembed_domain

    async with AsyncSessionLocal() as db:
        rows = (await db.execute(text(
            """SELECT id::text AS id, discriminator_value AS d, label_status, value_count
               FROM m3_code_domains
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s
               ORDER BY value_count DESC NULLS LAST"""),
            {"d": DS, "s": SCHEMA})).mappings().all()

        present = {r["d"] for r in rows}
        missing = sorted(present - set(LABELS))
        extra = sorted(set(LABELS) - present)
        print(f"domains in DB: {len(rows)}   labels authored: {len(LABELS)}")
        if missing:
            print(f"  NO LABEL AUTHORED for: {missing}")
        if extra:
            print(f"  label authored for a domain that does not exist: {extra}")
        if missing or extra:
            print("\nRefusing to proceed: every domain must have exactly one label.")
            return 1

        if not args.apply:
            print("\nDRY RUN — all 76 domains matched to a label. Re-run with --apply.")
            for r in rows[:8]:
                print(f"   {r['d']:4} n={str(r['value_count']):>5}  {LABELS[r['d']]}")
            return 0

        for r in rows:
            await db.execute(text(
                """UPDATE m3_code_domains
                   SET domain_label = :lbl, label_status = 'approved',
                       proposed_label = NULL, updated_at = now()
                   WHERE id = CAST(:i AS uuid)"""),
                {"lbl": LABELS[r["d"]], "i": r["id"]})
        await db.commit()
        print(f"labelled and approved {len(rows)} domains")

        # The label is part of the embedded document, so a stored vector is
        # stale the moment the label changes.
        ok = 0
        for r in rows:
            if await reembed_domain(r["id"], TENANT, db):
                ok += 1
        await db.commit()
        print(f"re-embedded {ok}/{len(rows)} domains")

        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(DS)
        await bump_context_version(DS, db)
        await db.commit()

        chk = (await db.execute(text(
            """SELECT count(*) FILTER (WHERE label_status = 'approved') AS approved,
                      count(*) FILTER (WHERE proposed_label IS NOT NULL) AS unapproved,
                      count(*) AS total
               FROM m3_code_domains
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s"""),
            {"d": DS, "s": SCHEMA})).mappings().first()
        print(f"verified: approved={chk['approved']} unapproved_proposals="
              f"{chk['unapproved']} total={chk['total']}. Caches invalidated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
