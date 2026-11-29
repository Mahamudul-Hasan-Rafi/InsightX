"""
scripts/benchmarks/load_bird.py
────────────────────────────────
Load BIRD dev databases (SQLite) into PostgreSQL schemas, ready to be
registered as InsightX datasources.

    # from api/ — <bird-dev> is the extracted dev.zip (dev.json, dev_tables.json,
    # dev_databases/<db>/<db>.sqlite + database_description/*.csv)
    python scripts/benchmarks/load_bird.py --bird-dir <bird-dev> --db financial --db formula_1 \
        --db debit_card_specializing [--replace]

Each database goes to schema `bench_bird_<db>` in the DATABASE_URL server
(same decision as the TPC-DS / JOB loaders).

IDENTIFIERS ARE LOWER-CASED
  BIRD's SQLite schemas are mixed-case (formula_1.drivers.driverId,
  debit_card_specializing.transactions_1k.CustomerID). SQLite resolves names
  case-insensitively; Postgres folds UNQUOTED names to lower case. Loading
  every table and column in lower case makes BIRD's own SQL — and any SQL a
  model writes without quotes — resolve exactly as it does on SQLite.
  Reserved words (financial."order") are quoted in the DDL; SQL that uses them
  must quote them too, as on any Postgres database.

TYPES
  INTEGER → bigint, REAL/FLOAT/DOUBLE → double precision, everything else —
  including declared DATE / DATETIME columns — → text. SQLite has no date
  type: BIRD stores dates as ISO text, and its reference SQL relies on text
  semantics (`date LIKE '1995%'`, `SUBSTR(date, 1, 4)`), which a Postgres
  `date` column rejects. Keeping them text preserves BIRD's semantics
  exactly; ISO text still compares and casts correctly
  (`CAST(date AS DATE)`, `date >= '1995-01-01'`).  Pass --typed-dates to
  load them as date/timestamp instead (only when every value parses).

KEYS
  Primary and foreign keys come from BIRD's own dev_tables.json (the official
  schema metadata). Primary keys are created when the data satisfies them;
  FK columns get an index (they are stored as relationships later, not as
  constraints — see register_datasources.py).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sqlite3
import sys
import time
from datetime import date, datetime
from pathlib import Path

_API_DIR = Path(__file__).resolve().parents[2]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

import asyncpg  # noqa: E402

from app.core.config import settings  # noqa: E402

_SAFE = re.compile(r"^[a-z_][a-z0-9_]*$")
# Postgres reserved words that appear as BIRD table/column names.
TYPED_DATES = False   # set by --typed-dates
_RESERVED = {"order", "user", "group", "table", "column", "date", "position", "time", "year", "case", "end"}


def schema_for(db: str) -> str:
    return f"bench_bird_{db}"[:63]


def q(name: str) -> str:
    """Quote a lower-cased identifier for DDL/COPY. Refuses anything exotic."""
    n = name.lower()
    if not _SAFE.match(n):
        raise ValueError(f"unsupported identifier {name!r}")
    return f'"{n}"'


def _parse_date(v):
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _parse_ts(v):
    return datetime.fromisoformat(str(v).replace("T", " "))


def bird_tables(bird_dir: Path) -> dict[str, dict]:
    return {t["db_id"]: t for t in json.loads((bird_dir / "dev_tables.json").read_text(encoding="utf-8"))}


def _pg_type(declared: str) -> str:
    d = (declared or "").upper()
    if "INT" in d:
        return "bigint"
    if any(k in d for k in ("REAL", "FLOA", "DOUB", "NUMERIC", "DECIMAL")):
        return "double precision"
    if TYPED_DATES and (d.startswith("DATETIME") or d.startswith("TIMESTAMP")):
        return "timestamp"
    if TYPED_DATES and d == "DATE":
        return "date"
    return "text"


async def load_db(bird_dir: Path, db: str, meta: dict, replace: bool) -> None:
    sqlite_path = bird_dir / "dev_databases" / db / f"{db}.sqlite"
    src = sqlite3.connect(sqlite_path)
    schema = schema_for(db)
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
    pg = await asyncpg.connect(dsn, timeout=30)
    try:
        exists = await pg.fetchval("SELECT 1 FROM information_schema.schemata WHERE schema_name=$1", schema)
        if exists and not replace:
            raise SystemExit(f"schema {schema} exists — pass --replace to reload")
        if exists:
            await pg.execute(f"DROP SCHEMA {schema} CASCADE")
        await pg.execute(f"CREATE SCHEMA {schema}")

        tables = [r[0] for r in src.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for table in tables:
            info = src.execute(f'PRAGMA table_info("{table}")').fetchall()  # cid,name,type,notnull,dflt,pk
            cols = [(c[1], _pg_type(c[2]), c[5]) for c in info]
            rows = src.execute(f'SELECT * FROM "{table}"').fetchall()

            # Date/time columns only when every value parses; otherwise text.
            parsers = {}
            for i, (name, typ, _) in enumerate(cols):
                if typ in ("date", "timestamp"):
                    fn = _parse_date if typ == "date" else _parse_ts
                    try:
                        for r in rows:
                            if r[i] is not None and r[i] != "":
                                fn(r[i])
                        parsers[i] = fn
                    except (ValueError, TypeError):
                        cols[i] = (name, "text", cols[i][2])
            ddl = ", ".join(f"{q(n)} {t}" for n, t, _ in cols)
            await pg.execute(f"CREATE TABLE {schema}.{q(table)} ({ddl})")

            def conv(r):
                out = []
                for i, v in enumerate(r):
                    typ = cols[i][1]
                    if v is None or (v == "" and typ != "text"):
                        out.append(None)
                    elif i in parsers:
                        out.append(parsers[i](v))
                    elif typ == "bigint":
                        out.append(int(v))
                    elif typ == "double precision":
                        out.append(float(v))
                    else:
                        out.append(v if isinstance(v, str) else str(v))
                return out

            t0 = time.perf_counter()
            await pg.copy_records_to_table(table.lower(), schema_name=schema,
                                           records=[conv(r) for r in rows])
            pk = [n for n, _, k in sorted(cols, key=lambda c: c[2]) if k]
            pk_note = ""
            if pk:
                try:
                    await pg.execute(f"ALTER TABLE {schema}.{q(table)} ADD PRIMARY KEY "
                                     f"({', '.join(q(c) for c in pk)})")
                except asyncpg.PostgresError as exc:      # BIRD data does not always satisfy its PK
                    pk_note = f" (PK not created: {type(exc).__name__})"
            print(f"  {db}.{table.lower():<28} {len(rows):>9,} rows  {time.perf_counter() - t0:5.1f}s{pk_note}",
                  flush=True)

        # FK columns from the official metadata get an index (join speed).
        names = meta["column_names_original"]
        tnames = meta["table_names_original"]
        seen: set[tuple[str, str]] = set()
        for a, b in meta["foreign_keys"]:
            for idx in (a, b):
                t_i, col = names[idx]
                key = (tnames[t_i].lower(), col.lower())
                if key in seen:
                    continue
                seen.add(key)
                ix = f"ix_{len(seen)}_{key[0]}_{key[1]}"[:60]
                await pg.execute(f"CREATE INDEX IF NOT EXISTS {q(ix)} ON {schema}.{q(key[0])} ({q(key[1])})")
        for table in tables:
            await pg.execute(f"ANALYZE {schema}.{q(table)}")
        print(f"done: {db} -> {schema} ({len(tables)} tables)", flush=True)
    finally:
        await pg.close()
        src.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--bird-dir", type=Path, required=True)
    ap.add_argument("--db", action="append", required=True)
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--typed-dates", action="store_true",
                    help="load DATE/DATETIME as date/timestamp (default: text, as in SQLite)")
    args = ap.parse_args()
    global TYPED_DATES
    TYPED_DATES = args.typed_dates
    meta = bird_tables(args.bird_dir)

    async def run():
        for db in args.db:
            await load_db(args.bird_dir, db, meta[db], args.replace)
    asyncio.run(run())


if __name__ == "__main__":
    main()
