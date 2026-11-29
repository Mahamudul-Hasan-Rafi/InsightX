"""
scripts/benchmarks/load_job.py
───────────────────────────────
Bulk-load the IMDB dataset used by the Join Order Benchmark (JOB) into a
PostgreSQL schema, ready to be registered as an InsightX datasource.

    # from api/ — unpack imdb.tgz (≈1.26 GB, event.cwi.nl/da/job/imdb.tgz) and load
    python scripts/benchmarks/load_job.py --tgz <path>/imdb.tgz --schema bench_imdb

    # reuse already-extracted CSVs (<table>.csv, one per table)
    python scripts/benchmarks/load_job.py --csv-dir <dir> --schema bench_imdb [--replace]

The target is the Postgres server in DATABASE_URL, in its own schema (same
decision as load_tpcds.py). About 3.6 GB of CSV; expect 6–8 GB on disk once
the FK indexes exist.

CSV DIALECT
  The CWI CSVs were written by PostgreSQL's `\\copy ... csv` from imdbpy's
  load, and text fields contain backslash-escaped quotes — they load with
  `CSV ESCAPE '\\'`, which is what every published JOB loader uses.

SAFETY
  The archive is extracted with tarfile's 'data' filter (Python ≥3.12),
  which rejects absolute paths, `..` traversal, links and device files — the
  archive is third-party data, not something to trust blindly.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import tarfile
import tempfile
import time
from pathlib import Path

_API_DIR = Path(__file__).resolve().parents[2]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

import asyncpg  # noqa: E402

from app.core.config import settings  # noqa: E402
from scripts.benchmarks.job_schema import DDL, FK_INDEXES  # noqa: E402

_SAFE_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def _ident(name: str) -> str:
    if not _SAFE_IDENT.match(name):
        raise ValueError(f"unsafe identifier: {name!r}")
    return name


def extract(tgz: Path, out: Path) -> Path:
    """Extract only the expected <table>.csv members; return the folder holding them."""
    wanted = {f"{t}.csv" for t in DDL}
    with tarfile.open(tgz, "r:gz") as tar:
        members = [m for m in tar.getmembers() if m.isfile() and Path(m.name).name in wanted]
        tar.extractall(out, members=members, filter="data")
    found = {p.name: p for p in out.rglob("*.csv")}
    missing = wanted - set(found)
    if missing:
        raise SystemExit(f"archive is missing tables: {sorted(missing)}")
    return next(iter(found.values())).parent


async def load(csv_dir: Path, schema_name: str, replace: bool) -> None:
    schema_name = _ident(schema_name)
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

        for table, cols in DDL.items():
            await conn.execute(f"CREATE TABLE {schema_name}.{_ident(table)} ({cols})")

        # Smallest first so a dialect problem surfaces in seconds, not after cast_info.
        for table in sorted(DDL, key=lambda t: (csv_dir / f"{t}.csv").stat().st_size):
            t0 = time.perf_counter()
            await conn.copy_to_table(
                table, schema_name=schema_name, source=str(csv_dir / f"{table}.csv"),
                format="csv", escape="\\",
            )
            n = await conn.fetchval(f"SELECT count(*) FROM {schema_name}.{_ident(table)}")
            print(f"  {table:<16} {n:>12,} rows  {time.perf_counter() - t0:7.1f}s", flush=True)

        for table, col in FK_INDEXES:
            await conn.execute(
                f"CREATE INDEX IF NOT EXISTS {_ident(col)}_{_ident(table)} "
                f"ON {schema_name}.{_ident(table)} ({_ident(col)})")
        for table in DDL:
            await conn.execute(f"ANALYZE {schema_name}.{_ident(table)}")
        print(f"done: {len(DDL)} tables + {len(FK_INDEXES)} FK indexes in {schema_name}", flush=True)
    finally:
        await conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--tgz", type=Path, help="imdb.tgz from the JOB distribution")
    src.add_argument("--csv-dir", type=Path, help="folder of already-extracted CSVs")
    ap.add_argument("--schema", default="bench_imdb")
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--extract-to", type=Path, help="keep the extracted CSVs here (default: temp)")
    args = ap.parse_args()

    if args.csv_dir:
        asyncio.run(load(args.csv_dir, args.schema, args.replace))
    elif args.extract_to:
        args.extract_to.mkdir(parents=True, exist_ok=True)
        asyncio.run(load(extract(args.tgz, args.extract_to), args.schema, args.replace))
    else:
        with tempfile.TemporaryDirectory(prefix="imdb_") as tmp:
            asyncio.run(load(extract(args.tgz, Path(tmp)), args.schema, args.replace))


if __name__ == "__main__":
    main()
