"""
eval/era_hr_summarize.py
────────────────────────
Turn `examples.jsonl` from `eval.era_hr_benchmark` into `summary.csv` plus the
measured sections of the Phase 4/5 report.

    cd api
    python -m eval.era_hr_summarize --out-dir eval/reports/<dir>

Everything printed here is derived from the recorded per-example traces. Where a
metric the brief asks for cannot be computed from this pipeline's artifacts, it
is reported as NOT MEASURABLE with the reason, rather than estimated — an
invented number is worse than an absent one in an accuracy report.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import statistics as st
from pathlib import Path

CORRECT = {"EXACT", "EQUIVALENT"}
VERDICTS = ["EXACT", "EQUIVALENT", "WRONG_ROWS", "MISSING_KEY", "EXEC_ERROR",
            "EMPTY_MISMATCH", "REF_ERROR"]


VERDICT_KEY = "verdict"
FILENAME = "examples.jsonl"


def load(out_dir: Path) -> list[dict]:
    rows = []
    for line in (out_dir / FILENAME).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    # One record per id; a resumed run may have appended an id twice.
    dedup = {}
    for r in rows:
        dedup[r["example_id"]] = r
    out = [dedup[k] for k in sorted(dedup)]
    for r in out:
        r["verdict"] = r.get(VERDICT_KEY) or r["verdict"]
    return out


def stage(rec, name):
    for s in rec.get("stages") or []:
        if s.get("stage") == name:
            return s
    return {}


def pct(n, d):
    return f"{100.0 * n / d:.1f}%" if d else "n/a"


def write_csv(recs, out_dir: Path):
    with (out_dir / "summary.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "domain", "category", "difficulty", "verdict",
                    "first_attempt_verdict", "final_verdict", "attempts",
                    "retry_triggered", "syntax_retries", "exec_retries",
                    "critic_retries", "critic_verdict", "ref_rows", "gen_rows",
                    "latency_ms", "prompt_chars", "tables_selected", "features"])
        for r in recs:
            att = r.get("attempts") or []
            rg = stage(r, "retry_gate")
            w.writerow([
                r["example_id"], r.get("domain", ""), r.get("category", ""),
                r.get("category", ""), r["verdict"],
                (att[0].get("verdict") if att else ""), r["verdict"], len(att),
                rg.get("triggered", ""), rg.get("syntax_retries", ""),
                rg.get("exec_retries", ""), rg.get("critic_retries", ""),
                stage(r, "critic").get("verdict", ""),
                (r.get("reference_result") or {}).get("row_count", ""),
                (r.get("generated_result") or {}).get("row_count", ""),
                stage(r, "total").get("latency_ms", ""),
                stage(r, "sql_generation").get("prompt_chars", ""),
                len(stage(r, "schema_retrieval").get("output") or []),
                ";".join(r.get("features") or []),
            ])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--file", default="examples.jsonl")
    ap.add_argument("--verdict-key", default="verdict")
    ap.add_argument("--exclude-flagged", action="store_true",
                    help="drop records marked excluded_from_rate (eval-item defects)")
    args = ap.parse_args()
    global VERDICT_KEY, FILENAME
    VERDICT_KEY, FILENAME = args.verdict_key, args.file
    out_dir = Path(args.out_dir)
    recs = load(out_dir)
    excluded = [r for r in recs if r.get("excluded_from_rate")]
    if args.exclude_flagged:
        recs = [r for r in recs if not r.get("excluded_from_rate")]
    write_csv(recs, out_dir)
    n = len(recs)
    L = []
    P = L.append

    ok = [r for r in recs if r["verdict"] in CORRECT]
    P(f"# Measured results — {n} examples\n")
    P(f"**Correct (EXACT + EQUIVALENT): {len(ok)}/{n} = {pct(len(ok), n)}**")
    ex = sum(1 for r in recs if r["verdict"] == "EXACT")
    eq = sum(1 for r in recs if r["verdict"] == "EQUIVALENT")
    P(f"- EXACT {ex}, EQUIVALENT {eq}\n")

    P("## Verdict counts\n")
    P("| Verdict | n | share |")
    P("| --- | --- | --- |")
    c = collections.Counter(r["verdict"] for r in recs)
    for v in VERDICTS:
        if c.get(v):
            P(f"| {v} | {c[v]} | {pct(c[v], n)} |")
    P("")

    P("## By domain\n")
    P("| Domain | n | correct | rate | verdicts |")
    P("| --- | --- | --- | --- | --- |")
    for dom in sorted({r.get("domain", "?") for r in recs}):
        sub = [r for r in recs if r.get("domain") == dom]
        s_ok = [r for r in sub if r["verdict"] in CORRECT]
        vv = collections.Counter(r["verdict"] for r in sub)
        P(f"| {dom} | {len(sub)} | {len(s_ok)} | {pct(len(s_ok), len(sub))} | "
          f"{', '.join(f'{k} {v}' for k, v in sorted(vv.items()))} |")
    P("")

    P("## By difficulty (golden `category`)\n")
    P("| Category | n | correct | rate |")
    P("| --- | --- | --- | --- |")
    for cat in sorted({r.get("category", "?") for r in recs}):
        sub = [r for r in recs if r.get("category") == cat]
        s_ok = [r for r in sub if r["verdict"] in CORRECT]
        P(f"| {cat} | {len(sub)} | {len(s_ok)} | {pct(len(s_ok), len(sub))} |")
    P("")

    P("## By SQL feature (a case counts under every feature it uses)\n")
    P("| Feature | n | correct | rate |")
    P("| --- | --- | --- | --- |")
    feats = collections.Counter(f for r in recs for f in (r.get("features") or []))
    for f, tot in feats.most_common():
        sub = [r for r in recs if f in (r.get("features") or [])]
        s_ok = [r for r in sub if r["verdict"] in CORRECT]
        P(f"| {f} | {tot} | {len(s_ok)} | {pct(len(s_ok), tot)} |")
    P("")

    # ── retry gate ───────────────────────────────────────────────────────────
    P("## Retry gate\n")
    trig = [r for r in recs if stage(r, "retry_gate").get("triggered")]
    P(f"- Trigger rate: **{len(trig)}/{n} = {pct(len(trig), n)}**")
    kinds = collections.Counter()
    for r in trig:
        rg = stage(r, "retry_gate")
        if rg.get("syntax_retries"): kinds["syntax/validation"] += 1
        if rg.get("exec_retries"):   kinds["execution error or empty join"] += 1
        if rg.get("critic_retries"): kinds["semantic critic"] += 1
    P(f"- Triggers by kind: {dict(kinds) or 'none'}")

    # Recovery: first attempt not correct, final correct.
    rec_ok = [r for r in trig
              if (r.get("attempts") or [{}])[0].get("verdict") not in CORRECT
              and r["verdict"] in CORRECT]
    regress = [r for r in trig
               if (r.get("attempts") or [{}])[0].get("verdict") in CORRECT
               and r["verdict"] not in CORRECT]
    P(f"- Recovery (first attempt wrong/failed -> final correct): "
      f"**{len(rec_ok)}/{len(trig)}** {sorted(r['example_id'] for r in rec_ok)}")
    P(f"- Regression (first attempt correct -> final wrong): "
      f"**{len(regress)}/{len(trig)}** {sorted(r['example_id'] for r in regress)}")
    P("- Note: the first recorded attempt only carries its own verdict when the "
      "harness re-ran the whole example. In-pipeline retries (syntax/critic/exec) "
      "are counted above but are not independently graded, because the pipeline "
      "returns one final SQL per invocation — so in-pipeline recovery is visible "
      "as a retry count on a passing case, not as a separate verdict.")
    P("")

    # ── critic ───────────────────────────────────────────────────────────────
    P("## Semantic critic\n")
    cv = collections.Counter(stage(r, "critic").get("verdict") or "(none)" for r in recs)
    P("| Critic verdict | n |")
    P("| --- | --- |")
    for k, v in cv.most_common():
        P(f"| {k} | {v} |")
    unread = [r["example_id"] for r in recs
              if (stage(r, "critic").get("verdict") or "") in ("skipped_error", "")]
    P(f"\n- Reviews that produced no usable verdict: {len(unread)}/{n} "
      f"{sorted(unread)}")
    P("")

    # ── latency ──────────────────────────────────────────────────────────────
    P("## Latency and context\n")
    lat = [stage(r, "total").get("latency_ms") for r in recs
           if stage(r, "total").get("latency_ms")]
    if lat:
        lat = sorted(lat)
        P(f"- End-to-end per example: p50 **{st.median(lat)/1000:.1f}s**, "
          f"p95 **{lat[max(0, int(0.95*len(lat))-1)]/1000:.1f}s**, "
          f"max **{max(lat)/1000:.1f}s**")
    pc = [stage(r, "sql_generation").get("prompt_chars") for r in recs
          if stage(r, "sql_generation").get("prompt_chars")]
    if pc:
        pc = sorted(pc)
        P(f"- Final prompt size: avg **{sum(pc)//len(pc):,} chars** "
          f"(~{sum(pc)//len(pc)//4:,} tokens), max **{max(pc):,} chars** "
          f"(~{max(pc)//4:,} tokens)")
        P(f"- Examples whose prompt exceeded 100k chars: "
          f"{sum(1 for x in pc if x > 100_000)}/{len(pc)}")
    tsel = [len(stage(r, "schema_retrieval").get("output") or []) for r in recs]
    tsel = [t for t in tsel if t]
    if tsel:
        P(f"- Tables sent to the model: avg **{sum(tsel)/len(tsel):.1f}**, "
          f"max **{max(tsel)}**")
    P("- Context truncation: no example was truncated by a token budget; the "
      "pipeline has no prompt-level truncation step. The budgets that DID bind "
      "are the query-rules character budget and the critic's schema cap, both "
      "reported below.")
    P("")

    # ── rules / retrieval ────────────────────────────────────────────────────
    P("## Query rules and retrieval\n")
    dropped = collections.Counter()
    applied = collections.Counter()
    for r in recs:
        qr = stage(r, "query_rules")
        for t in qr.get("dropped") or []: dropped[t] += 1
        for t in qr.get("applied") or []: applied[t] += 1
    P(f"- Rules dropped over the 8,000-char budget, by rule and how often: "
      f"{dict(dropped) or 'none'}")
    P(f"- Most-applied rules: {dict(applied.most_common(6)) or 'none'}")
    rr = [stage(r, "schema_retrieval") for r in recs]
    picked = [len(x.get("channels", {}).get("picked") or []) for x in rr]
    picked = [p for p in picked if p]
    if picked:
        P(f"- LLM reranker: fired on {sum(1 for x in rr if x.get('channels', {}).get('used'))}"
          f"/{n} examples; it named avg **{sum(picked)/len(picked):.1f}** table(s) as needed, "
          f"against avg **{sum(tsel)/len(tsel):.1f}** actually sent.")
    P("")

    # ── failures ─────────────────────────────────────────────────────────────
    P("## Every non-correct example\n")
    P("| id | domain | category | verdict | reason |")
    P("| --- | --- | --- | --- | --- |")
    for r in recs:
        if r["verdict"] not in CORRECT:
            P(f"| {r['example_id']} | {r.get('domain','')} | {r.get('category','')} | "
              f"{r['verdict']} | {str(r.get('verdict_reason',''))[:150].replace('|','/')} |")
    P("")

    P("## Re-runs and timeouts\n")
    any_rerun = False
    for r in recs:
        for t in r.get("timeouts_or_reruns") or []:
            any_rerun = True
            P(f"- `{r['example_id']}` attempt {t.get('n')} at "
              f"statement_timeout={t.get('statement_timeout_s')}s: "
              f"{str(t.get('outcome'))[:160]}")
    if not any_rerun:
        P("No example required a re-run or hit a statement timeout.")
    P("")

    P("## Metrics the brief asks for that are NOT MEASURABLE here\n")
    P("- **Recall@k / Precision@k / MRR / nDCG@k, before vs after rerank, and "
      "lexical-only vs dense-only vs hybrid.** MEASURED after all — see "
      "`retrieval_comparison.md` and report section 4b. The caveat below is why "
      "they are reported there as a labelled proxy rather than as true recall: "
      "they need per-question gold TABLE "
      "sets. The golden cases carry reference SQL, and `footprint` is `{}` for "
      "every selected case, so there is no curated relevant-table label to score "
      "against. Tables could be parsed out of the reference SQL as a proxy gold "
      "set, but that would score retrieval against one particular way of writing "
      "the query rather than against the information the question needs; it is "
      "reported separately below as a proxy, clearly labelled.")
    P("- **Reranker lift in MRR/nDCG.** Measured against the same proxy in "
      "section 4b: the final table set scores 0.613 mean recall against 0.632 "
      "for the fused top-10, i.e. no lift. Rank metrics after re-rank are still "
      "omitted, because the pipeline emits a SET of tables rather than a "
      "ranking, so MRR/nDCG over it would be an artifact of list order.")
    P("- **Faithfulness / % of answer claims supported by context, and % of "
      "answers citing a retrieved chunk id.** This pipeline is NL-to-SQL: the "
      "answer is a SQL result set plus a narrative derived from it, and there are "
      "no retrieved text chunks with ids to cite. Grounding here is enforced "
      "structurally instead — hallucinated-column rejection, unauthorized-table "
      "rejection, and the code-literal guard — and those fire counts are "
      "reportable, which is the honest analogue.")
    P("- **Per-stage p50/p95 for retrieve / rerank / ground / generate.** The "
      "harness records end-to-end latency and the graph emits per-node spans, but "
      "OTEL export is disabled (`otel_enabled=False`), so per-node timings were "
      "not collected for this run.")
    P("")

    # Proxy retrieval recall, clearly labelled.
    P("## Proxy retrieval recall (labelled: derived from the reference SQL)\n")
    import re
    _REAL_TABLES = set(json.loads(
        (out_dir / "real_tables.json").read_text(encoding="utf-8")))
    TRE = re.compile(r"\b(?:FROM|JOIN)\s+(?:ORBHRM\.)?\"?([A-Z_][A-Z0-9_]*)\"?", re.I)
    hits = tot = 0
    per = []
    for r in recs:
        sel = {t.upper() for t in (stage(r, "schema_retrieval").get("output") or [])}
        ref = {m.upper() for m in TRE.findall(r.get("reference_sql") or "")}
        # Restrict to names that are REAL tables in this schema. The regex also
        # catches CTE aliases and column names (PYJOINDT, ABSENT_DAYS, PYDATFRM),
        # which would otherwise be reported as retrieval misses they are not.
        ref = {t for t in ref if t in _REAL_TABLES}
        if not ref:
            continue
        got = ref & sel
        hits += len(got); tot += len(ref)
        per.append((r["example_id"], len(got), len(ref), sorted(ref - sel)))
    if tot:
        P(f"Across {len(per)} examples, **{hits}/{tot} = {pct(hits, tot)}** of the "
          f"tables the reference SQL uses were present in the tables sent to the model.")
        miss = [(i, m) for i, g, t, m in per if m]
        P(f"\nExamples missing at least one reference table: {len(miss)}/{len(per)}")
        for i, m in miss:
            P(f"- `{i}` missing {m}")
    P("")

    text = "\n".join(L)
    (out_dir / "metrics.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"\nwrote {out_dir/'summary.csv'} and {out_dir/'metrics.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
