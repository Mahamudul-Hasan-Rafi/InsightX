"""
api/scripts/seed_orbhrm_join_rules.py
─────────────────────────────────────
ORBHRM accuracy plan, Phase C2 — record ORBHRM's TRANSFORMED joins as manual
relationships carrying a `join_condition`.

    .venv/Scripts/python.exe scripts/seed_orbhrm_join_rules.py            # dry run
    .venv/Scripts/python.exe scripts/seed_orbhrm_join_rules.py --apply

WHY
───
ORBHRM has no declared foreign keys, and its most important joins cannot be
expressed as `from.col = to.col`:
  * code decoding — PYEMPMAS.PYCATCDE holds 'CT002', i.e.
    PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE, and the discriminator predicate is
    mandatory (codes repeat across domains — case 18 joined the wrong one);
  * the company-code trap — PYCODMAS rows use PYCOMCDE '999' while employee
    tables use '200', so equating PYCOMCDE across the join returns nothing;
  * the padded code — PYACSLOG.EMPLCODE is a 15-char right-padded employee code.
A relationship row gives AGE and retrieval the table-level edge;
`join_condition` tells the SQL model the exact condition, replacing the misleading
`PYEMPMAS.PYCATCDE = PYCODMAS.PYSOFCDE` line.

All rules are written as `discovery_method='manual'`, so the FK Sync (which only
deletes `fk_constraint` rows) never removes them. Rules marked VERIFY were
inferred from the suite's executed SQL and should be spot-checked.
"""

from __future__ import annotations

import asyncio

from _orbhrm_seed_common import assert_datasource, banner, base_parser  # noqa: E402

_COMPANY_TRAP = ("NOTE: PYCODMAS rows use PYCOMCDE = '999' while PYEMPMAS uses '200' — "
                 "never equate PYCOMCDE across this join.")


def _code_rule(column: str, domain: str) -> str:
    return (f"PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYEMPMAS.{column} "
            f"AND PYCODMAS.PYHDRCDE = '{domain}'\n{_COMPANY_TRAP}")


# (from_table, from_column, to_table, to_column, relationship_type, join_condition, status)
RULES = [
    ("PYEMPMAS", "PYCATCDE", "PYCODMAS", "PYSOFCDE", "many-to-one", _code_rule("PYCATCDE", "CT"), "verified by suite case 1"),
    ("PYEMPMAS", "PYDESCDE", "PYCODMAS", "PYSOFCDE", "many-to-one", _code_rule("PYDESCDE", "DG"), "verified by suite case 2"),
    ("PYEMPMAS", "PYDIVCDE", "PYCODMAS", "PYSOFCDE", "many-to-one", _code_rule("PYDIVCDE", "DV"), "verified by suite case 2"),
    ("PYEMPMAS", "PYGRDCDE", "PYCODMAS", "PYSOFCDE", "many-to-one", _code_rule("PYGRDCDE", "GR"), "VERIFY"),
    ("ABSENT_APPROVAL_APPLICATION", "EMPLOYEE_CODE", "PYEMPMAS", "PYEMPCDE", "many-to-one",
     "ABSENT_APPROVAL_APPLICATION.COMPANY_CODE = PYEMPMAS.PYCOMCDE "
     "AND ABSENT_APPROVAL_APPLICATION.EMPLOYEE_CODE = PYEMPMAS.PYEMPCDE",
     "verified by suite case 18"),
    # Composite (company, employee) keys — plain equalities, but the rule states
    # BOTH columns so the model never joins on employee code alone.
    ("PYATNYER", "PYEMPCDE", "PYEMPMAS", "PYEMPCDE", "many-to-one",
     "PYATNYER.PYCOMCDE = PYEMPMAS.PYCOMCDE AND PYATNYER.PYEMPCDE = PYEMPMAS.PYEMPCDE",
     "verified by suite case 17"),
    ("PYLEVMST", "PYEMPCDE", "PYEMPMAS", "PYEMPCDE", "many-to-one",
     "PYLEVMST.PYCOMCDE = PYEMPMAS.PYCOMCDE AND PYLEVMST.PYEMPCDE = PYEMPMAS.PYEMPCDE",
     "verified by suite case 16"),
    ("PYGRWHDR", "PYEMPCDE", "PYEMPMAS", "PYEMPCDE", "many-to-one",
     "PYGRWHDR.PYCOMCDE = PYEMPMAS.PYCOMCDE AND PYGRWHDR.PYEMPCDE = PYEMPMAS.PYEMPCDE",
     "verified by suite cases 25/32"),
    ("PYEXTCUR", "EMPLCODE", "PYEMPMAS", "PYEMPCDE", "many-to-one",
     "PYEXTCUR.COMPCODE = PYEMPMAS.PYCOMCDE AND PYEXTCUR.EMPLCODE = PYEMPMAS.PYEMPCDE",
     "verified by suite cases 23/24"),
    ("PYACSLOG", "EMPLCODE", "PYEMPMAS", "PYEMPCDE", "many-to-one",
     "SUBSTR(PYACSLOG.EMPLCODE, 1, 6) = PYEMPMAS.PYEMPCDE AND PYACSLOG.COMPCODE = PYEMPMAS.PYCOMCDE\n"
     "NOTE: PYACSLOG.EMPLCODE is the employee code right-padded to 15 characters.",
     "VERIFY (suite case 20)"),
]


async def run(apply: bool, datasource_id: str, tenant: str, schema: str) -> None:
    import uuid

    from sqlalchemy import func, select

    from app.db.models.annotation import ColumnAnnotation, TableRelationship
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        ds_name = await assert_datasource(db, datasource_id, tenant)
        banner(apply, ds_name, schema)
        ds_uuid = uuid.UUID(datasource_id)

        for ft, fc, tt, tc, rtype, rule, status in RULES:
            # Advisory: warn when a column is unknown to the annotation store.
            for t, c in ((ft, fc), (tt, tc)):
                known = (await db.execute(select(func.count()).select_from(ColumnAnnotation).where(
                    ColumnAnnotation.datasource_id == ds_uuid, ColumnAnnotation.schema_name == schema,
                    func.upper(ColumnAnnotation.table_name) == t, func.upper(ColumnAnnotation.column_name) == c,
                ))).scalar()
                if not known:
                    print(f"  (warning: {t}.{c} has no column annotation — check the name)")

            row = (await db.execute(select(TableRelationship).where(
                TableRelationship.datasource_id == ds_uuid, TableRelationship.tenant_id == tenant,
                TableRelationship.schema_name == schema,
                TableRelationship.from_table == ft, TableRelationship.from_column == fc,
                TableRelationship.to_table == tt, TableRelationship.to_column == tc,
            ))).scalars().first()
            label = f"{ft}.{fc} -> {tt}.{tc} [{status}]"
            if row is None:
                print(f"CREATE {label}")
                if apply:
                    db.add(TableRelationship(
                        datasource_id=ds_uuid, tenant_id=tenant, schema_name=schema,
                        from_table=ft, from_column=fc, to_table=tt, to_column=tc,
                        relationship_type=rtype, is_discovered=False, discovery_method="manual",
                        join_condition=rule,
                    ))
            elif (row.join_condition or "") == rule:
                print(f"SAME   {label}")
            else:
                print(f"UPDATE {label} (join_condition changed; provenance {row.discovery_method!r})")
                if row.discovery_method == "fk_constraint":
                    print("       warning: FK-synced row — the next Sync will drop this rule")
                if apply:
                    row.join_condition = rule

        if apply:
            from app.modules.nl_query.result_cache import bump_context_version
            await bump_context_version(datasource_id, db)
            await db.commit()
            print("\nCommitted. Re-index the schema (POST /nl-query/{ds}/index with force=true) "
                  "so the AGE join graph includes the new edges.")
        else:
            print("\nDry run complete — nothing written.")


if __name__ == "__main__":
    a = base_parser("Seed ORBHRM transformed-join rules").parse_args()
    asyncio.run(run(a.apply, a.datasource_id, a.tenant, a.schema))
