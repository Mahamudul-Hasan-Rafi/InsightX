"""
eval/curation/apply_join_rules_and_labels.py
────────────────────────────────────────────
Step 5 of the curation brief: declare join rules explicitly and declare a label
column per table. Every target is validated against the LIVE Oracle schema
before anything is written, so a typo cannot create a phantom join hint.

    cd api
    python -m eval.curation.apply_join_rules_and_labels --apply      # write
    python -m eval.curation.apply_join_rules_and_labels              # dry run

WHAT A JOIN RULE IS FOR HERE
────────────────────────────
`table_relationships.join_condition` is rendered to the model INSTEAD of the
naive `A.col = B.col` equality. On this schema the naive form is not merely
unhelpful, it is wrong: a referencing column carries the domain prefix
(`PYEMPMAS.PYDIVCDE = 'DV0310'`) while the lookup stores the suffix alone
(`PYSOFCDE = '0310'`), so a plain equality matches nothing and returns a
confident empty answer. Four such edges already carried a condition; the LV, DV
on leave rows, DG, ST, TY and SX edges did not exist at all.

THREE IDIOMS, AND THEY ARE NOT INTERCHANGEABLE
──────────────────────────────────────────────
1. CONCATENATED lookup — the common case. Join on
   `PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = <child column>` with the domain
   pinned and `PYCOMCDE = '999'`. Pinning the domain matters: the same suffix
   exists in many domains, so an unpinned join multiplies rows.
2. BARE CODE — `PYEMPMAS.PYEMPSEX` only. Join `PYSOFCDE = PYEMPSEX` with
   `PYHDRCDE = 'SX'`. Using idiom 1 here matches zero rows.
3. PERIOD-SCOPED dimension — `PYATTSDL`. The key alone is ambiguous because one
   schedule code has dozens of validity windows; the date must fall inside
   `PYSTRDTE..PYENDDTE` and ties are broken deterministically. This is the fix
   for the measured H06 failure, where the model returned a later period's
   cutoff time.

WHEN NOT TO JOIN AT THE EMPLOYEE LEVEL
──────────────────────────────────────
Recorded in `join_rule` on each employee-key edge. Two cases matter on this
schema: (a) a question about a PAST period must not take the employee's CURRENT
division from PYEMPMAS — the leave row's own `PYDEPCDE` is the division at the
time, and joining through the master changed a measured answer from 25 groups to
44; (b) comparing two application sources per employee must aggregate each in
its own subquery first, because joining the detail rows multiplies them.

LABEL COLUMNS, AND WHY THEY ARE CURRENTLY INERT
───────────────────────────────────────────────
`table_annotations.display_label_column` has exactly one reader today —
`column_pruner.py`, which is disabled (`ddl_column_pruning_enabled=False`). So
declaring them changes nothing about the prompt yet. They are declared anyway
because this is their correct home and the data is needed the moment pruning is
enabled; the live mechanism for "return labels, not raw codes" is the dialect
rule of that name, which is already in the prompt. Stated plainly so nobody
later credits a label column with an effect it cannot have had.
"""
from __future__ import annotations

import argparse
import asyncio
import uuid

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"
BY = "curation-2026-10-22"


def concat_rule(child_table: str, child_col: str, domain: str) -> str:
    return (f"ORBHRM.PYCODMAS.PYHDRCDE || ORBHRM.PYCODMAS.PYSOFCDE = "
            f"ORBHRM.{child_table}.{child_col} "
            f"AND ORBHRM.PYCODMAS.PYHDRCDE = '{domain}' "
            f"AND ORBHRM.PYCODMAS.PYCOMCDE = '999'")


# (child_table, child_col, domain, note)
CONCAT_EDGES = [
    ("PYLEVDTL", "PYLEVCDE", "LV", "leave type on a leave-detail row"),
    ("PYLEVDTL", "PYDEPCDE", "DV", "division RECORDED ON THE LEAVE ROW — use this "
                                   "for a past-period report, not the employee master"),
    ("PYLEVDTL", "PYDGSCDE", "DG", "designation on a leave-detail row"),
    ("PYLEVAPR", "PYLEVCDE", "LV", "leave type on an approval row"),
    ("PYLEVBAL", "PYLEVCDE", "LV", "leave type on a balance row"),
    ("PYEMPMAS", "PYSTATUS", "ST", "employment status; ST001 ACTIVE is the current-"
                                   "headcount filter"),
    ("PYEMPMAS", "PYEMPTYP", "TY", "employment type; TY002 is CONTRACT"),
    ("PYATNYER", "PYDIVCDE", "DV", "division recorded at the time of the attendance "
                                   "row, non-null on ~71% of rows"),
]

BARE_EDGES = [
    ("PYEMPMAS", "PYEMPSEX", "SX",
     "BARE code (M/F/B) — PYSOFCDE compares directly, never concatenated"),
]

# Employee-key edges that should carry company scoping plus a not-at-employee-
# level caveat. (child_table, child_col)
EMPLOYEE_EDGES = [
    ("PYLEVDTL", "PYEMPCDE"), ("PYLEVAPR", "PYEMPCDE"), ("PYMOVDTL", "PYEMPCDE"),
    ("PYLEVBAL", "PYEMPCDE"), ("PYLATDTL", "PYEMPCDE"), ("PYDLYATN", "PYEMPCDE"),
]
EMPLOYEE_CAVEAT = (
    "Scope by company as well as employee. Do NOT take a dimension (division, "
    "designation, grade) from PYEMPMAS for a question about a PAST period — the "
    "master holds the CURRENT value; use the dimension recorded on the "
    "transaction row instead. When comparing two application sources per "
    "employee, aggregate each source separately and join the aggregates.")

PERIOD_EDGE = (
    "PYATTSFT", "PYSDLCDE", "PYATTSDL", "PYSDLCDE",
    "ORBHRM.PYATTSFT.PYSDLCDE = ORBHRM.PYATTSDL.PYSDLCDE "
    "AND ORBHRM.PYATTSDL.PYCOMCDE = ORBHRM.PYATTSFT.PYCOMCDE",
    "PYATTSDL is PERIOD-SCOPED: one schedule code has many validity windows and "
    "PYVLDFLG='Y' is true for all of them. The date in question must fall "
    "BETWEEN PYSTRDTE AND PYENDDTE, and when windows still overlap pick one "
    "deterministically with ROW_NUMBER() OVER (ORDER BY TIMSTAMP DESC, "
    "PYSTRDTE DESC) = 1. Selecting without the date filter returns another "
    "period's times — measured on a real question as '0941' where the answer "
    "was '0911'.")

# table -> human-readable label column
LABEL_COLUMNS = {
    "PYEMPMAS": "PYEMPNAM",
    "PYCODMAS": "PYCODDES",
    "PYATNYER": "PYEMPNAM",
    "PYATNLOG": "PYEMPNAM",
    "PYACSUSR": "EMPLNAME",
    "PYASBECL": "PYCLSDES",
}


async def live_columns(cfg) -> dict[str, set[str]]:
    from app.modules.nl_query.executor import execute_sql
    r = await execute_sql(cfg, "SELECT TABLE_NAME, COLUMN_NAME FROM ALL_TAB_COLUMNS "
                               f"WHERE OWNER = '{SCHEMA}'")
    out: dict[str, set[str]] = {}
    for t, c in r["rows"]:
        out.setdefault(str(t).upper(), set()).add(str(c).upper())
    return out


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="write; otherwise dry run")
    args = ap.parse_args()

    from sqlalchemy import select, text
    from app.db.session import AsyncSessionLocal
    from app.db.models.datasource import Datasource
    from app.modules.datasources.service import _datasource_runtime_config

    async with AsyncSessionLocal() as db:
        ds = (await db.execute(select(Datasource).where(
            Datasource.id == uuid.UUID(DS)))).scalar_one()
        cols = await live_columns(_datasource_runtime_config(ds))
        print(f"live schema: {len(cols)} tables\n")

        planned, rejected = [], []

        def check(t: str, c: str) -> bool:
            return c.upper() in cols.get(t.upper(), set())

        for t, c, dom, note in CONCAT_EDGES:
            if check(t, c) and check("PYCODMAS", "PYSOFCDE"):
                planned.append(("concat", t, c, "PYCODMAS", "PYSOFCDE",
                                concat_rule(t, c, dom), f"[{dom}] {note}"))
            else:
                rejected.append(f"{t}.{c} (concat/{dom})")
        for t, c, dom, note in BARE_EDGES:
            if check(t, c):
                cond = (f"ORBHRM.PYCODMAS.PYSOFCDE = ORBHRM.{t}.{c} "
                        f"AND ORBHRM.PYCODMAS.PYHDRCDE = '{dom}' "
                        f"AND ORBHRM.PYCODMAS.PYCOMCDE = '999'")
                planned.append(("bare", t, c, "PYCODMAS", "PYSOFCDE", cond,
                                f"[{dom}] {note}"))
            else:
                rejected.append(f"{t}.{c} (bare/{dom})")
        for t, c in EMPLOYEE_EDGES:
            if check(t, c) and check(t, "PYCOMCDE"):
                cond = (f"ORBHRM.{t}.PYCOMCDE = ORBHRM.PYEMPMAS.PYCOMCDE "
                        f"AND ORBHRM.{t}.{c} = ORBHRM.PYEMPMAS.PYEMPCDE")
                planned.append(("employee", t, c, "PYEMPMAS", "PYEMPCDE", cond,
                                EMPLOYEE_CAVEAT))
            else:
                rejected.append(f"{t}.{c} (employee scope)")
        ft, fc, tt, tc, cond, note = PERIOD_EDGE
        if check(ft, fc) and check(tt, tc):
            planned.append(("period", ft, fc, tt, tc, cond, note))
        else:
            rejected.append(f"{ft}.{fc} (period)")

        print(f"join rules planned: {len(planned)}   rejected by schema check: "
              f"{len(rejected)} {rejected or ''}")
        for kind, ftb, fcl, ttb, tcl, _c, _n in planned:
            print(f"   {kind:9} {ftb}.{fcl} -> {ttb}.{tcl}")

        labels = {t: c for t, c in LABEL_COLUMNS.items() if check(t, c)}
        bad_labels = sorted(set(LABEL_COLUMNS) - set(labels))
        print(f"\nlabel columns planned: {len(labels)}  rejected: {bad_labels or 'none'}")
        for t, c in labels.items():
            print(f"   {t}.{c}")

        # The tab-corrupted relationship row that breaks the AGE graph build.
        corrupt = (await db.execute(text(
            r"""SELECT id::text, to_table FROM table_relationships
                WHERE datasource_id = CAST(:d AS uuid) AND to_table LIKE '%' || chr(9) || '%'"""),
            {"d": DS})).all()
        print(f"\ntab-corrupted relationship rows: {len(corrupt)}")
        for rid, tt_ in corrupt:
            print(f"   {rid}  to_table={tt_!r}")

        if not args.apply:
            print("\nDRY RUN — nothing written. Re-run with --apply.")
            return 0

        ins = upd = 0
        for kind, ftb, fcl, ttb, tcl, cond, note in planned:
            existing = (await db.execute(text(
                """SELECT id::text FROM table_relationships
                   WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t
                     AND schema_name=:s AND from_table=:ft AND from_column=:fc
                     AND to_table=:tt AND to_column=:tc"""),
                {"d": DS, "t": TENANT, "s": SCHEMA, "ft": ftb, "fc": fcl,
                 "tt": ttb, "tc": tcl})).scalar()
            if existing:
                await db.execute(text(
                    """UPDATE table_relationships
                       SET join_condition=:c, join_rule=:r
                       WHERE id=CAST(:i AS uuid)"""),
                    {"c": cond, "r": note, "i": existing})
                upd += 1
            else:
                await db.execute(text(
                    """INSERT INTO table_relationships
                       (id, datasource_id, tenant_id, schema_name, from_table,
                        from_column, to_table, to_column, relationship_type,
                        is_discovered, discovery_method, join_condition, join_rule,
                        created_at, updated_at)
                       VALUES (gen_random_uuid(), CAST(:d AS uuid), :t, :s, :ft, :fc,
                               :tt, :tc, 'many-to-one', false, 'manual', :c, :r,
                               now(), now())"""),
                    {"d": DS, "t": TENANT, "s": SCHEMA, "ft": ftb, "fc": fcl,
                     "tt": ttb, "tc": tcl, "c": cond, "r": note})
                ins += 1

        for t, c in labels.items():
            await db.execute(text(
                """UPDATE table_annotations SET display_label_column=:c
                   WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:tn
                     AND schema_name=:s AND table_name=:t"""),
                {"c": c, "d": DS, "tn": TENANT, "s": SCHEMA, "t": t})

        for rid, _tt in corrupt:
            await db.execute(text(
                """DELETE FROM table_relationships WHERE id=CAST(:i AS uuid)"""),
                {"i": rid})

        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(DS)
        await bump_context_version(DS, db)
        await db.commit()
        print(f"\nAPPLIED: {ins} inserted, {upd} updated, {len(labels)} label columns, "
              f"{len(corrupt)} corrupt rows deleted. Caches invalidated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
