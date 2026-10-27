"""
eval/era_hr_retrieval_compare.py
────────────────────────────────
Compare the retrieval channels against each other, and compare the ranking
before the re-ranker with the table set the pipeline actually sent.

    cd api
    python -m eval.era_hr_retrieval_compare --out-dir eval/reports/<dir>

WHY ONE CALL IS ENOUGH FOR EVERY ARM
────────────────────────────────────
`context_builder.select_relevant_tables` fills its `diagnostics` list with, for
every candidate it saw, that candidate's rank in EACH channel plus its fused
rank: `document_dense_rank`, `identity_dense_rank`, `lexical_rank`,
`fused_rank`. So a single retrieval call per question yields four complete
rankings — dense-document-only, dense-identity-only, lexical-only, and the RRF
fusion — with no need to re-run retrieval once per configuration and no LLM
cost. The "after re-rank" arm is read from the table set each example actually
carried, which `eval.era_hr_benchmark` already recorded.

THE GOLD SET IS A PROXY, AND THAT IS THE MAIN CAVEAT
────────────────────────────────────────────────────
The golden cases carry reference SQL but no curated relevant-table label
(`footprint` is `{}` for every selected case). The gold set here is therefore
"the tables the reference SQL happens to use", intersected with the 62 real
annotated tables so CTE aliases and column names are not counted as tables.

That measures retrieval against ONE WAY OF WRITING the query, not against the
information the question needs. A different-but-correct formulation using
another table counts as a miss, so these are lower bounds on a correct
retriever's score, and the ABSOLUTE numbers should not be quoted as recall
against a real gold standard. The COMPARISON between arms is the useful part:
every arm is scored against the same proxy, so the ordering between them is
meaningful even though the levels are pessimistic.

A reference query is also often deliberately wide — the attendance-engine
references join seven or eight tables to rebuild a day-by-day ledger — which
makes precision@k structurally low for small k and is a property of the
reference, not of the retriever.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import uuid
from pathlib import Path

KS = (3, 5, 10)
ARMS = ("document_dense_rank", "identity_dense_rank", "lexical_rank", "fused_rank")
ARM_LABEL = {
    "document_dense_rank": "dense: whole-table document vector",
    "identity_dense_rank": "dense: identity/heading vector",
    "lexical_rank":        "lexical: ts_rank_cd (the BM25 analogue)",
    "fused_rank":          "hybrid: RRF over all three channels",
}
_TRE = re.compile(r"\b(?:FROM|JOIN)\s+(?:ORBHRM\.)?\"?([A-Z_][A-Z0-9_]*)\"?", re.I)


def ranking(diags: list[dict], field: str) -> list[str]:
    rows = [d for d in diags if d.get(field)]
    return [d["table"].upper() for d in sorted(rows, key=lambda d: (d[field], d["table"]))]


def metrics(ranked: list[str], gold: set[str]) -> dict:
    """Recall@k, Precision@k, MRR and nDCG@k for one ranking against one gold set."""
    out = {}
    if not gold:
        return out
    for k in KS:
        topk = ranked[:k]
        hit = len(set(topk) & gold)
        out[f"recall@{k}"] = hit / len(gold)
        out[f"precision@{k}"] = hit / k
        # Binary-relevance nDCG: every gold table is equally relevant, so the
        # ideal ranking puts min(k, |gold|) of them in the first positions.
        dcg = sum(1.0 / math.log2(i + 2) for i, t in enumerate(topk) if t in gold)
        ideal = sum(1.0 / math.log2(i + 2) for i in range(min(k, len(gold))))
        out[f"ndcg@{k}"] = (dcg / ideal) if ideal else 0.0
    rr = next((1.0 / i for i, t in enumerate(ranked, 1) if t in gold), 0.0)
    out["mrr"] = rr
    return out


def mean(dicts: list[dict], key: str) -> float:
    vals = [d[key] for d in dicts if key in d]
    return sum(vals) / len(vals) if vals else 0.0


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    out_dir = Path(args.out_dir)

    real = {t.upper() for t in json.loads(
        (out_dir / "real_tables.json").read_text(encoding="utf-8"))}
    recs = [json.loads(l) for l in
            (out_dir / "examples_final.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]

    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.context_builder import select_relevant_tables, MAX_TABLES_IN_CONTEXT
    from eval.era_hr_benchmark import DATASOURCE_ID, SCHEMA, TENANT

    per_arm: dict[str, list[dict]] = {a: [] for a in ARMS}
    after: list[dict] = []
    rows = []
    async with AsyncSessionLocal() as db:
        for r in recs:
            gold = {m.upper() for m in _TRE.findall(r.get("reference_sql") or "")} & real
            if not gold:
                continue
            diags: list[dict] = []
            await select_relevant_tables(
                DATASOURCE_ID, SCHEMA, TENANT, r["question"], db,
                top_k=MAX_TABLES_IN_CONTEXT, allowed_tables=None, diagnostics=diags,
                suppress_query_telemetry=True)
            row = {"id": r["example_id"], "gold": sorted(gold), "candidates": len(diags)}
            for arm in ARMS:
                m = metrics(ranking(diags, arm), gold)
                per_arm[arm].append(m)
                row[arm] = round(m.get("recall@10", 0.0), 3)
            # The set the pipeline actually sent, after re-rank and every append.
            sent = [t.upper() for t in
                    (next((s for s in r.get("stages") or []
                           if s.get("stage") == "schema_retrieval"), {}).get("output") or [])]
            ma = metrics(sent, gold)
            after.append(ma)
            row["after_rerank_recall"] = round(ma.get("recall@10", 0.0), 3)
            row["sent"] = len(sent)
            rows.append(row)
            print(f"  {r['example_id']:5} gold={len(gold):>2} cand={len(diags):>3} "
                  f"doc={row['document_dense_rank']:.2f} ident={row['identity_dense_rank']:.2f} "
                  f"lex={row['lexical_rank']:.2f} hybrid={row['fused_rank']:.2f} "
                  f"sent={row['after_rerank_recall']:.2f}", flush=True)

    n = len(rows)
    L = [f"# Retrieval comparison — {n} examples with a non-empty proxy gold set", "",
         "Gold set = tables used by the reference SQL, restricted to the 62 real "
         "annotated tables. **A proxy, not a curated label** — see the module "
         "docstring. Compare the arms against each other; do not quote the "
         "absolute levels as recall against a true gold standard.", "",
         "## Channels, before the LLM re-ranker", "",
         "| Arm | " + " | ".join(f"R@{k}" for k in KS) + " | " +
         " | ".join(f"P@{k}" for k in KS) + " | " +
         " | ".join(f"nDCG@{k}" for k in KS) + " | MRR |",
         "| --- | " + " | ".join("---" for _ in range(3 * len(KS) + 1)) + " |"]
    for arm in ARMS:
        d = per_arm[arm]
        cells = ([f"{mean(d, f'recall@{k}'):.3f}" for k in KS] +
                 [f"{mean(d, f'precision@{k}'):.3f}" for k in KS] +
                 [f"{mean(d, f'ndcg@{k}'):.3f}" for k in KS] +
                 [f"{mean(d, 'mrr'):.3f}"])
        L.append(f"| {ARM_LABEL[arm]} | " + " | ".join(cells) + " |")

    base, hyb = per_arm["document_dense_rank"], per_arm["fused_rank"]
    L += ["", "## Hybrid fusion versus the single best dense channel", "",
          "| Metric | dense document | hybrid RRF | absolute delta | % delta |",
          "| --- | --- | --- | --- | --- |"]
    for key in [f"recall@{k}" for k in KS] + [f"ndcg@{k}" for k in KS] + ["mrr"]:
        a, b = mean(base, key), mean(hyb, key)
        pct = f"{100.0*(b-a)/a:+.1f}%" if a else "n/a"
        L.append(f"| {key} | {a:.3f} | {b:.3f} | {b-a:+.3f} | {pct} |")

    L += ["", "## Before the re-ranker versus what the pipeline actually sent", "",
          "The 'sent' arm is the final `selected_tables` for each example — after "
          "the LLM re-ranker, the join-hub bridges, value grounding and rule "
          "`required_tables`. It is a SET of ~15 tables, not a ranking, so only "
          "recall over that set is meaningful; rank metrics are omitted rather "
          "than faked.", "",
          "| Arm | mean recall over the tables the model received |",
          "| --- | --- |",
          f"| hybrid RRF, top 10 before re-rank | {mean(hyb, 'recall@10'):.3f} |",
          f"| what the pipeline actually sent | {mean(after, 'recall@10'):.3f} |"]

    L += ["", "## Per example (recall@10 by arm; 'sent' = final table set)", "",
          "| id | gold | cand | dense doc | dense ident | lexical | hybrid | sent | #sent |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        L.append(f"| {r['id']} | {len(r['gold'])} | {r['candidates']} | "
                 f"{r['document_dense_rank']:.2f} | {r['identity_dense_rank']:.2f} | "
                 f"{r['lexical_rank']:.2f} | {r['fused_rank']:.2f} | "
                 f"{r['after_rerank_recall']:.2f} | {r['sent']} |")

    text = "\n".join(L)
    (out_dir / "retrieval_comparison.md").write_text(text, encoding="utf-8")
    (out_dir / "retrieval_comparison.json").write_text(
        json.dumps({"per_example": rows,
                    "means": {a: {k: mean(per_arm[a], k) for k in
                                  [f"recall@{x}" for x in KS] + [f"precision@{x}" for x in KS] +
                                  [f"ndcg@{x}" for x in KS] + ["mrr"]} for a in ARMS},
                    "sent": {"recall@10": mean(after, "recall@10")}},
                   indent=1), encoding="utf-8")
    print("\n" + text)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
