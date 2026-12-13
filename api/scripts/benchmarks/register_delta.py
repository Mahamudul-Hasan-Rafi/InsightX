"""
Register the Delta Lakehouse copies of TPC-DS and JOB as InsightX datasources.

Each is a twin of the PostgreSQL benchmark datasource: annotations, table
relationships, query rules and lookup declarations are carried over through the
product's own export/import, then indexed. Only the engine, the schema name and
the dialect's first line differ, so both engines are measured on the same knowledge.

Prerequisites: load_delta.py has loaded the data, and register_datasources.py has
set up the PostgreSQL twin. Safe to re-run (an existing datasource is reused).

Usage (from api/):
  python scripts/benchmarks/register_delta.py --benchmark tpcds --database tpcds_sf1
  python scripts/benchmarks/register_delta.py --benchmark job   --database job_imdb
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text  # noqa: E402

from app.db.session import AsyncSessionLocal  # noqa: E402
from scripts.benchmarks.benchmark_knowledge import KNOWLEDGE  # noqa: E402
from scripts.benchmarks.register_datasources import BENCHMARKS, CREATED_BY, TENANT, _datasource_id  # noqa: E402

NAMES = {"tpcds": "Delta TPC-DS", "job": "Delta JOB IMDB"}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--benchmark", choices=tuple(NAMES), required=True)
    ap.add_argument("--database", required=True, help="Spark database, e.g. tpcds_sf1")
    ap.add_argument("--host", default="10.11.200.37")
    ap.add_argument("--port", type=int, default=15002)
    args = ap.parse_args()

    from app.core.datasource_pool import pool_manager
    from app.modules.annotations import transfer_service
    from app.modules.annotations.schemas import AnnotationExport
    from app.modules.code_domains.indexer import index_code_domains
    from app.modules.datasources import service as ds_service
    from app.modules.datasources.schema_inspector import discover_schema_columns
    from app.modules.datasources.schemas import DatasourcePayload
    from app.modules.nl_query.context_builder import index_schema

    twin, old = BENCHMARKS[args.benchmark], BENCHMARKS[args.benchmark]["schema"]
    twin_id = await _datasource_id(twin["name"])
    if not twin_id:
        raise SystemExit(f"register the PostgreSQL twin first: {twin['name']}")
    name = f"{NAMES[args.benchmark]} {args.database.rsplit('_', 1)[-1].upper()}" if args.benchmark == "tpcds" else NAMES["job"]
    try:
        ds_id = await _datasource_id(name)
        if ds_id is None:
            payload = DatasourcePayload(
                name=name, engine="delta_lakehouse", host=args.host, port=args.port,
                database="spark_catalog", default_schema=args.database,
                auth_method="spark_connect", credentials={"method": "spark_connect"},
            )
            test = await ds_service.test_datasource_connection(payload)
            if not test.get("success"):
                raise SystemExit(f"connection test failed: {test}")
            async with AsyncSessionLocal() as db:
                ds_id = str((await ds_service.create_datasource(payload, TENANT, CREATED_BY, db))["id"])
                await db.commit()
        print(f"datasource {name!r}: {ds_id}", flush=True)

        async with AsyncSessionLocal() as db:
            exported = await transfer_service.export_schema_annotations(
                datasource_id=twin_id, schema_name=old, tenant_id=TENANT,
                datasource_name=twin["name"], engine="postgresql", db=db)
            config = await ds_service.get_datasource_runtime_config(ds_id, TENANT, db)
        raw = exported.body.decode("utf-8")
        document = AnnotationExport.model_validate(json.loads(raw.replace(old, args.database)))
        live = await discover_schema_columns(config, args.database)
        async with AsyncSessionLocal() as db:
            result = await transfer_service.import_schema_annotations(
                datasource_id=ds_id, schema_name=args.database, tenant_id=TENANT, document=document, db=db,
                live_tables=set(live), live_columns={t: {c["name"] for c in cols} for t, cols in live.items()})
            k = KNOWLEDGE[args.benchmark]
            await db.execute(text("""
                INSERT INTO datasource_dialects (datasource_id, tenant_id, schema_name, syntax_notes,
                                                 business_rules, version, updated_by, is_active)
                VALUES (CAST(:ds AS uuid), :tid, :schema, :syntax, :rules, 1, 'register_delta.py', TRUE)
                ON CONFLICT (datasource_id, schema_name) DO UPDATE SET
                    syntax_notes = EXCLUDED.syntax_notes, business_rules = EXCLUDED.business_rules,
                    version = datasource_dialects.version + 1, updated_at = NOW()
            """), {"ds": ds_id, "tid": TENANT, "schema": args.database,
                   "syntax": k["syntax"].replace("PostgreSQL.", "Spark SQL on Delta Lake.").replace(old, args.database),
                   "rules": k["business_rules"].replace(old, args.database)})
            await db.commit()
        print("import:", {k: v for k, v in result.items() if v not in (None, [], 0, False)}, flush=True)

        async with AsyncSessionLocal() as db:
            print("index:", await index_schema(ds_id, args.database, TENANT, db, force=True), flush=True)
            await db.commit()
        async with AsyncSessionLocal() as db:
            # Delta tables have no primary key, which is what identified these rows on
            # PostgreSQL. Without a declared key every lookup row would count as stale.
            await db.execute(text("""
                UPDATE m3_code_lookup_sources s SET key_columns = k.cols
                FROM (SELECT DISTINCT ON (source_id) source_id,
                             (SELECT jsonb_agg(x) FROM jsonb_object_keys(row_key::jsonb) x) AS cols
                      FROM m3_code_row_annotations WHERE datasource_id = CAST(:ds AS uuid)) k
                WHERE k.source_id = s.id
            """), {"ds": ds_id})
            await db.commit()
        async with AsyncSessionLocal() as db:
            print("lookups:", await index_code_domains(ds_id, args.database, TENANT, db), flush=True)
            await db.commit()
    finally:
        await pool_manager.close_all()


if __name__ == "__main__":
    asyncio.run(main())
