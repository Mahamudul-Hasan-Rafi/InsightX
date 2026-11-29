"""
scripts/benchmarks/load_tpcds.py
─────────────────────────────────
Generate TPC-DS with DuckDB's built-in dsdgen and bulk-load it into a
PostgreSQL schema, ready to be registered as an InsightX datasource.

    # from api/ — generate SF1 and load it into insightx_meta.bench_tpcds
    python scripts/benchmarks/load_tpcds.py --sf 1 --schema bench_tpcds

    # reuse an already-generated export (schema.json + <table>.csv files)
    python scripts/benchmarks/load_tpcds.py --csv-dir <dir> --schema bench_tpcds

    # drop and reload an existing schema
    python scripts/benchmarks/load_tpcds.py --csv-dir <dir> --schema bench_tpcds --replace

WHERE THE DATA GOES
  The target is the Postgres server in DATABASE_URL (settings.database_url).
  The benchmark data lives in its own schema so it can never be confused with
  the metadata tables, and it is removed with a single DROP SCHEMA ... CASCADE.
  (Benchmark decision 2026-11-29: the app role cannot CREATE DATABASE on the
  shared server, so a dedicated schema inside the metadata database was chosen
  over a separate database.)

WHY DUCKDB
  The official TPC-DS toolkit needs a C build and a click-through licence.
  DuckDB embeds the same dsdgen generator and ships the 99 reference queries
  (tpcds_queries()), and duckdb is already pinned in requirements.txt. Its
  `tpcds` extension is downloaded once from DuckDB's extension repository on
  first INSTALL.

STEPS
  1. Generate (or reuse) one pipe-delimited CSV per table + schema.json.
  2. CREATE SCHEMA, then CREATE TABLE per table with DuckDB→Postgres types.
  3. COPY every CSV in (asyncpg copy_to_table — binary-safe, fast).
  4. Add the spec's PRIMARY KEYs (tpcds_schema.PRIMARY_KEYS), then ANALYZE.
  Foreign keys are NOT added as constraints — see tpcds_schema.py for why.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import tempfile
import time
from pathlib import Path

# Make `app` importable when run as a plain script from api/.
_API_DIR = Path(__file__).resolve().parents[2]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

import asyncpg  # noqa: E402

from app.core.config import settings  # noqa: E402
from scripts.benchmarks.tpcds_schema import PRIMARY_KEYS  # noqa: E402

_SAFE_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def _ident(name: str) -> str:
    """Every identifier here comes from dsdgen or the CLI; validate anyway."""
    if not _SAFE_IDENT.match(name):
        raise ValueError(f"unsafe identifier: {name!r}")
    return name


def _pg_type(duckdb_type: str) -> str:
    """
    Map the handful of DuckDB types dsdgen produces to Postgres types.
    DECIMAL(p,s) is kept as NUMERIC(p,s) so money values compare exactly
    between the reference SQL and generated SQL (no float rounding).
    """
    t = duckdb_type.upper()
    if t in ("BIGINT", "INTEGER", "DATE"):
        return t.lower()
    if t == "VARCHAR":
        return "varchar"
    m = re.fullmatch(r"DECIMAL\((\d+),\s*(\d+)\)", t)
    if m:
        return f"numeric({m.group(1)},{m.group(2)})"
    raise ValueError(f"unmapped DuckDB type {duckdb_type!r}")


def generate(sf: float, out: Path) -> None:
    """Run dsdgen inside DuckDB and export every table (+ schema.json, queries.json)."""
    import duckdb

    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("INSTALL tpcds")
    con.execute("LOAD tpcds")
    print(f"dsdgen sf={sf} ...", flush=True)
    con.execute(f"CALL dsdgen(sf={float(sf)})")
    tables = [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='main' ORDER BY 1"
    ).fetchall()]
    schema: dict[str, list] = {}
    for t in tables:
        schema[t] = con.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = ? ORDER BY ordinal_position", [t],
        ).fetchall()
        con.execute(f"COPY {_ident(t)} TO '{(out / (t + '.csv')).as_posix()}' "
                    "(HEADER false, DELIMITER '|', NULL '')")
    (out / "schema.json").write_text(json.dumps(schema, indent=1), encoding="utf-8")
    queries = con.execute("SELECT query_nr, query FROM tpcds_queries()").fetchall()
    (out / "queries.json").write_text(json.dumps({str(n): q for n, q in queries}, indent=1),
                                      encoding="utf-8")


async def load(csv_dir: Path, schema_name: str, replace: bool) -> None:
    schema_name = _ident(schema_name)
    schema = json.loads((csv_dir / "schema.json").read_text(encoding="utf-8"))
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(dsn, timeout=30)
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = $1", schema_name)
        if exists and not replace:
            raise SystemExit(f"schema {schema_name} already exists — pass --replace to reload it")
        if exists:
            print(f"dropping existing schema {schema_name}", flush=True)
            await conn.execute(f"DROP SCHEMA {schema_name} CASCADE")
        await conn.execute(f"CREATE SCHEMA {schema_name}")

        # 1) tables — columns in dsdgen's order so COPY needs no column list
        for table, cols in schema.items():
            col_sql = ", ".join(f"{_ident(c)} {_pg_type(t)}" for c, t, _nullable in cols)
            await conn.execute(f"CREATE TABLE {schema_name}.{_ident(table)} ({col_sql})")

        # 2) data — one COPY per table, biggest last so progress is readable
        for table in sorted(schema, key=lambda t: (csv_dir / f"{t}.csv").stat().st_size):
            t0 = time.perf_counter()
            await conn.copy_to_table(
                table, schema_name=schema_name, source=str(csv_dir / f"{table}.csv"),
                format="csv", delimiter="|", null="",
            )
            n = await conn.fetchval(f"SELECT count(*) FROM {schema_name}.{_ident(table)}")
            print(f"  {table:<24} {n:>10,} rows  {time.perf_counter() - t0:6.1f}s", flush=True)

        # 3) primary keys from the spec, then planner statistics
        for table, cols in PRIMARY_KEYS.items():
            await conn.execute(
                f"ALTER TABLE {schema_name}.{_ident(table)} "
                f"ADD PRIMARY KEY ({', '.join(_ident(c) for c in cols)})")
        # Only this schema's tables — never the whole (shared) metadata database.
        for table in schema:
            await conn.execute(f"ANALYZE {schema_name}.{_ident(table)}")
        print(f"done: {len(schema)} tables in {schema_name}", flush=True)
    finally:
        await conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--sf", type=float, default=1.0, help="TPC-DS scale factor (default 1)")
    ap.add_argument("--schema", default="bench_tpcds")
    ap.add_argument("--csv-dir", type=Path, help="reuse an existing export instead of generating")
    ap.add_argument("--replace", action="store_true", help="drop and reload an existing schema")
    args = ap.parse_args()

    if args.csv_dir:
        asyncio.run(load(args.csv_dir, args.schema, args.replace))
        return
    with tempfile.TemporaryDirectory(prefix="tpcds_") as tmp:
        generate(args.sf, Path(tmp))
        asyncio.run(load(Path(tmp), args.schema, args.replace))


if __name__ == "__main__":
    main()
