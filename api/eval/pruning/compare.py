"""
eval/pruning/compare.py
───────────────────────
Score every column-selection method against the parsed ground truth, offline.

    cd api
    python -m eval.pruning.compare --tables-from eval/reports/2026-10-23-baseline

WHY OFFLINE FIRST
─────────────────
Accuracy is the only acceptance criterion (brief 5.4), but running every method
end-to-end costs a benchmark run each. Recall, precision and token cost are
computable without a single LLM call, and a method that drops needed columns on
dev cannot do better than the baseline on accuracy — it can only do worse. So
this stage cheaply rejects the non-starters, and only the survivors are run.

THE METRIC THAT DECIDES IS RECALL, NOT PRECISION
────────────────────────────────────────────────
Precision buys tokens; recall protects the answer. A dropped needed column does
not make the model fail loudly, it makes it substitute a present-but-wrong
column and return a confident wrong number — the failure mode this codebase
already documents as the reason column pruning was never switched on. So every
recall miss is listed by name, per case, rather than folded into an average.

TABLES COME FROM A REAL RUN
───────────────────────────
Column selection is scored over the tables RETRIEVAL ACTUALLY CHOSE, read from
a benchmark run's `schema_retrieval` stage — not over the tables the reference
happens to use. Scoring against reference tables would measure a selector that
never has to cope with retrieval's own mistakes, and would flatter every method
equally.
"""
from __future__ import annotations

from typing import Any

import argparse
import asyncio
import json
from pathlib import Path

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"


def approx_tokens(text: str) -> int:
    """
    Characters / 4. The brief asks for the generator's tokenizer; z-ai does not
    publish one and OpenRouter exposes no tokenizer endpoint, so this is an
    explicit approximation used ONLY to compare methods against each other.
    Absolute token counts come from token_usage_log on the real runs.
    """
    return len(text) // 4


def load_selected_tables(run_dir: Path) -> dict[str, list[str]]:
    """{case_id: [tables]} from a run's schema_retrieval stage."""
    out: dict[str, list[str]] = {}
    f = run_dir / "examples.jsonl"
    if not f.exists():
        return out
    for line in f.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        for s in (r.get("stages") or []):
            if s.get("stage") == "schema_retrieval" and s.get("output"):
                out[r["example_id"]] = [t.upper() for t in s["output"]]
                break
    return out


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--needed", default="eval/benchmark/2026-10-23/needed_columns.json")
    ap.add_argument("--tables-from", default="eval/reports/2026-10-23-baseline")
    ap.add_argument("--out", default="eval/benchmark/2026-10-23/pruning_comparison.json")
    ap.add_argument("--with-embedding", action="store_true",
                    help="include the embedding method (local, free, slower)")
    args = ap.parse_args()

    from app.db.session import AsyncSessionLocal
    from eval.pruning import methods as M

    needed_all = json.load(open(args.needed, encoding="utf-8"))
    sel_tables = load_selected_tables(Path(args.tables_from))
    if not sel_tables:
        print(f"No schema_retrieval stages in {args.tables_from} — run the baseline first.")
        return 1
    cases = [c for c in needed_all if c in sel_tables]
    print(f"scoring {len(cases)} case(s) with real retrieved tables "
          f"(of {len(needed_all)} with ground truth)\n")

    async with AsyncSessionLocal() as db:
        meta = await M.SchemaMeta.load(datasource_id=DS, schema_name=SCHEMA,
                                       tenant_id=TENANT, db=db)
        embedder = None
        if args.with_embedding:
            from app.core.llm_factory import get_embeddings
            embedder = await get_embeddings(tenant_id=TENANT, db=db)

        # Variants sweep the question-driven budget on top of the shared floor,
        # to locate the point where recall starts to cost accuracy rather than
        # guessing one. floor_only is the extreme: no question signal at all.
        specs: list[tuple[str, Any]] = [
            ("full", M.m_full),
            ("deterministic", M.m_deterministic),
            ("lexical_k8", lambda t, q, m, **k: M.m_lexical_tight(t, q, m, top_k=8)),
            ("lexical_k4", lambda t, q, m, **k: M.m_lexical_tight(t, q, m, top_k=4)),
            ("floor_only", lambda t, q, m, **k: M.m_lexical_tight(t, q, m, top_k=0)),
        ]
        if embedder is not None:
            specs.append(("embedding_k10", M.m_embedding))
            specs.append(("embedding_k4", M.m_embedding))

        results: dict[str, dict] = {}
        for name, fn in specs:
            per_case = []
            for cid in cases:
                q = needed_all[cid]["question"]
                tables = sel_tables[cid]
                if name.startswith("embedding"):
                    sel = await fn(tables, q, meta, embedder=embedder,
                                   top_k=int(name.rsplit("k", 1)[1]))
                else:
                    sel = fn(tables, q, meta)

                need = {t: set(cs) for t, cs in needed_all[cid]["needed"].items()}
                # Only needed columns on tables retrieval actually selected can
                # be judged here; a needed table that retrieval MISSED is a
                # retrieval failure and is counted separately so it cannot be
                # charged to the pruner.
                missing_tables = sorted(set(need) - set(tables))
                judgeable = {t: cs for t, cs in need.items() if t in sel}
                need_n = sum(len(v) for v in judgeable.values())
                hit, misses = 0, []
                for t, cs in judgeable.items():
                    got = sel.get(t, set())
                    hit += len(cs & got)
                    for c in sorted(cs - got):
                        misses.append(f"{t}.{c}")
                kept = sum(len(v) for v in sel.values())
                ddl = M.render_ddl(sel, meta)
                per_case.append({
                    "case": cid, "tables": len(tables),
                    "needed": need_n, "hit": hit,
                    "recall": hit / need_n if need_n else 1.0,
                    "kept": kept,
                    "precision": hit / kept if kept else 0.0,
                    "chars": len(ddl), "tokens": approx_tokens(ddl),
                    "misses": misses, "missing_tables": missing_tables,
                })
            results[name] = {"per_case": per_case}

        # compact format, same columns as the best structural method
        comp_case = []
        for cid in cases:
            sel = M.m_lexical_tight(sel_tables[cid], needed_all[cid]["question"],
                                    meta, top_k=4)
            ddl = M.render_ddl(sel, meta, compact=True)
            comp_case.append({"case": cid, "chars": len(ddl), "tokens": approx_tokens(ddl)})
        results["lexical_k4__compact_format"] = {"per_case": comp_case}

    n = len(cases)
    print(f"{'method':32}{'recall':>9}{'prec':>8}{'cols':>7}{'tokens':>9}{'vs full':>9}{'misses':>8}")
    base_tok = sum(c["tokens"] for c in results["full"]["per_case"]) / n
    summary = {}
    for name, r in results.items():
        pc = r["per_case"]
        tok = sum(c["tokens"] for c in pc) / n
        if "recall" in pc[0]:
            rec = sum(c["hit"] for c in pc) / max(1, sum(c["needed"] for c in pc))
            prec = sum(c["hit"] for c in pc) / max(1, sum(c["kept"] for c in pc))
            cols = sum(c["kept"] for c in pc) / n
            nmiss = sum(len(c["misses"]) for c in pc)
            print(f"  {name:30}{rec:>9.3f}{prec:>8.3f}{cols:>7.0f}{tok:>9,.0f}"
                  f"{100*(tok-base_tok)/base_tok:>8.0f}%{nmiss:>8}")
            summary[name] = {"recall": rec, "precision": prec, "mean_cols": cols,
                             "mean_tokens": tok, "total_misses": nmiss}
        else:
            print(f"  {name:30}{'-':>9}{'-':>8}{'-':>7}{tok:>9,.0f}"
                  f"{100*(tok-base_tok)/base_tok:>8.0f}%{'-':>8}")
            summary[name] = {"mean_tokens": tok}

    print("\nrecall misses by method (a dropped needed column is a silent wrong answer):")
    for name, r in results.items():
        pc = r["per_case"]
        if "misses" not in pc[0]:
            continue
        bad = [(c["case"], c["misses"]) for c in pc if c["misses"]]
        if not bad:
            print(f"  {name}: none")
            continue
        print(f"  {name}: {len(bad)} case(s)")
        for cid, ms in bad[:6]:
            print(f"      {cid}: {', '.join(ms[:8])}{' …' if len(ms) > 8 else ''}")

    miss_tabs = {c["case"]: c["missing_tables"]
                 for c in results["full"]["per_case"] if c["missing_tables"]}
    print(f"\nneeded tables RETRIEVAL missed (not the pruner's fault): "
          f"{len(miss_tabs)} case(s)")
    for cid, ts in list(miss_tabs.items())[:8]:
        print(f"      {cid}: {ts}")

    p = Path(args.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"summary": summary, "detail": results}, indent=1),
                 encoding="utf-8")
    print(f"\nwrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
