"""Read-only evidence for reviewing ORBHRM datasource instructions.

Run from api/: python -m eval.orbhrm_dialect_audit --output <report.json>
Uses the existing registration and encrypted credentials; never exports secrets
or individual employee records. Observed values are not business-policy approval.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path

import oracledb
from sqlalchemy import text

from app.db.session import AsyncSessionLocal, engine
from app.modules.datasources.service import get_datasource_runtime_config


async def audit(datasource_id: str, tenant_id: str, output: Path) -> dict:
    report = {"captured_at_utc": datetime.now(timezone.utc).isoformat(),
              "datasource_id": datasource_id, "tenant_id": tenant_id,
              "schema": "ORBHRM", "transaction": "READ ONLY", "checks": []}
    try:
        async with AsyncSessionLocal() as db:
            cfg = await get_datasource_runtime_config(datasource_id, tenant_id, db)
            report["target"] = {k: cfg[k] for k in ("host", "port", "database", "oracle_connection_type")}
            # Keep source metadata beside observations, rather than assuming a
            # live database count establishes what the generator was told.
            for name, sql in (
                ("relationships", "SELECT from_table,from_column,to_table,to_column,join_condition,join_rule FROM table_relationships WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tid AND UPPER(schema_name)='ORBHRM' AND (UPPER(to_table)='PYCODMAS' OR UPPER(from_table) IN ('PYLEVDTL','PYLEVAPR')) ORDER BY from_table,from_column"),
                ("lookup_sources", "SELECT table_name,discriminator_column,code_column,label_column,reference_format FROM m3_code_lookup_sources WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tid AND UPPER(schema_name)='ORBHRM'"),
            ):
                rows = (await db.execute(text(sql), {"ds": datasource_id, "tid": tenant_id})).mappings().all()
                report[name] = {"sql": sql, "rows": [dict(r) for r in rows]}
        creds = cfg["credentials"]
        connection_kw = {"sid" if cfg["oracle_connection_type"] == "sid" else "service_name": cfg["database"]}
        conn = await oracledb.connect_async(
            host=cfg["host"], port=cfg["port"], user=creds["username"],
            password=creds["password"], tcp_connect_timeout=8, retry_count=0,
            **connection_kw,
        )
        try:
            conn.call_timeout = 20000
            with conn.cursor() as cur:
                await cur.execute("SET TRANSACTION READ ONLY")

                async def check(name, sql):
                    item = {"name": name, "sql": sql}
                    try:
                        await cur.execute(sql)
                        item["columns"] = [c[0] for c in cur.description]
                        item["rows"] = await cur.fetchall()
                    except oracledb.Error as exc:
                        item["error"] = str(exc)
                    report["checks"].append(item)

                await check("database_identity", "SELECT SYS_CONTEXT('USERENV','SERVICE_NAME') SERVICE_NAME, SYS_CONTEXT('USERENV','DB_NAME') DB_NAME FROM dual")
                await check("column_types", "SELECT TABLE_NAME,COLUMN_NAME,DATA_TYPE FROM ALL_TAB_COLUMNS WHERE OWNER='ORBHRM' AND TABLE_NAME IN ('PYCODMAS','PYEMPMAS','PYLEVDTL','PYATNYER','PYLATDTL') ORDER BY TABLE_NAME,COLUMN_ID")
                await check("lookup_companies", "SELECT PYCOMCDE,COUNT(*) ROWS_N,COUNT(DISTINCT PYHDRCDE) DOMAINS FROM ORBHRM.PYCODMAS GROUP BY PYCOMCDE ORDER BY ROWS_N DESC")
                await check("lookup_domains", "SELECT PYHDRCDE,COUNT(*) ROWS_N FROM ORBHRM.PYCODMAS WHERE PYCOMCDE='999' GROUP BY PYHDRCDE ORDER BY PYHDRCDE")
                await check("lookup_labels", "SELECT PYCOMCDE,PYHDRCDE,PYSOFCDE,PYCODDES FROM ORBHRM.PYCODMAS WHERE PYHDRCDE IN ('ST','TY','SX','LV','CL','EL','SL','QL') ORDER BY PYHDRCDE,PYSOFCDE,PYCOMCDE")
                await check("lookup_duplicates_scoped", "SELECT PYHDRCDE,PYSOFCDE,COUNT(*) ROWS_N FROM ORBHRM.PYCODMAS WHERE PYCOMCDE='999' GROUP BY PYHDRCDE,PYSOFCDE HAVING COUNT(*)>1")
                await check("lookup_duplicates_across_companies", "SELECT PYHDRCDE,PYSOFCDE,COUNT(*) ROWS_N,COUNT(DISTINCT PYCOMCDE) COMPANIES FROM ORBHRM.PYCODMAS GROUP BY PYHDRCDE,PYSOFCDE HAVING COUNT(*)>1 ORDER BY PYHDRCDE,PYSOFCDE")
                for table in ("PYEMPMAS", "PYATNYER", "PYLEVDTL", "PYLEVAPR", "PYHOLTAB"):
                    await check(f"companies_{table}", f"SELECT PYCOMCDE,COUNT(*) ROWS_N FROM ORBHRM.{table} GROUP BY PYCOMCDE ORDER BY ROWS_N DESC")
                await check("employee_status", "SELECT PYSTATUS,COUNT(*) ROWS_N FROM ORBHRM.PYEMPMAS GROUP BY PYSTATUS ORDER BY ROWS_N DESC")
                await check("leave_status", "SELECT PYLEVSTS,COUNT(*) ROWS_N FROM ORBHRM.PYLEVDTL GROUP BY PYLEVSTS ORDER BY ROWS_N DESC")
                await check("leave_type_columns", "SELECT PYLEVCDE,PYLEVTYP,COUNT(*) ROWS_N FROM ORBHRM.PYLEVDTL GROUP BY PYLEVCDE,PYLEVTYP ORDER BY PYLEVCDE,PYLEVTYP")
                await check("employee_department", "SELECT PYDEPCDE,COUNT(*) ROWS_N FROM ORBHRM.PYEMPMAS GROUP BY PYDEPCDE")
                await check("salary_variation", "SELECT COUNT(*) ROWS_N,COUNT(PYBASPAY) NONNULL_N,COUNT(DISTINCT PYBASPAY) DISTINCT_N,MIN(PYBASPAY) MIN_VALUE,MAX(PYBASPAY) MAX_VALUE FROM ORBHRM.PYEMPMAS")
                await check("attendance_grain", "SELECT COUNT(*) DUPLICATE_GROUPS FROM (SELECT PYCOMCDE,PYEMPCDE,PYATNDTE FROM ORBHRM.PYATNYER GROUP BY PYCOMCDE,PYEMPCDE,PYATNDTE HAVING COUNT(*)>1)")
                await check("attendance_coverage", "SELECT MIN(PYATNDTE) FIRST_DATE,MAX(PYATNDTE) LAST_DATE,COUNT(*) ROWS_N,COUNT(PYDIVCDE) DIVISION_NONNULL,COUNT(DISTINCT PYDIVCDE) DIVISIONS FROM ORBHRM.PYATNYER")
                await check("late_detail_coverage", "SELECT COUNT(*) ROWS_N,MIN(PYSTRDTE) FIRST_START,MAX(PYSTRDTE) LAST_START,MAX(PYCLSDTE) LAST_CLOSE,MAX(TIMSTAMP) LAST_TIMESTAMP FROM ORBHRM.PYLATDTL")
                await check("attendance_duplicate_sizes", "SELECT COUNT(*) DUPLICATE_GROUPS,SUM(N-1) EXTRA_ROWS,MAX(N) MAX_ROWS_PER_KEY FROM (SELECT COUNT(*) N FROM ORBHRM.PYATNYER GROUP BY PYCOMCDE,PYEMPCDE,PYATNDTE HAVING COUNT(*)>1)")
                await check("leave_null_code_by_company_status", "SELECT PYCOMCDE,PYLEVSTS,COUNT(*) ROWS_N FROM ORBHRM.PYLEVDTL WHERE PYLEVCDE IS NULL GROUP BY PYCOMCDE,PYLEVSTS ORDER BY PYCOMCDE,PYLEVSTS")
                await check("leave_status_by_company", "SELECT PYCOMCDE,PYLEVSTS,COUNT(*) ROWS_N FROM ORBHRM.PYLEVDTL GROUP BY PYCOMCDE,PYLEVSTS ORDER BY PYCOMCDE,PYLEVSTS")
                await check("leave_labels_by_company_status", "SELECT f.PYCOMCDE,f.PYLEVSTS,f.PYLEVCDE,c.PYCODDES,COUNT(*) ROWS_N FROM ORBHRM.PYLEVDTL f LEFT JOIN ORBHRM.PYCODMAS c ON c.PYCOMCDE='999' AND c.PYHDRCDE='LV' AND c.PYHDRCDE||c.PYSOFCDE=f.PYLEVCDE GROUP BY f.PYCOMCDE,f.PYLEVSTS,f.PYLEVCDE,c.PYCODDES ORDER BY f.PYCOMCDE,f.PYLEVSTS,f.PYLEVCDE")
                await check("database_column_comments", "SELECT TABLE_NAME,COLUMN_NAME,COMMENTS FROM ALL_COL_COMMENTS WHERE OWNER='ORBHRM' AND ((TABLE_NAME='PYLEVDTL' AND COLUMN_NAME IN ('PYLEVSTS','PYLEVCDE','PYLEVTYP','PYDEPCDE')) OR (TABLE_NAME='PYEMPMAS' AND COLUMN_NAME='PYSTATUS')) ORDER BY TABLE_NAME,COLUMN_NAME")
                for table, column, domain in (
                    ("PYEMPMAS", "PYSTATUS", "ST"), ("PYEMPMAS", "PYEMPTYP", "TY"),
                    ("PYEMPMAS", "PYDIVCDE", "DV"), ("PYEMPMAS", "PYDESCDE", "DG"),
                    ("PYEMPMAS", "PYGRDCDE", "GR"), ("PYEMPMAS", "PYCATCDE", "CT"),
                    ("PYEMPMAS", "PYEMPSEX", "SX"), ("PYLEVDTL", "PYLEVCDE", "LV"),
                    ("PYLEVDTL", "PYDEPCDE", "DV"), ("PYLEVDTL", "PYDGSCDE", "DG"),
                ):
                    # Per-reference cardinality detects both missing matches
                    # and duplicate lookup matches without exposing fact rows.
                    for style, expression in (("concatenated", "c.PYHDRCDE||c.PYSOFCDE"), ("code_only", "c.PYSOFCDE")):
                        await check(f"join_{table}_{column}_{style}", f"SELECT COUNT(*) TOTAL_ROWS,COUNT(f.{column}) NONNULL_ROWS,SUM(CASE WHEN (SELECT COUNT(*) FROM ORBHRM.PYCODMAS c WHERE c.PYCOMCDE='999' AND c.PYHDRCDE='{domain}' AND {expression}=f.{column})=1 THEN 1 ELSE 0 END) EXACTLY_ONE_MATCH,SUM(CASE WHEN (SELECT COUNT(*) FROM ORBHRM.PYCODMAS c WHERE c.PYCOMCDE='999' AND c.PYHDRCDE='{domain}' AND {expression}=f.{column})>1 THEN 1 ELSE 0 END) FANOUT_ROWS FROM ORBHRM.{table} f")
        finally:
            await conn.close()
        report["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        return report
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datasource-id", default="4a969ece-60be-44fd-a011-3d388d3dabc5")
    parser.add_argument("--tenant-id", default="InsightX")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = asyncio.run(audit(args.datasource_id, args.tenant_id, args.output))
    errors = [c["name"] for c in report["checks"] if "error" in c]
    print(json.dumps({"output": str(args.output), "checks": len(report["checks"]), "errors": errors}))


if __name__ == "__main__":
    main()
