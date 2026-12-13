"""
Does the Spark "KG optimizer" beat what Spark can already do?

Runs the reference SQL of the TPC-DS or JOB suite on the Delta Lakehouse
cluster under several settings ("arms") and compares time and results.

  paper1000   shuffle.partitions = 1000, the baseline used in the paper draft
  default200  Spark's own default
  cores       shuffle.partitions = total executor cores: one line of manual tuning
  pq          `cores` on a plain Parquet copy of the data (control for `pq_cbo`)
  pq_cbo      `pq` + ANALYZE statistics + Spark's cost-based join reordering
  sizing      optimizer's partition count only (SQL unchanged)
  kg          full optimizer: partition count + broadcast hints + join order

AQE stays at Spark's default (on) everywhere. Every arm gets the SAME input
SQL, in which comma joins have been rewritten as JOIN ... ON; otherwise the
optimizer's join reordering could never apply to these suites.

Why a Parquet copy: open-source Delta 4.4 rejects ANALYZE TABLE
("not supported for v2 tables"), so Spark's cost-based optimizer has no
statistics on Delta tables. `pq_cbo` shows what it achieves when it has them.
`--parquet` builds and analyzes that copy (database <db>_pq); run it once.

Method: each query runs once untimed per database (warm-up), then in --reps
rounds; inside a round the arms run in random order, so cluster drift hits all
arms alike. Settings are applied before the clock starts. Every result is
compared with the first one seen for that query: a faster wrong answer is a bug.
The time needed to fetch row counts and rewrite the SQL is reported separately
and is NOT in the `sizing`/`kg` times.

Usage (from api/):
  python scripts/benchmarks/spark_optimizer_bench.py --benchmark tpcds --database tpcds_sf1 --parquet
  python scripts/benchmarks/spark_optimizer_bench.py --benchmark job   --database job_imdb  --parquet
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import statistics
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

CBO = {
    "spark.sql.cbo.enabled": "true",
    "spark.sql.cbo.joinReorder.enabled": "true",
    "spark.sql.cbo.planStats.enabled": "true",
    # Default is 12; JOB queries join up to 17 tables.
    "spark.sql.cbo.joinReorder.dp.threshold": "17",
}
ARMS = ("paper1000", "default200", "cores", "pq", "pq_cbo", "sizing", "kg")


def qualify(select: exp.Select, columns: dict[str, set[str]]) -> None:
    """Prefix bare columns with their table where exactly one table of this SELECT owns them."""
    sources = [j.this for j in select.args.get("joins") or []]
    if select.args.get("from_"):
        sources.append(select.args["from_"].this)
    if not all(isinstance(s, exp.Table) and s.name.lower() in columns for s in sources):
        return  # a CTE or derived table could own the column
    for clause in (select.args.get("where"), *(j.args.get("on") for j in select.args.get("joins") or [])):
        for col in clause.find_all(exp.Column) if clause else ():
            if not col.table and col.find_ancestor(exp.Select) is select:
                owners = [s.alias_or_name for s in sources if col.name.lower() in columns[s.name.lower()]]
                if len(owners) == 1:
                    col.set("table", exp.to_identifier(owners[0]))


def explicit_joins(select: exp.Select) -> None:
    """Turn `FROM a, b WHERE a.x = b.x` into `FROM a JOIN b ON a.x = b.x`, keeping
    the written table order except where a table has no link to the earlier ones yet."""
    joins = select.args.get("joins") or []
    where = select.args.get("where")
    if not joins or where is None or any(
        j.args.get("on") or j.args.get("side") or j.args.get("using") or j.args.get("method")
        for j in joins
    ):
        return
    names = {select.args["from_"].this.alias_or_name} | {j.this.alias_or_name for j in joins}
    links, rest = [], []
    for cond in where.this.flatten() if isinstance(where.this, exp.And) else [where.this]:
        refs = {c.table for c in cond.find_all(exp.Column)}
        plain = isinstance(cond, exp.EQ) and not cond.find(exp.Subquery, exp.Select)
        (links if plain and len(refs) == 2 and refs <= names else rest).append((refs, cond))
    seen, todo, out = {select.args["from_"].this.alias_or_name}, list(joins), []
    while todo:
        for j in todo:
            name = j.this.alias_or_name
            on = [x for x in links if name in x[0] and x[0] <= seen | {name}]
            if on:
                break
        else:
            return  # a real cross join somewhere: leave the query as written
        links = [x for x in links if not any(x is y for y in on)]
        out.append(exp.Join(this=j.this.copy(), on=exp.and_(*(c.copy() for _, c in on))))
        todo.remove(j)
        seen.add(name)
    rest += links
    select.set("joins", out)
    select.set("where", exp.Where(this=exp.and_(*(c.copy() for _, c in rest))) if rest else None)


def load_cases(benchmark: str, database: str, columns: dict[str, set[str]]) -> list[dict]:
    if benchmark == "tpcds":
        from eval.datasets.tpcds_golden import GOLDEN_CASES as cases, TPCDS_SCHEMA as schema
    else:
        from eval.datasets.job_golden import GOLDEN_CASES as cases, JOB_SCHEMA as schema
    out = []
    for c in cases:
        tree = sqlglot.parse_one(c["golden_sql"], read="postgres")
        for t in tree.find_all(exp.Table):
            if t.db == schema:
                t.set("db", exp.to_identifier(database))
        for s in list(tree.find_all(exp.Select)):
            qualify(s, columns)
            explicit_joins(s)
        out.append({"id": c["id"], "sql": tree.sql(dialect="spark"), "category": c.get("category")})
    return out


def canonical(rows) -> list:
    def cell(v):
        if isinstance(v, (float, Decimal)):
            v = float(v)
            return "nan" if math.isnan(v) else f"{v:.6g}"
        return "" if v is None else str(v)
    return sorted([cell(v) for v in r] for r in rows)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--benchmark", choices=("tpcds", "job"), required=True)
    ap.add_argument("--database", required=True)
    ap.add_argument("--host", default="10.11.200.37")
    ap.add_argument("--port", type=int, default=15002)
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--cores", type=int, default=12)
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--only", help="comma-separated case ids")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--parquet", action="store_true", help="build and analyze the Parquet copy first")
    ap.add_argument("--out", help="result JSON (default eval/benchmark/spark/<db>_<time>.json)")
    args = ap.parse_args()
    arms = args.arms.split(",")

    from pyspark.sql import SparkSession
    from app.modules.datasources.drivers.spark_delta_driver import drop_all_sessions
    from app.modules.nl_query.spark_kg_optimizer import load_row_counts, optimize_sql_for_spark

    spark = SparkSession.builder.remote(f"sc://{args.host}:{args.port}").create()
    columns = {
        r.tableName.lower(): {c.lower() for c in spark.table(f"`{args.database}`.`{r.tableName}`").columns}
        for r in spark.sql(f"SHOW TABLES IN `{args.database}`").collect()
    }
    cases = load_cases(args.benchmark, args.database, columns)
    if args.only:
        cases = [c for c in cases if c["id"] in args.only.split(",")]
    copy = f"{args.database}_pq"
    if args.parquet:
        spark.conf.set("spark.sql.statistics.histogram.enabled", "true")
        spark.sql(f"CREATE DATABASE IF NOT EXISTS `{copy}`").collect()
        for table in columns:
            t0 = time.perf_counter()
            spark.sql(f"DROP TABLE IF EXISTS `{copy}`.`{table}`").collect()
            spark.sql(f"CREATE TABLE `{copy}`.`{table}` USING PARQUET AS "
                      f"SELECT * FROM `{args.database}`.`{table}`").collect()
            spark.sql(f"ANALYZE TABLE `{copy}`.`{table}` COMPUTE STATISTICS FOR ALL COLUMNS").collect()
            print(f"parquet {table}: {time.perf_counter() - t0:.1f}s", flush=True)
        spark.conf.unset("spark.sql.statistics.histogram.enabled")

    print(f"{sum(' JOIN ' in c['sql'] for c in cases)}/{len(cases)} queries have explicit joins", flush=True)
    cfg = {"engine": "delta_lakehouse", "host": args.host, "port": args.port, "credentials": {},
           "auth_method": "none", "datasource_id": "bench", "schema_name": args.database}
    plans: dict[str, dict] = {}
    for c in cases:
        t0 = time.perf_counter()
        counts = await load_row_counts(cfg, c["sql"])
        t1 = time.perf_counter()
        sql, conf = optimize_sql_for_spark(c["sql"], counts)
        meta = conf.pop("_kg_optimizer_meta", {})
        n = str(conf.get("spark.sql.shuffle.partitions", 200))
        plans[c["id"]] = {
            "paper1000": (c["sql"], "1000", False), "default200": (c["sql"], "200", False),
            "cores": (c["sql"], str(args.cores), False),
            "pq": (c["sql"].replace(f"{args.database}.", f"{copy}."), str(args.cores), False),
            "pq_cbo": (c["sql"].replace(f"{args.database}.", f"{copy}."), str(args.cores), True),
            "sizing": (c["sql"], n, False), "kg": (sql, n, False),
        }
        c.update(kg_sql=sql, kg_partitions=int(n), meta=meta, hints=sql.upper().count("BROADCAST("),
                 count_seconds=round(t1 - t0, 3), rewrite_seconds=round(time.perf_counter() - t1, 4),
                 times={a: [] for a in arms}, mismatches=[], errors=[])

    def run(case: dict, arm: str) -> tuple[float, list]:
        sql, partitions, cbo = plans[case["id"]][arm]
        spark.conf.set("spark.sql.shuffle.partitions", partitions)
        for k, v in CBO.items():
            spark.conf.set(k, v) if cbo else spark.conf.unset(k)
        t0 = time.perf_counter()
        rows = spark.sql(sql).collect()
        return time.perf_counter() - t0, canonical(rows)

    out = Path(args.out or f"eval/benchmark/spark/{args.database}_{datetime.now():%Y%m%d_%H%M}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    rng, truth = random.Random(args.seed), {}
    for rep in range(args.reps + 1):
        for c in cases:
            for arm in [a for a in ("default200", "pq") if a in arms] if rep == 0 else rng.sample(arms, len(arms)):
                try:
                    secs, rows = run(c, arm)
                except Exception as e:  # noqa: BLE001 — recorded, the run goes on
                    c["errors"].append([rep, arm, f"{type(e).__name__}: {str(e)[:300]}"])
                    print("ERROR", c["id"], arm, str(e)[:200], flush=True)
                    continue
                if c["id"] not in truth:
                    truth[c["id"]] = rows
                    c["rows"] = len(rows)
                elif rows != truth[c["id"]]:
                    c["mismatches"].append([rep, arm])
                if rep:
                    c["times"][arm].append(round(secs, 4))
        print(f"round {rep} done", flush=True)
        out.write_text(json.dumps({"args": vars(args), "cases": cases}, indent=1), encoding="utf-8")
    report(cases, arms)
    print("written", out, flush=True)
    await drop_all_sessions()   # the one load_row_counts opened; left open, the process never exits
    spark.stop()


def report(cases: list[dict], arms: list[str]) -> None:
    ok = [c for c in cases if all(c["times"][a] for a in arms)]
    med = {a: [statistics.median(c["times"][a]) for c in ok] for a in arms}
    print(f"\n{'case':6}{'rows':>7}{'part':>6}{'hint':>5}{'reord':>6}" + "".join(f"{a:>12}" for a in arms))
    for i, c in enumerate(ok):
        print(f"{c['id']:6}{c.get('rows', 0):7}{c['kg_partitions']:6}{c['hints']:5}"
              f"{str(bool(c['meta'].get('joins_reordered')))[0]:>6}" + "".join(f"{med[a][i]:12.2f}" for a in arms))
    print(f"{'TOTAL':30}" + "".join(f"{sum(med[a]):12.1f}" for a in arms))
    if "kg" in arms:
        rng = random.Random(0)
        for a in arms:
            if a == "kg" or not ok:
                continue
            # Speed-up of kg over arm `a`: geometric mean, bootstrap over queries.
            logs = [math.log(x / y) for x, y in zip(med[a], med["kg"])]
            boot = sorted(statistics.fmean(rng.choices(logs, k=len(logs))) for _ in range(5000))
            print(f"kg vs {a:11} {math.exp(statistics.fmean(logs)):.3f}x "
                  f"[95% CI {math.exp(boot[125]):.3f}-{math.exp(boot[4874]):.3f}]  "
                  f"faster in {sum(x > 0 for x in logs)}/{len(logs)}")
    print("mismatches:", {c["id"]: c["mismatches"] for c in cases if c["mismatches"]} or "none",
          "| errors:", {c["id"]: len(c["errors"]) for c in cases if c["errors"]} or "none",
          "| row-count lookup total:", round(sum(c["count_seconds"] for c in cases), 1), "s")


if __name__ == "__main__":
    asyncio.run(main())
