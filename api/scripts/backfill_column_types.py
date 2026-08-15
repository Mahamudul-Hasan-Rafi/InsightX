"""
api/scripts/backfill_column_types.py
─────────────────────────────────────
B3 — populate `column_annotations.data_type / is_nullable / is_primary_key /
is_foreign_key` by introspecting each registered datasource's live schema.

WHY THIS SCRIPT EXISTS
──────────────────────
Migration 019 adds the columns but cannot fill them: the values live in the
CUSTOMER's database (Oracle/PostgreSQL/MSSQL), not in the metadata DB, so they
have to be fetched over a real connection. Until they are populated, the DDL
handed to the model renders `/* type unknown */` — correct and honest, but not
useful.

New/edited annotations pick the metadata up automatically on save; this script
is the one-time catch-up for tables annotated before 019.

SAFETY
──────
* Dry run by default. Pass --apply to write.
* Read-only against the target datasource: it calls the same `columns()`
  introspection the /columns endpoint already uses. It never issues DDL or DML
  there.
* Idempotent: re-running produces the same result. Rows whose metadata already
  matches are skipped, so a second run reports 0 updates rather than churning.
* A datasource that cannot be reached is REPORTED and SKIPPED, never fatal —
  one dead connection must not abort the backfill for every other datasource.

Usage:
    .venv/Scripts/python.exe scripts/backfill_column_types.py
    .venv/Scripts/python.exe scripts/backfill_column_types.py --apply
    .venv/Scripts/python.exe scripts/backfill_column_types.py --apply --datasource-id <uuid>
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select, text  # noqa: E402

from app.db.models.datasource import Datasource  # noqa: E402
from app.db.session import AsyncSessionLocal  # noqa: E402


async def _columns_for(config: dict, schema: str, table: str) -> list[dict]:
    """Introspect one table via the same inspector the /columns endpoint uses."""
    from app.modules.datasources.schema_inspector import inspect_table_columns

    return await inspect_table_columns(config, schema, table)


async def backfill(apply: bool, only_ds: str | None) -> None:
    from app.modules.datasources.service import get_datasource_runtime_config

    totals = {"tables": 0, "updated": 0, "unchanged": 0, "missing": 0}
    failures: list[tuple[str, str]] = []

    async with AsyncSessionLocal() as db:
        ds_rows = (await db.execute(select(Datasource))).scalars().all()
        if only_ds:
            ds_rows = [d for d in ds_rows if str(d.id) == only_ds]
        if not ds_rows:
            print("No datasources found.")
            return

        for ds in ds_rows:
            print(f"\n=== {ds.name} ({ds.id}) ===")
            try:
                config = await get_datasource_runtime_config(str(ds.id), ds.tenant_id, db)
            except Exception as exc:
                failures.append((ds.name, f"config: {exc}"))
                print(f"  SKIP — cannot load config: {exc}")
                continue

            # Distinct (schema, table) pairs that have annotation rows.
            pairs = (await db.execute(text("""
                SELECT DISTINCT schema_name, table_name
                FROM column_annotations
                WHERE datasource_id = :ds AND tenant_id = :tid
                ORDER BY schema_name, table_name
            """), {"ds": str(ds.id), "tid": ds.tenant_id})).all()

            for schema, table in pairs:
                totals["tables"] += 1
                try:
                    cols = await _columns_for(config, schema, table)
                except Exception as exc:
                    failures.append((f"{ds.name}.{schema}.{table}", str(exc)[:120]))
                    print(f"  {schema}.{table}: SKIP — {str(exc)[:90]}")
                    continue

                by_name = {c["name"]: c for c in cols}
                # Only touch rows whose metadata actually differs — this is what
                # makes a re-run a no-op instead of a mass UPDATE.
                existing = (await db.execute(text("""
                    SELECT column_name, data_type, is_nullable,
                           is_primary_key, is_foreign_key
                    FROM column_annotations
                    WHERE datasource_id = :ds AND tenant_id = :tid
                      AND schema_name = :s AND table_name = :t
                """), {"ds": str(ds.id), "tid": ds.tenant_id, "s": schema, "t": table})).mappings().all()

                changed = 0
                for row in existing:
                    src = by_name.get(row["column_name"])
                    if not src:
                        # Annotated column no longer exists in the live schema
                        # (dropped/renamed upstream). Left untouched and counted
                        # — deleting user annotations is not this script's job.
                        totals["missing"] += 1
                        continue
                    want = (
                        src.get("type"),
                        bool(src.get("nullable")),
                        bool(src.get("is_primary_key")),
                        bool(src.get("is_foreign_key")),
                    )
                    have = (
                        row["data_type"], row["is_nullable"],
                        row["is_primary_key"], row["is_foreign_key"],
                    )
                    if want == have:
                        totals["unchanged"] += 1
                        continue
                    changed += 1
                    totals["updated"] += 1
                    if apply:
                        await db.execute(text("""
                            UPDATE column_annotations
                               SET data_type = :dt, is_nullable = :nl,
                                   is_primary_key = :pk, is_foreign_key = :fk
                             WHERE datasource_id = :ds AND tenant_id = :tid
                               AND schema_name = :s AND table_name = :t
                               AND column_name = :c
                        """), {
                            "dt": want[0], "nl": want[1], "pk": want[2], "fk": want[3],
                            "ds": str(ds.id), "tid": ds.tenant_id,
                            "s": schema, "t": table, "c": row["column_name"],
                        })
                print(f"  {schema}.{table}: {len(existing)} column(s), {changed} to update")

        if apply:
            await db.commit()

    print("\n" + "=" * 58)
    print(f"  tables scanned : {totals['tables']}")
    print(f"  columns updated: {totals['updated']}")
    print(f"  already correct: {totals['unchanged']}")
    print(f"  not in live schema (left alone): {totals['missing']}")
    if failures:
        print(f"\n  {len(failures)} target(s) could not be introspected:")
        for name, err in failures:
            print(f"    {name}: {err}")
    print("\nDry run — nothing written. Re-run with --apply." if not apply
          else "\nDone — changes committed.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="Actually write (default: dry run).")
    ap.add_argument("--datasource-id", dest="only_ds", help="Limit to one datasource UUID.")
    args = ap.parse_args()
    asyncio.run(backfill(apply=args.apply, only_ds=args.only_ds))
