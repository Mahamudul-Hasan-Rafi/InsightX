"""
api/scripts/report_relationship_coverage.py
───────────────────────────────────────────
ORBHRM accuracy plan, Phase C2 — does `table_relationships` (and the Apache AGE
join graph built from it) actually cover the joins the golden suite needs?

    .venv/Scripts/python.exe scripts/report_relationship_coverage.py
    .venv/Scripts/python.exe scripts/report_relationship_coverage.py --suite ekyc --out coverage.md

READ-ONLY. For every join in every scored reference SQL (via eval/footprint.py)
it reports:
  in_relationships  a table_relationships row joins those two tables, in either
                    direction (column-level match noted separately)
  age_path          Apache AGE resolves a join path between the two tables
  needs_join_rule   the reference ON clause is transformed (concatenation,
                    SUBSTR, ...) — a plain column-equality relationship would
                    mislead; it needs a `join_rule`
  has_join_rule     a matching relationship already carries one

Context: early ORBHRM runs showed 0 AGE edges, later ones 1-9, and the most
recent 0 again. This separates "the relationship is not recorded" from "it is
recorded but AGE does not return it" from "it needs a join rule".
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


async def run(suite_name: str, out: str | None) -> None:
    from dataclasses import replace
    from sqlalchemy import text

    from app.core.config import settings
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.schema_graph import find_join_paths_sync
    from eval.datasets import get_suite
    from eval.footprint import edge_tables, extract_footprint
    from eval.runner import _resolve_datasource_id

    suite = get_suite(suite_name)
    # (table pair) -> {cases, columns, transformed}
    pairs: dict[frozenset, dict] = {}
    for case in suite.cases_for():
        if case.get("grade_kind") == "caveat":
            continue
        fp = extract_footprint(case["golden_sql"], case.get("footprint"))
        for edge in fp.joins:
            tp = edge_tables(edge)
            if len(tp) != 2:
                continue
            info = pairs.setdefault(tp, {"cases": set(), "columns": set(), "transformed": False})
            info["cases"].add(case["id"])
            info["columns"].add(tuple(sorted(edge)))
            info["transformed"] |= edge in fp.transformed_joins

    async with AsyncSessionLocal() as db:
        suite = replace(suite, datasource_id=await _resolve_datasource_id(suite, db))
        rels = (await db.execute(text("""
            SELECT UPPER(from_table) ft, UPPER(from_column) fc, UPPER(to_table) tt,
                   UPPER(to_column) tc, discovery_method, join_condition
            FROM table_relationships
            WHERE datasource_id = :ds AND tenant_id = :tid AND schema_name = :schema
        """), {"ds": suite.datasource_id, "tid": suite.tenant, "schema": suite.schema})).mappings().all()

    by_pair: dict[frozenset, list] = {}
    for r in rels:
        by_pair.setdefault(frozenset({r["ft"], r["tt"]}), []).append(r)

    db_url = settings.database_url.replace("+asyncpg", "")
    lines = [
        f"# Relationship coverage — {suite.name.upper()} ({suite.schema})", "",
        f"{len(rels)} relationship row(s) stored; {len(pairs)} distinct table pair(s) joined by the suite.", "",
        "| Tables | Cases | In relationships | Provenance | AGE path | Needs join rule | Has join rule |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for tp, info in sorted(pairs.items(), key=lambda kv: sorted(kv[0])):
        a, b = sorted(tp)
        stored = by_pair.get(tp, [])
        try:
            paths = await asyncio.get_event_loop().run_in_executor(
                None, find_join_paths_sync, db_url, suite.datasource_id, [a, b])
            age = "yes" if paths else "no"
        except Exception as exc:  # noqa: BLE001
            age = f"error ({type(exc).__name__})"
        lines.append(
            f"| {a} ↔ {b} | {', '.join(sorted(info['cases']))} | "
            f"{'yes (' + str(len(stored)) + ')' if stored else '**no**'} | "
            f"{', '.join(sorted({s['discovery_method'] or '?' for s in stored})) or '—'} | {age} | "
            f"{'**yes**' if info['transformed'] else 'no'} | "
            f"{'yes' if any((s['join_condition'] or '').strip() for s in stored) else 'no'} |"
        )
    report = "\n".join(lines) + "\n"
    print(report)
    if out:
        Path(out).write_text(report, encoding="utf-8")
        print(f"Written: {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Report relationship/join-rule coverage for a golden suite")
    from eval.datasets import SUITE_NAMES
    ap.add_argument("--suite", choices=SUITE_NAMES, default="orbhrm")
    ap.add_argument("--out", default=None, help="Optional markdown output path.")
    a = ap.parse_args()
    asyncio.run(run(a.suite, a.out))
