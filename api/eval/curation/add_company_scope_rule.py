"""
eval/curation/add_company_scope_rule.py
───────────────────────────────────────
Add one `always` rule stating the company-scope convention in a single place:

    PYCODMAS  -> PYCOMCDE = '999'   and nothing else
    every other table -> PYCOMCDE = '200'   (COMPANY_CODE / COMPCODE by name)

    cd api
    python -m eval.curation.add_company_scope_rule           # dry run
    python -m eval.curation.add_company_scope_rule --apply
    python -m eval.curation.add_company_scope_rule --remove

WHY A RULE AND NOT A CODE CHANGE
────────────────────────────────
The convention is already obeyed — 45 of 45 PYCODMAS references in the
2026-10-23 runs carry '999' and no data table carries it — but it was stated
only in prose in the dialect and implicitly inside nine separate rules. Scattered
like that it cannot be cited, reviewed, or contradicted deliberately. Priority 5
puts it ahead of every existing rule so the two halves are read together.

WHY DROPPING THE '200' WAS REJECTED
───────────────────────────────────
It was proposed as a no-op because PYEMPMAS holds only company 200. Measured on
the live database, that is true of PYEMPMAS, PYATTSDL, PYWKNMAS and PYACSLOG —
and FALSE of six others:

    ABSENT_APPROVAL_APPLICATION  200:21327  201:451  100:2      -> +453 rows
    PYLEVDTL                     200:16604  100:115  RUM:90 ...  -> +211 rows
    PYLEVAPR                     200:15335  100:61   001:1  ...  ->  +64 rows
    PYLEVBAL                     200:4732   100:135              -> +135 rows
    PYMOVDTL                     200:7463   100:9    201:1       ->  +10 rows
    PYHOLTAB                     200:388    100:2                ->   +2 rows

Removing the filter would fold a second company's leave, absence and movement
records into every count. PYHOLTAB matters most for its size: two extra holidays
change the working-day calendar, which cascades into every present, absent and
late figure derived from it. So the rule states '200' positively rather than
leaving it to be inferred from nine places.
"""
from __future__ import annotations

import argparse
import asyncio
import uuid

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"
TITLE = "Company scope: PYCODMAS is 999, every other table is 200"

RULE_TEXT = (
    "Company scope is NOT one value — it depends on the table, and using the "
    "wrong one silently returns zero rows or another company's data.\n"
    "\n"
    "PYCODMAS (the shared code/lookup table) is scoped with PYCOMCDE = '999' "
    "and never with '200'. The shared vocabulary lives under 999: of 9,993 "
    "PYCODMAS rows, 9,974 are '999' and only 17 are '200', so a lookup join "
    "written with '200' matches almost nothing and the decoded label comes back "
    "empty. Every PYCODMAS join must carry it, alongside the PYHDRCDE "
    "discriminator:\n"
    "`JOIN PYCODMAS c ON c.PYCOMCDE = '999' AND c.PYHDRCDE = '<DV|DG|GR|...>' "
    "AND c.PYHDRCDE || c.PYSOFCDE = <code column>`\n"
    "\n"
    "EVERY OTHER TABLE is scoped with the operating company '200', using "
    "whatever that table names the column: PYCOMCDE on the PY* tables, "
    "COMPANY_CODE on ABSENT_APPROVAL_APPLICATION, COMPCODE on PYACSLOG. Do not "
    "put '999' on any of them — no row in those tables carries it.\n"
    "\n"
    "The '200' filter is not cosmetic. PYEMPMAS, PYATTSDL, PYWKNMAS and "
    "PYACSLOG hold only company 200, but ABSENT_APPROVAL_APPLICATION (201:451, "
    "100:2), PYLEVDTL (100:115, RUM:90, 201:5), PYLEVAPR (100:61), PYLEVBAL "
    "(100:135), PYMOVDTL (100:9, 201:1) and PYHOLTAB (100:2) all hold more than "
    "one company. Omitting it on those folds another company's leave, absence, "
    "movement or holiday rows into the answer — and an extra holiday changes the "
    "working-day calendar, which moves every present, absent and late figure "
    "derived from it."
)

EXAMPLE_SQL = (
    "-- Both halves in one query: 999 on the lookup, 200 on the data table.\n"
    "SELECT c.PYCODDES AS division_name, COUNT(*) AS employee_count\n"
    "FROM   ORBHRM.PYEMPMAS e\n"
    "JOIN   ORBHRM.PYCODMAS c\n"
    "       ON  c.PYCOMCDE = '999'          -- lookup vocabulary, never '200'\n"
    "       AND c.PYHDRCDE = 'DV'           -- division domain\n"
    "       AND c.PYHDRCDE || c.PYSOFCDE = e.PYDIVCDE\n"
    "WHERE  e.PYCOMCDE = '200'              -- operating company, never '999'\n"
    "GROUP BY c.PYCODDES"
)


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--priority", type=int, default=5)
    args = ap.parse_args()

    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal
    from app.modules.query_rules.rendering import validate_rule_fields

    async with AsyncSessionLocal() as db:
        if args.remove:
            n = (await db.execute(text(
                """DELETE FROM m3_query_rules
                   WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :t
                     AND schema_name = :s AND title = :ti
                   RETURNING id"""),
                {"d": DS, "t": TENANT, "s": SCHEMA, "ti": TITLE})).rowcount
            await db.commit()
            print(f"removed {n} rule(s)")
            return 0

        # Same validator the API and the import path use, so a rule added here
        # cannot be shaped differently from one added through the UI.
        try:
            # Takes ONE dict, and enforces rule_text <= 2,000 / example <= 4,000.
            clean = validate_rule_fields({
                "title": TITLE, "rule_text": RULE_TEXT,
                "example_sql": EXAMPLE_SQL, "scope": "always",
                "trigger_tables": [], "required_tables": [],
                "enabled": True, "priority": args.priority,
            })
            print(f"validator: OK (rule_text {len(clean['rule_text'])} chars, "
                  f"example {len(clean.get('example_sql') or '')} chars)")
        except Exception as exc:  # noqa: BLE001 — report, do not write a bad rule
            print(f"validator REJECTED the rule: {exc}")
            return 1

        exists = (await db.execute(text(
            """SELECT id::text FROM m3_query_rules
               WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :t
                 AND schema_name = :s AND title = :ti"""),
            {"d": DS, "t": TENANT, "s": SCHEMA, "ti": TITLE})).scalar()

        print(f"\ntitle    : {TITLE}")
        print(f"scope    : always   priority: {args.priority}")
        print(f"rule_text: {len(RULE_TEXT)} chars")
        print(f"example  : {len(EXAMPLE_SQL)} chars")
        print(f"existing : {'yes — will UPDATE' if exists else 'no — will INSERT'}")

        if not args.apply:
            print("\nDRY RUN — re-run with --apply.")
            return 0

        if exists:
            await db.execute(text(
                """UPDATE m3_query_rules
                   SET rule_text = :rt, example_sql = :ex, scope = 'always',
                       priority = :p, enabled = true, updated_at = now(),
                       updated_by = 'curation-2026-10-23'
                   WHERE id = CAST(:i AS uuid)"""),
                {"rt": RULE_TEXT, "ex": EXAMPLE_SQL, "p": args.priority, "i": exists})
        else:
            await db.execute(text(
                """INSERT INTO m3_query_rules
                   (id, datasource_id, tenant_id, schema_name, title, rule_text,
                    example_sql, scope, trigger_tables, enabled, priority,
                    created_by, created_at, updated_at)
                   VALUES (:i, CAST(:d AS uuid), :t, :s, :ti, :rt, :ex,
                           'always', '{}', true, :p, 'curation-2026-10-23',
                           now(), now())"""),
                {"i": uuid.uuid4(), "d": DS, "t": TENANT, "s": SCHEMA,
                 "ti": TITLE, "rt": RULE_TEXT, "ex": EXAMPLE_SQL, "p": args.priority})

        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(DS)
        await bump_context_version(DS, db)
        await db.commit()

        rows = (await db.execute(text(
            """SELECT priority, title FROM m3_query_rules
               WHERE datasource_id = CAST(:d AS uuid) AND enabled
               ORDER BY priority, title LIMIT 4"""), {"d": DS})).all()
        print("\nrule order now starts:")
        for p, t in rows:
            print(f"   p={p:<4}{t}")
        print("caches invalidated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
