"""Export a human curation worklist or import reviewed structured patches.

Examples (from api/):
  python scripts/curate_annotations.py export --output worklist.json --suite orbhrm
  python scripts/curate_annotations.py import --input reviewed.json
  python scripts/curate_annotations.py import --input reviewed.json --apply

Destination comes from CLI scope, never file provenance. Import fails closed
on live introspection errors, previews every patch, and never writes legacy
prose, quality/governance flags, relationship rules or drift-tracking facts.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from collections import Counter
from pathlib import Path

from _orbhrm_seed_common import base_parser, assert_datasource
from sqlalchemy import select
from app.db.models.annotation import TableAnnotation, ColumnAnnotation
from app.db.session import AsyncSessionLocal
from app.modules.annotations.normalized import (
    TABLE_FIELDS, COLUMN_FIELDS, TableMetadata, ColumnMetadata, metadata_values, apply_metadata,
)

FORMAT = "insightx.annotation-curation"


def validate_entries(document):
    if not isinstance(document, dict) or document.get("format") != FORMAT or document.get("format_version") != 1:
        raise ValueError("unsupported curation format/version")
    entries = document.get("entries")
    if not isinstance(entries, list):
        raise ValueError("entries must be a list")
    seen, reviewed = set(), []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("each entry must be an object")
        table, column = entry.get("table"), entry.get("column")
        if not isinstance(table, str) or not table.strip() or table != table.strip() or (column is not None and
                (not isinstance(column, str) or not column.strip() or column != column.strip())):
            raise ValueError("each entry requires a table and optional nonblank column")
        key = (table.casefold(), column.casefold() if column is not None else None)
        if key in seen:
            raise ValueError(f"duplicate curation target: {key}")
        seen.add(key)
        fields = entry.get("fields", {})
        allowed = COLUMN_FIELDS if column is not None else TABLE_FIELDS
        if not isinstance(fields, dict) or set(fields) - set(allowed):
            raise ValueError(f"unknown structured fields for {key}")
        payload = (ColumnMetadata if column is not None else TableMetadata).model_validate(fields)
        if entry.get("reviewed") is not None and type(entry["reviewed"]) is not bool:
            raise ValueError("reviewed must be a boolean")
        if entry.get("reviewed") is True:
            reviewed.append((table, column, payload))
    return reviewed


def usage_counts(suite_name, scorecard):
    table_usage, column_usage, misses = Counter(), Counter(), Counter()
    miss_evidence = set()
    if suite_name:
        from eval.datasets import get_suite
        from eval.footprint import column_footprint
        suite = get_suite(suite_name)
        try:
            cases = suite.cases_for(include_excluded=True)
        except TypeError:
            cases = suite.cases_for()
        for case in cases:
            fp = column_footprint(case,suite.name)
            table_usage.update(fp.tables); column_usage.update(fp.columns)
    if scorecard:
        sc = json.loads(Path(scorecard).read_text(encoding="utf-8"))
        for case in sc.get("cases", sc.get("records", [])):
            m = case.get("retrieval", {})
            if "missing_tables" in m:
                miss_evidence.add("table")
            if "missing_retrieved_columns" in m:
                miss_evidence.add("column")
            misses.update(m.get("missing_tables", []))
            misses.update(tuple(x) for x in m.get("missing_retrieved_columns", []))
    return table_usage, column_usage, misses, miss_evidence


async def run(args):
    ds = uuid.UUID(args.datasource_id)
    async with AsyncSessionLocal() as db:
        await assert_datasource(db, args.datasource_id, args.tenant)
        tables = (await db.execute(select(TableAnnotation).where(
            TableAnnotation.datasource_id==ds, TableAnnotation.tenant_id==args.tenant,
            TableAnnotation.schema_name==args.schema))).scalars().all()
        columns = (await db.execute(select(ColumnAnnotation).where(
            ColumnAnnotation.datasource_id==ds, ColumnAnnotation.tenant_id==args.tenant,
            ColumnAnnotation.schema_name==args.schema))).scalars().all()
        if args.command == "export":
            tu, cu, misses, miss_evidence = usage_counts(args.suite,args.scorecard)
            entries = []
            for row, col in [(r,None) for r in tables] + [(r,r.column_name) for r in columns]:
                fields = COLUMN_FIELDS if col is not None else TABLE_FIELDS
                legacy = row.annotation if col is not None else row.description
                normalized = metadata_values(row, fields)
                key = (row.table_name.upper(),col.upper()) if col else row.table_name.upper()
                entries.append({"table":row.table_name,"column":col,"legacy_annotation":legacy,
                    "fields":normalized,"reviewed":False,"data_quality_flag":row.data_quality_flag,
                    "coverage_note":row.coverage_note,"is_stale":row.is_stale,
                    "gold_usage_frequency":(cu[key] if col else tu[key]) if args.suite else None,
                    "retrieval_miss_frequency":misses[key] if ("column" if col else "table") in miss_evidence else None,
                    "blank_annotation":not bool((legacy or "").strip()),
                    "short_annotation":len((legacy or "").strip())<40,
                    "suggested_fields_needing_review":[k for k in fields if not normalized[k]]})
            entries.sort(key=lambda r:(r["table"],r["column"] or ""))
            document = {"format":FORMAT,"format_version":1,"entries":entries,
                        "source":{"datasource_id":args.datasource_id,"tenant":args.tenant,"schema":args.schema}}
            Path(args.output).write_text(json.dumps(document,indent=2,ensure_ascii=False),encoding="utf-8")
            print(f"Exported {len(entries)} curation entries to {args.output}")
            return
        reviewed = validate_entries(json.loads(Path(args.input).read_text(encoding="utf-8")))
        # Require a positive live existence check for EVERY reviewed target.
        from app.modules.datasources.service import get_datasource_runtime_config
        from app.modules.datasources.schema_inspector import inspect_table_columns
        config = await get_datasource_runtime_config(args.datasource_id,args.tenant,db)
        known = {}
        for table, _, _ in reviewed:
            if table not in known:
                known[table] = {c["name"] for c in await inspect_table_columns(config,args.schema,table)}
                if not known[table]:
                    raise ValueError(f"table {table!r} could not be positively validated")
        trows = {r.table_name:r for r in tables}
        crows = {(r.table_name,r.column_name):r for r in columns}
        proposals = []
        for table, column, payload in reviewed:
            if column is not None and column not in known[table]:
                raise ValueError(f"unknown column {table}.{column}")
            row = crows.get((table,column)) if column is not None else trows.get(table)
            proposed = payload.model_dump(exclude_unset=True)
            changed = {k:{"before":getattr(row,k,None),"after":v} for k,v in proposed.items()
                       if getattr(row,k,None) != v}
            if changed:
                proposals.append((table,column,row,payload))
                print(json.dumps({"table":table,"column":column,"changes":changed},ensure_ascii=False))
        if not args.apply:
            print(f"DRY RUN: {len(proposals)} targets would change; pass --apply to write.")
            return
        for table,column,row,payload in proposals:
            fields = COLUMN_FIELDS if column is not None else TABLE_FIELDS
            if row is None:
                model = ColumnAnnotation if column is not None else TableAnnotation
                row = model(datasource_id=ds,tenant_id=args.tenant,schema_name=args.schema,table_name=table,
                            **({"column_name":column} if column is not None else {}))
                db.add(row)
            apply_metadata(row,payload,fields)
        if proposals:
            from app.modules.nl_query.result_cache import bump_context_version, get_cache
            await bump_context_version(args.datasource_id,db)
            await db.commit()
            get_cache().invalidate_datasource(args.datasource_id,args.schema)
            from app.modules.nl_query.context_builder import index_single_table
            for table in sorted({p[0] for p in proposals}):
                try:
                    if await index_single_table(args.datasource_id,args.schema,table,args.tenant,db):
                        await db.commit()
                    else:
                        await db.rollback()
                        print(f"Reindex incomplete: {table}; annotations were committed.")
                except Exception as exc:
                    await db.rollback()
                    print(f"Reindex failed for {table}: {type(exc).__name__}; annotations were committed.")
        print(f"APPLIED: {len(proposals)} reviewed targets.")


def main():
    parser = base_parser("Safe structured annotation curation; dry-run import by default.")
    parser.add_argument("command",choices=("export","import"))
    parser.add_argument("--output"); parser.add_argument("--input")
    parser.add_argument("--suite",choices=("orbhrm","ekyc")); parser.add_argument("--scorecard")
    args = parser.parse_args()
    if (args.command == "export" and not args.output) or (args.command == "import" and not args.input):
        parser.error("export requires --output; import requires --input")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
