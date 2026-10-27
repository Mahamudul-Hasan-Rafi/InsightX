"""
eval/trace_one.py
─────────────────
Run ONE question end to end and dump what every context stage contributed.

    cd api
    python -m eval.trace_one --question "How many employees are in the ADMINISTRATION division?"

WHY THIS EXISTS SEPARATELY FROM THE BENCHMARK HARNESS
─────────────────────────────────────────────────────
`era_hr_benchmark` records per-stage CHAR COUNTS, which is the right grain for
comparing thirty cases. It does not record WHICH few-shot examples were chosen,
WHICH code domains fired, or what the assembled prompt actually said — and those
are exactly the questions you ask when one answer looks wrong.

The pipeline is run once, unmodified, and the state it returns is read. Nothing
here re-implements a selection step, so what is printed is what the model was
really given; the one exception is the per-table column breakdown, which calls
the SAME selector `build_schema_context` calls, with the same arguments, because
the kept/dropped split is not retained on the state.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"


def rule(title: str) -> str:
    return f"\n{'=' * 78}\n{title}\n{'=' * 78}"


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--question", required=True)
    ap.add_argument("--out-dir", default="eval/benchmark/2026-10-23/trace")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    import importlib
    from app.db.session import AsyncSessionLocal
    from app.core.config import settings
    from app.modules.nl_query import context_builder as cb
    from app.modules.nl_query.column_pruner import select_ddl_columns

    bench = importlib.import_module("eval.era_hr_benchmark")

    print(rule("0. CONFIGURATION"))
    for k in ("ddl_column_pruning_enabled", "ddl_column_match_budget",
              "ddl_column_min_table_columns", "ddl_column_annotation_max_chars",
              "ddl_table_prose_max_chars", "code_domain_grounding_enabled",
              "few_shot_enabled", "known_mistakes_enabled",
              "query_rules_max_chars", "semantic_critic_enabled",
              "semantic_critic_model_override", "openrouter_pinned_provider",
              "openrouter_seed"):
        print(f"  {k:34}{getattr(settings, k)}")

    print(rule("1. PIPELINE RUN"))
    print(f"  question: {args.question}")
    async with AsyncSessionLocal() as db:
        state, ms = await bench.run_pipeline(args.question, db)
    print(f"  route={state.get('route')}  relation="
          f"{(state.get('intent_contract') or {}).get('relation')}  {ms:.0f} ms")

    tables = [t.upper() for t in (state.get("selected_tables") or [])]
    print(rule("2. TABLE SELECTION"))
    print(f"  {len(tables)} table(s) selected:")
    for t in tables:
        print(f"      {t}")
    tr = state.get("retrieval_trace")
    if isinstance(tr, dict) and tr:
        print(f"  retrieval trace keys: {sorted(map(str, tr))[:10]}")
    elif isinstance(tr, list) and tr:
        print(f"  retrieval trace: {len(tr)} entries; first = "
              f"{json.dumps(tr[0], default=str)[:200]}")

    print(rule("3. COLUMN PRUNING (per table)"))
    async with AsyncSessionLocal() as db:
        keep = await select_ddl_columns(
            datasource_id=DS, schema_name=SCHEMA, tenant_id=TENANT,
            table_names=tables, question=args.question, db=db)
        from sqlalchemy import text
        allcols = {}
        rows = (await db.execute(text(
            """SELECT upper(table_name) t, upper(column_name) c
               FROM column_annotations
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s
                 AND COALESCE(is_stale,false) = false"""),
            {"d": DS, "s": SCHEMA})).all()
        for t, c in rows:
            allcols.setdefault(t, set()).add(c)

    if keep is None:
        print("  pruning returned None -> full DDL shown")
    else:
        tot_all = tot_keep = 0
        print(f"  {'table':34}{'all':>5}{'kept':>6}{'dropped':>9}")
        for t in tables:
            a = len(allcols.get(t, set())); k = len(keep.get(t, set()))
            tot_all += a; tot_keep += k
            print(f"  {t:34}{a:>5}{k:>6}{a-k:>9}")
        print(f"  {'TOTAL':34}{tot_all:>5}{tot_keep:>6}{tot_all-tot_keep:>9}"
              f"   ({100*(tot_all-tot_keep)/max(1,tot_all):.1f}% dropped)")
        for t in tables[:3]:
            print(f"\n    {t} kept: {sorted(keep.get(t, set()))}")

    print(rule("4. QUERY RULES APPLIED"))
    applied = state.get("query_rules_applied") or []
    dropped = state.get("query_rules_dropped") or []
    print(f"  {len(applied)} rule(s) applied, {len(dropped)} dropped over budget")
    for r in applied:
        print(f"      [{r.get('id','?')}] {r.get('title')}"
              f"{'  required_tables=' + str(r.get('required_tables')) if r.get('required_tables') else ''}")
    for r in dropped:
        print(f"      DROPPED: {r.get('title')}")

    print(rule("5. CODE DOMAIN GROUNDING"))
    hits = state.get("code_domain_hits") or []
    ctx = state.get("code_domain_context") or ""
    print(f"  {len(hits)} domain(s), block {len(ctx)} chars")
    for h in hits:
        print(f"      {h.get('discriminator_column')}={h.get('discriminator_value')} "
              f"label={h.get('domain_label')!r} via {h.get('table_name')} "
              f"values={len(h.get('values') or [])} reason={h.get('reason')}")
    if ctx:
        print("\n  --- block as rendered ---")
        for ln in ctx.splitlines()[:22]:
            print(f"      {ln[:150]}")

    print(rule("6. RESOLVED BUSINESS TERMS"))
    rt = state.get("resolved_terms") or []
    print(f"  {len(rt)} term(s)")
    for t in rt:
        print(f"      {t.get('keyword')!r} -> {t.get('resolves_to')}")

    print(rule("7. FEW-SHOT EXAMPLES"))
    fs = state.get("few_shot_examples") or ""
    qs = re.findall(r"^-- Question: (.+)$", fs, re.M)
    print(f"  block {len(fs)} chars, {len(qs)} example(s)")
    for q in qs:
        print(f"      {q[:110]}")

    print(rule("8. KNOWN FAILURES / MISTAKES"))
    km = state.get("known_mistakes") or ""
    print(f"  block {len(km)} chars")
    for ln in km.splitlines():
        if ln.strip().startswith("--") and len(ln.strip()) > 4:
            print(f"      {ln.strip()[:140]}")

    print(rule("9. FINAL PROMPT COMPOSITION"))
    comp = state.get("prompt_composition") or {}
    total = comp.get("total") or 1
    for k, v in sorted(comp.items(), key=lambda kv: -(kv[1] if isinstance(kv[1], int) else 0)):
        if isinstance(v, int) and v:
            print(f"  {k:22}{v:>9,} chars{100*v/total:>7.1f}%")
        elif not isinstance(v, int):
            print(f"  {k:22}{v}")

    print(rule("10. GENERATED SQL"))
    sql = (state.get("generated_sql") or "").strip()
    print(sql or "  (none)")

    print(rule("11. VALIDATION / CRITIC"))
    print(f"  critic status : {state.get('critic_status')}")
    print(f"  critic issues : {state.get('critic_issues')}")
    print(f"  review caveats: {state.get('review_caveats')}")
    print(f"  retries       : syntax={state.get('syntax_retry_count')} "
          f"exec={state.get('execution_retry_count')} critic={state.get('critic_retry_count')}")

    print(rule("12. EXECUTION RESULT"))
    cols = state.get("columns") or []
    rws = state.get("rows") or []
    print(f"  columns: {cols}")
    print(f"  rows   : {len(rws)}")
    for r in rws[:12]:
        print(f"      {r}")
    if state.get("execution_error"):
        print(f"  ERROR: {state.get('execution_error')}")
    print(f"\n  narrative: {(state.get('narrative') or '')[:400]}")

    # full artefacts to disk
    (out / "state.json").write_text(
        json.dumps({k: v for k, v in state.items()
                    if isinstance(v, (str, int, float, bool, list, dict, type(None)))},
                   indent=1, default=str), encoding="utf-8")
    for name, body in (("schema_context.txt", state.get("schema_context")),
                       ("few_shot.txt", fs), ("known_mistakes.txt", km),
                       ("code_domains.txt", ctx),
                       ("query_rules.txt", state.get("query_rules_context")),
                       ("generated_sql.sql", sql)):
        if body:
            (out / name).write_text(str(body), encoding="utf-8")
    print(f"\nartefacts written to {out}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
