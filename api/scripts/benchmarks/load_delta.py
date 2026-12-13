"""
scripts/benchmarks/load_delta.py
─────────────────────────────────
Load TPC-DS or JOB into the Spark research cluster as Delta tables.

    # from api/
    python scripts/benchmarks/load_delta.py --benchmark tpcds --sf 1
    python scripts/benchmarks/load_delta.py --benchmark job

    benchmark      Spark database         source of the data
    tpcds --sf N   tpcds_sfN              DuckDB's built-in dsdgen
    job            job_imdb               the bench_imdb Postgres schema, if it
                                          was already loaded by load_job.py

STEPS
  1. Write one Parquet file per table locally with DuckDB.
  2. Upload it to an HDFS staging folder through WebHDFS (plain HTTP, so this
     needs no Hadoop client and no shell access to the servers).
  3. CREATE TABLE ... USING DELTA AS SELECT * from that Parquet, count-check
     every table against the source, then delete the staging folder.

Existing tables are kept unless --replace is given. Public benchmark data
only: the cluster has no login (see infra/spark-cluster/README.md).
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
import time
from pathlib import Path

import httpx

_API_DIR = Path(__file__).resolve().parents[2]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

_SAFE_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
HDFS_USER = "spark"


def _ident(name: str) -> str:
    if not _SAFE_IDENT.match(name):
        raise ValueError(f"unsafe identifier: {name!r}")
    return name


class WebHdfs:
    """The three WebHDFS calls this script needs."""

    def __init__(self, namenode: str):
        self.base = f"http://{namenode}/webhdfs/v1"
        self.http = httpx.Client(timeout=httpx.Timeout(30.0, write=600.0, read=600.0))

    def _params(self, op: str, **extra: str) -> dict[str, str]:
        return {"op": op, "user.name": HDFS_USER, **extra}

    def put(self, local: Path, remote: str) -> None:
        # Two-step by design: the NameNode answers with the DataNode to write to.
        r = self.http.put(self.base + remote, params=self._params("CREATE", overwrite="true"))
        if r.status_code != 307:
            raise RuntimeError(f"WebHDFS CREATE {remote}: {r.status_code} {r.text[:300]}")
        with local.open("rb") as body:
            r = self.http.put(r.headers["location"], content=body,
                              headers={"Content-Length": str(local.stat().st_size)})
        if r.status_code != 201:
            raise RuntimeError(f"WebHDFS write {remote}: {r.status_code} {r.text[:300]}")

    def delete(self, remote: str) -> None:
        self.http.delete(self.base + remote, params=self._params("DELETE", recursive="true")).raise_for_status()


def open_source(benchmark: str, sf: float, work: Path):
    """(duckdb connection, {table: name to SELECT from})."""
    import duckdb

    con = duckdb.connect(str(work / "gen.duckdb"))
    con.execute(f"SET temp_directory = '{(work / 'tmp').as_posix()}'")
    if benchmark == "tpcds":
        con.execute("INSTALL tpcds; LOAD tpcds")
        print(f"dsdgen sf={sf:g} ...", flush=True)
        con.execute(f"CALL dsdgen(sf={float(sf)})")
        prefix, catalog, schema = "", "gen", "main"
    else:
        from sqlalchemy.engine import make_url

        from app.core.config import settings

        u = make_url(settings.database_url)
        con.execute("INSTALL postgres; LOAD postgres")
        # A secret, so the password never becomes part of a logged statement.
        values = {"HOST": u.host, "PORT": str(u.port or 5432), "DATABASE": u.database,
                  "USER": u.username, "PASSWORD": u.password or ""}
        options = ", ".join(f"{k} '{str(v).replace(chr(39), chr(39) * 2)}'" for k, v in values.items())
        con.execute(f"CREATE SECRET (TYPE postgres, {options})")
        con.execute("ATTACH '' AS pg (TYPE postgres, READ_ONLY)")
        prefix, catalog, schema = "pg.bench_imdb.", "pg", "bench_imdb"
    names = [r[0] for r in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name = ? AND schema_name = ? ORDER BY 1",
        [catalog, schema]).fetchall()]
    if not names:
        raise SystemExit(f"no source tables found for {benchmark}")
    return con, {_ident(n): prefix + n for n in names}


def load(args: argparse.Namespace) -> None:
    from pyspark.sql.connect.session import SparkSession

    database = args.database or (f"tpcds_sf{args.sf:g}".replace(".", "_") if args.benchmark == "tpcds" else "job_imdb")
    _ident(database)
    hdfs, staging = WebHdfs(args.webhdfs), f"/tmp/staging_{database}"
    spark = SparkSession.builder.remote(args.remote).create()
    try:
        spark.sql(f"CREATE DATABASE IF NOT EXISTS {database}")
        existing = {r["tableName"] for r in spark.sql(f"SHOW TABLES IN {database}").collect()}
        with tempfile.TemporaryDirectory(prefix="delta_load_", dir=args.work_dir) as tmp:
            con, tables = open_source(args.benchmark, args.sf, Path(tmp))
            for table, source in tables.items():
                if table in existing and not args.replace:
                    print(f"  {table:<24} exists, kept", flush=True)
                    continue
                t0 = time.perf_counter()
                local = Path(tmp) / f"{table}.parquet"
                con.execute(f"COPY (SELECT * FROM {source}) TO '{local.as_posix()}' (FORMAT parquet, COMPRESSION zstd)")
                expected = con.execute(f"SELECT COUNT(*) FROM '{local.as_posix()}'").fetchone()[0]
                hdfs.put(local, f"{staging}/{table}.parquet")
                size = local.stat().st_size
                local.unlink()
                spark.sql(f"CREATE OR REPLACE TABLE {database}.{table} USING DELTA AS "
                          f"SELECT * FROM parquet.`{staging}/{table}.parquet`").collect()
                loaded = spark.sql(f"SELECT COUNT(*) FROM {database}.{table}").collect()[0][0]
                if loaded != expected:
                    raise SystemExit(f"{table}: loaded {loaded} rows, expected {expected}")
                print(f"  {table:<24} {loaded:>12,} rows {size / 1e6:8.1f} MB {time.perf_counter() - t0:6.1f}s", flush=True)
            con.close()
        print(f"done: {len(tables)} tables in {database}", flush=True)
    finally:
        hdfs.delete(staging)
        spark.stop()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[3])
    ap.add_argument("--benchmark", choices=("tpcds", "job"), required=True)
    ap.add_argument("--sf", type=float, default=1.0, help="TPC-DS scale factor")
    ap.add_argument("--database", help="Spark database name (default: see above)")
    ap.add_argument("--remote", default="sc://10.11.200.37:15002")
    ap.add_argument("--webhdfs", default="10.11.200.37:9870")
    ap.add_argument("--work-dir", help="folder for temporary files (default: system temp)")
    ap.add_argument("--replace", action="store_true", help="overwrite tables that already exist")
    load(ap.parse_args())


if __name__ == "__main__":
    main()
