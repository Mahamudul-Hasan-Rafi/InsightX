"""
eval/pruning/needed_columns.py
──────────────────────────────
Derive, for each case, the set of columns a correct answer actually needs, by
parsing the cleaned reference SQL. This is the ground truth every schema-pruning
method is scored against.

    cd api
    python -m eval.pruning.needed_columns --ids eval/benchmark/2026-10-22/dev_ids.json

WHY THIS IS PARSED, NOT HAND-LISTED
───────────────────────────────────
The brief defines a needed column as one used in a JOIN key, WHERE, GROUP BY,
ORDER BY, or the output the question asks for. Every one of those is recoverable
from the reference's own parse tree, so hand-listing them would only add a
transcription error. Parsing also makes the ground truth regenerate itself when
a reference is cleaned, which matters because two references are already known
defective (H38, H55).

ALIASES ARE RESOLVED THROUGH sqlglot's SCOPE WALKER, NOT BY STRING MATCHING
──────────────────────────────────────────────────────────────────────────
A reference like `FROM PYEMPMAS e JOIN PYCODMAS c` carries `e.PYSTATUS`, and a
regex would record the column against the alias rather than the table. Worse,
the attendance references build eight or more CTEs and reuse short aliases
across them, so the same alias names different sources in different scopes.
`traverse_scope` resolves each column in the scope it appears in, which is the
only way to get `PYEMPMAS.PYSTATUS` rather than `e.PYSTATUS`.

CTE OUTPUTS ARE NOT SCHEMA COLUMNS
──────────────────────────────────
A column selected from a CTE is a computed intermediate, not something that
exists in the DDL, so counting it as "needed" would demand that a pruner keep a
column no table has. Only columns resolving to a REAL table are recorded; the
real-table set comes from the annotations, the same restriction that fixed an
earlier inflated proxy-recall measurement in this directory.

UNQUALIFIED COLUMNS ARE RECORDED AS AMBIGUOUS, NEVER GUESSED
────────────────────────────────────────────────────────────
In a single-source scope an unqualified column is unambiguous and is attributed
to that source. In a multi-source scope it is not, and attributing it to the
first table that happens to have a column of that name would quietly invent
ground truth. Those are counted and reported, so a recall number can be read
with the knowledge of how much of it rests on resolvable references.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
from collections import defaultdict
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"
DIALECT = "oracle"


async def live_schema(db) -> dict[str, set[str]]:
    """{TABLE: {COLUMN}} for every non-stale annotated table."""
    from sqlalchemy import text
    rows = (await db.execute(text(
        """SELECT upper(table_name) AS t, upper(column_name) AS c
           FROM column_annotations
           WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :tid
             AND schema_name = :s AND COALESCE(is_stale, false) = false"""),
        {"d": DS, "tid": TENANT, "s": SCHEMA})).all()
    out: dict[str, set[str]] = defaultdict(set)
    for t, c in rows:
        out[t].add(c)
    return dict(out)


def _qualified(tree, schema: dict[str, set[str]]):
    """
    Push table qualifiers onto every column sqlglot can resolve, using the real
    schema.

    Without this the attendance references leave 13-16 unqualified columns each,
    because they build eight or more CTEs and select bare column names inside
    them. Those unresolved columns would simply be absent from the ground truth,
    which inflates the recall of any pruner that drops them — the measurement
    would reward exactly the mistake it exists to catch.

    `qualify` is best-effort here: it raises on references it cannot fully
    resolve, and in that case the un-qualified tree is used and the leftovers are
    counted as ambiguous rather than attributed by guesswork.
    """
    try:
        from sqlglot.optimizer.qualify import qualify
        sg_schema = {t: {c: "UNKNOWN" for c in cols} for t, cols in schema.items()}
        return qualify(tree.copy(), schema=sg_schema, dialect=DIALECT,
                       validate_qualify_columns=False, infer_schema=True), True
    except Exception:  # noqa: BLE001 — resolution is an optimisation, not a gate
        return tree, False


def columns_used(sql: str, real_tables: set[str],
                 schema: dict[str, set[str]] | None = None
                 ) -> tuple[dict[str, set[str]], dict]:
    """
    ({TABLE: {COLUMN}}, diagnostics) for every column resolving to a real table.

    Returns empty on a parse failure rather than raising: a reference that will
    not parse is a reference problem, reported by the caller, and must not take
    the whole comparison down with it.
    """
    diag = {"parsed": False, "ambiguous": 0, "cte_cols": 0, "star": 0,
            "error": None, "qualified": False}
    try:
        tree = sqlglot.parse_one(sql, read=DIALECT)
    except Exception as exc:  # noqa: BLE001 — a bad reference is data, not a crash
        diag["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return {}, diag
    if tree is None:
        diag["error"] = "empty parse"
        return {}, diag
    diag["parsed"] = True
    if schema:
        tree, ok = _qualified(tree, schema)
        diag["qualified"] = ok

    needed: dict[str, set[str]] = defaultdict(set)
    for scope in traverse_scope(tree):
        # alias -> real table name, for sources in THIS scope only
        alias_to_table: dict[str, str] = {}
        real_in_scope: list[str] = []
        for alias, source in scope.sources.items():
            if isinstance(source, exp.Table):
                tname = source.name.upper()
                alias_to_table[alias.upper()] = tname
                if tname in real_tables:
                    real_in_scope.append(tname)
            # anything else (a sub-scope / CTE) is a computed source: skipped

        for col in scope.find_all(exp.Column):
            cname = (col.name or "").upper()
            if not cname:
                continue
            qual = (col.table or "").upper()
            if qual:
                tname = alias_to_table.get(qual, qual)
                if tname in real_tables:
                    needed[tname].add(cname)
                else:
                    diag["cte_cols"] += 1
            elif len(real_in_scope) == 1 and not scope.sources.keys() - alias_to_table.keys():
                # Single real source and nothing computed alongside it: the
                # attribution is forced, not guessed.
                needed[real_in_scope[0]].add(cname)
            else:
                diag["ambiguous"] += 1

        for _ in scope.find_all(exp.Star):
            diag["star"] += 1

    return {t: cs for t, cs in needed.items()}, diag


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ids", default="eval/benchmark/2026-10-22/dev_ids.json")
    ap.add_argument("--out", default="eval/benchmark/2026-10-23/needed_columns.json")
    args = ap.parse_args()

    from app.db.session import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        schema = await live_schema(db)
    real = set(schema)
    print(f"annotated tables: {len(real)}   columns: {sum(len(v) for v in schema.values()):,}")

    ids = json.load(open(args.ids, encoding="utf-8"))
    cases = {c["id"]: c for c in
             importlib.import_module("eval.datasets.orbhrm_golden").cases_for()}

    out: dict[str, dict] = {}
    tot_cols = tot_tabs = 0
    unparsed, ambiguous_cases = [], []
    for cid in ids:
        sql = cases[cid]["golden_sql"]
        needed, diag = columns_used(sql, real, schema)
        if not diag["parsed"]:
            unparsed.append((cid, diag["error"]))
        if diag["ambiguous"]:
            ambiguous_cases.append((cid, diag["ambiguous"]))
        n_cols = sum(len(v) for v in needed.values())
        tot_cols += n_cols
        tot_tabs += len(needed)
        out[cid] = {
            "question": cases[cid]["question"],
            "needed": {t: sorted(c) for t, c in sorted(needed.items())},
            "n_tables": len(needed), "n_columns": n_cols, "diag": diag,
        }
        print(f"  {cid}  tables={len(needed):>2} cols={n_cols:>3} "
              f"amb={diag['ambiguous']:>2} cte={diag['cte_cols']:>3}  "
              f"{cases[cid]['question'][:46]}")

    p = Path(args.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=1), encoding="utf-8")

    n = max(1, len(ids))
    print(f"\n{len(ids)} cases: mean {tot_tabs/n:.1f} tables, {tot_cols/n:.1f} columns needed")
    print(f"  total distinct columns in the annotated schema: "
          f"{sum(len(v) for v in schema.values()):,}")
    print(f"  so a perfect selector would show ~{100*tot_cols/n/max(1,sum(len(v) for v in schema.values())):.1f}% "
          f"of all columns per case")
    if unparsed:
        print(f"  UNPARSEABLE references ({len(unparsed)}): {unparsed}")
    nq = [c for c in ids if not out[c]["diag"].get("qualified")]
    print(f"  schema-qualified cleanly: {len(ids)-len(nq)}/{len(ids)}"
          + (f"   not qualified: {nq}" if nq else ""))
    if ambiguous_cases:
        print(f"  cases still holding unresolvable columns: {ambiguous_cases}")
    print(f"\nwrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
