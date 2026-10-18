"""Opt-in, independent column evaluation; leaves production flags unchanged.

From api/: python scripts/evaluate_columns.py --suite orbhrm_dump --reindex
The optional --debug-output explicitly exports identity text. No SQL is generated.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from dataclasses import replace

from _orbhrm_seed_common import assert_datasource
from sqlalchemy import text

from app.core.config import settings
from app.core.llm_factory import get_embed_fingerprint
from app.db.session import AsyncSessionLocal
from app.modules.nl_query.column_retrieval import index_columns, _SOURCE_SCOPE, _LIVE_JOIN
from eval.column_runner import run as evaluate
from eval.datasets import SUITE_NAMES, get_suite


async def run(args):
    suite = get_suite(args.suite)
    from eval.runner import _resolve_datasource_id
    async with AsyncSessionLocal() as db:
        suite = replace(suite,datasource_id=await _resolve_datasource_id(suite,db))
    original = settings.m3_column_index_enabled
    settings.m3_column_index_enabled = True
    try:
        params={"ds":suite.datasource_id,"tenant":suite.tenant,"schema":suite.schema}
        async with AsyncSessionLocal() as db:
            await assert_datasource(db,suite.datasource_id,suite.tenant)
            if args.reindex:
                stats=await index_columns(suite.datasource_id,suite.schema,suite.tenant,db)
                await db.commit()
                print("Column index:",json.dumps(stats),flush=True)
            model=await get_embed_fingerprint(tenant_id=suite.tenant,db=db)
            expected=(await db.execute(text(f"SELECT count(*) FROM column_annotations c WHERE {_SOURCE_SCOPE}"),params)).scalar()
            valid=(await db.execute(text(f"SELECT count(*) FROM m3_column_embeddings e {_LIVE_JOIN} "
                f"WHERE {_SOURCE_SCOPE} AND e.embed_model=:model"),{**params,"model":model})).scalar()
            if expected != valid:
                raise RuntimeError(f"column index incomplete: {valid}/{expected}; pass --reindex")
            normalized=(await db.execute(text(f"SELECT count(*) FROM column_annotations c WHERE {_SOURCE_SCOPE} "
                "AND length(trim(coalesce(c.business_description,'')))>0"),params)).scalar()
            blank_legacy=(await db.execute(text(f"SELECT count(*) FROM column_annotations c WHERE {_SOURCE_SCOPE} "
                "AND length(trim(coalesce(c.business_description,'')))=0 AND length(trim(coalesce(c.annotation,'')))=0"),params)).scalar()
            coverage={"indexed_columns":valid,"normalized_descriptions":normalized,
                "legacy_description_fallback":valid-normalized-blank_legacy,
                "physical_identity_fallback":blank_legacy,"embed_model":model}
            print("Column representation coverage:",json.dumps(coverage),flush=True)
            if args.debug_output:
                rows=(await db.execute(text(f"SELECT e.table_name,e.column_name,e.identity_text,e.embed_model "
                    f"FROM m3_column_embeddings e {_LIVE_JOIN} WHERE {_SOURCE_SCOPE} "
                    "ORDER BY e.table_name,e.column_name"),params)).mappings().all()
                Path(args.debug_output).write_text(json.dumps({"coverage":coverage,
                    "cards":[dict(r) for r in rows]},indent=2),encoding="utf-8")
        args.case=None; args.category=None
        args.index_coverage=coverage
        return await evaluate(args,suite)
    finally:
        settings.m3_column_index_enabled=original


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite",choices=SUITE_NAMES,default="orbhrm")
    parser.add_argument("--repeat",type=int,default=1)
    parser.add_argument("--reindex",action="store_true",help="Refresh this suite's scoped column cache before evaluation.")
    parser.add_argument("--debug-output",help="Explicit identity-card JSON export (contains metadata text).")
    args=parser.parse_args()
    if args.repeat < 1: parser.error("repeat must be positive")
    raise SystemExit(asyncio.run(run(args)))
