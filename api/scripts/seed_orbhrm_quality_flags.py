"""
api/scripts/seed_orbhrm_quality_flags.py
────────────────────────────────────────
ORBHRM accuracy plan, Phase C1 — record the data-quality facts found while
profiling ORBHRM during annotation, so the pipeline can warn instead of
answering confidently from masked or stale data (suite traps 26-30).

    .venv/Scripts/python.exe scripts/seed_orbhrm_quality_flags.py            # dry run
    .venv/Scripts/python.exe scripts/seed_orbhrm_quality_flags.py --apply

Writes ONLY data_quality_flag + coverage_note. Never touches annotation text,
PII/sensitivity tags, or any drift-tracking field. Creates a column/table
annotation row only when none exists (a flag alone is worth recording).
Existing flags with different values are reported and overwritten on --apply.
"""

from __future__ import annotations

import asyncio

from _orbhrm_seed_common import assert_datasource, banner, base_parser  # noqa: E402

TABLE_FLAGS = [
    ("PYLATDTL", "stale",
     "No data after 2023-11. For late arrivals after that date use PYATNYER (daily attendance, PYLATEFL)."),
    ("PYLEVPRO", "deprecated",
     "Deprecated predecessor of PYLEVBAL; no data past 2023. Use PYLEVBAL (or PYLEVMST for the live balance)."),
]

COLUMN_FLAGS = [
    ("PYEMPMAS", "PYBASPAY", "masked_constant",
     "Masked to the constant 1 for every employee in this dataset — not real salary data."),
    ("PYEMPMAS", "PYMARTST", "masked_constant",
     "Masked to 'MSSIN' for every employee — marital status is not available in this dataset."),
    ("PYEMPMAS", "MOTHRNAM", "masked_constant",
     "Masked to the literal 'Test' for every employee — mother's name is not available."),
]


async def run(apply: bool, datasource_id: str, tenant: str, schema: str) -> None:
    import uuid

    from sqlalchemy import select

    from app.db.models.annotation import ColumnAnnotation, TableAnnotation
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        ds_name = await assert_datasource(db, datasource_id, tenant)
        banner(apply, ds_name, schema)
        ds_uuid = uuid.UUID(datasource_id)

        for table, flag, note in TABLE_FLAGS:
            row = (await db.execute(select(TableAnnotation).where(
                TableAnnotation.datasource_id == ds_uuid, TableAnnotation.tenant_id == tenant,
                TableAnnotation.schema_name == schema, TableAnnotation.table_name == table,
            ))).scalar_one_or_none()
            if row is None:
                print(f"[table ] CREATE {table}: {flag}")
                if apply:
                    db.add(TableAnnotation(datasource_id=ds_uuid, tenant_id=tenant, schema_name=schema,
                                           table_name=table, data_quality_flag=flag, coverage_note=note))
            elif (row.data_quality_flag, row.coverage_note) == (flag, note):
                print(f"[table ] SAME   {table}")
            else:
                print(f"[table ] UPDATE {table}: {row.data_quality_flag!r} -> {flag!r}")
                if apply:
                    row.data_quality_flag, row.coverage_note = flag, note

        for table, column, flag, note in COLUMN_FLAGS:
            row = (await db.execute(select(ColumnAnnotation).where(
                ColumnAnnotation.datasource_id == ds_uuid, ColumnAnnotation.tenant_id == tenant,
                ColumnAnnotation.schema_name == schema, ColumnAnnotation.table_name == table,
                ColumnAnnotation.column_name == column,
            ))).scalar_one_or_none()
            if row is None:
                print(f"[column] CREATE {table}.{column}: {flag}")
                if apply:
                    db.add(ColumnAnnotation(datasource_id=ds_uuid, tenant_id=tenant, schema_name=schema,
                                            table_name=table, column_name=column,
                                            data_quality_flag=flag, coverage_note=note))
            elif (row.data_quality_flag, row.coverage_note) == (flag, note):
                print(f"[column] SAME   {table}.{column}")
            else:
                print(f"[column] UPDATE {table}.{column}: {row.data_quality_flag!r} -> {flag!r}")
                if apply:
                    row.data_quality_flag, row.coverage_note = flag, note

        if apply:
            from app.modules.nl_query.result_cache import bump_context_version
            await bump_context_version(datasource_id, db)
            await db.commit()
            print("\nCommitted.")
        else:
            print("\nDry run complete — nothing written.")


if __name__ == "__main__":
    a = base_parser("Seed ORBHRM data-quality flags (masked / stale / deprecated)").parse_args()
    asyncio.run(run(a.apply, a.datasource_id, a.tenant, a.schema))
