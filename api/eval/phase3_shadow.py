"""
eval/phase3_shadow.py
──────────────────────
Phase 3 (hierarchical column pruning) in SHADOW MODE — it measures what a
pruner WOULD drop and never prunes anything, so no answer can be affected.

    cd api && .venv/Scripts/python.exe -m eval.phase3_shadow

WHY SHADOW FIRST
────────────────
A wrongly pruned column is the worst failure this product has. A missing TABLE
errors or returns an obviously empty result; a missing COLUMN makes the model
substitute a different column that IS present and return a confident, plausible,
wrong number, with nothing raising. So "usually fine" is not a bar worth
clearing, and the question to answer before building anything is simply: how
often would it drop a column the verified answer needs?

WHAT IT MEASURES
────────────────
For each ORBHRM golden case, it parses the golden SQL for the columns that
answer actually reads, runs the candidate pruner over the same tables, and
reports any overlap between "needed" and "would have been dropped".

RESULTS, and the middle one is a lesson about measuring your own code
─────────────────────────────────────────────────────────────────────
    1. naive (PK/FK/join/date + lexical)          468 cols (24%)   7/19 unsafe
    2. + declared lookup label/code columns       491 cols (25%)   4/19 unsafe
    3. + cap bounds the MATCHED set, not total    719 cols (36%)   1/19 unsafe

Iterations 1 and 2 were measuring a defect in the selector rather than in the
idea: `room = CAP - len(keep_a)` starved the matched set whenever the
structural must-keeps already reached the cap, and PYEMPMAS has 116 columns
with plenty of PK/date ones. The cap must bound the MATCHED set; must-keeps are
unconditional by definition and cannot be budgeted away.

Iteration 2's gain came from m3_code_lookup_sources (migration 0014): a lookup
table's LABEL column is what turns a code into the name the question asked for,
and no vocabulary in the question points at it — "division name" shares nothing
with PYCODDES. It can only come from declared config.

THE ONE REMAINING FAILURE, AND WHAT IT NEEDS
────────────────────────────────────────────
H11 drops PYEMPNAM. The question is "which employees who joined in 2021 had
more than 100 present days" — it never says "name", so no term matches, and
PYEMPNAM is not a key, a join column or a date. It is the human-readable LABEL
of PYEMPMAS, which is the same structural role m3_code_lookup_sources.
label_column records for lookups — but no equivalent exists for ordinary
tables. Declaring a display-label column per table would very likely take this
to 0/19; that is annotation metadata, not selector cleverness.

WHAT THIS DOES NOT SHOW
───────────────────────
That pruning HELPS. It shows only that it can be made nearly safe. Whether a
narrower DDL produces better SQL is unmeasured, and this session's repeated
finding is that changing context COMPOSITION moves cases in both directions
unpredictably (the hybrid, the re-ranker and the join rules each fixed 1-3
cases and broke 1-2 on ORBHRM). Safety is a precondition for trying it, not an
argument for it.
"""
import argparse, asyncio, re, sys
from dataclasses import replace
sys.path.insert(0, '.')
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
import sqlglot
from sqlglot import exp
from sqlalchemy import text
from app.db.session import AsyncSessionLocal
import app.modules.nl_query.context_builder as cb
from app.modules.nl_query import table_reranker as tr
from eval.datasets import SUITE_NAMES, get_suite

CAP_PER_TABLE = 15          # the budget a pruner would enforce
STOP = {"the","a","an","of","in","for","and","or","by","with","how","many","show",
        "list","what","which","who","their","there","was","were","are","is","each",
        "all","most","top","that","have","has","had","did","do","per","on","at","to"}

def q_terms(q):
    return {w for w in re.findall(r"[a-z0-9]+", q.lower()) if w not in STOP and len(w) > 2}

def golden_columns(sql):
    """Columns the verified answer actually reads."""
    try: t = sqlglot.parse_one(sql, read="oracle")
    except Exception: return set()
    return {c.name.strip('"').upper() for c in t.find_all(exp.Column) if c.name}

def golden_tables(sql):
    try: t = sqlglot.parse_one(sql, read="oracle")
    except Exception: return set()
    return {x.name.strip('"').upper() for x in t.find_all(exp.Table) if x.name}

async def main(suite_name):
    from eval.runner import _resolve_datasource_id
    suite = get_suite(suite_name)
    async with AsyncSessionLocal() as db:
        suite = replace(suite, datasource_id=await _resolve_datasource_id(suite, db))
        params = {"d": suite.datasource_id, "s": suite.schema, "t": suite.tenant}
        cols = (await db.execute(text("""
            SELECT table_name, column_name, coalesce(annotation,''), is_primary_key,
                   is_foreign_key, coalesce(data_type,'')
            FROM column_annotations
            WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t AND schema_name=:s AND is_stale=false
        """), params)).all()
        joins = (await db.execute(text("""
            SELECT from_table, from_column, to_table, to_column
            FROM table_relationships WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t AND schema_name=:s
        """), params)).all()
        lookup = (await db.execute(text("""
            SELECT table_name, code_column, label_column, discriminator_column
            FROM m3_code_lookup_sources WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t AND schema_name=:s
        """), params)).all()
        labels = (await db.execute(text("""
            SELECT table_name, display_label_column
            FROM table_annotations
            WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t AND schema_name=:s
              AND display_label_column IS NOT NULL
        """), params)).all()

    by_tbl = {}
    for t, c, a, pk, fk, dt in cols:
        by_tbl.setdefault(t.upper(), []).append(
            {"col": c.upper(), "ann": a, "pk": bool(pk), "fk": bool(fk), "dt": dt.upper()})
    # A lookup table's LABEL column is what turns a code into the name the
    # question asked for. It is needed whenever the lookup is joined, and no
    # vocabulary in the question points at it ("division name" shares nothing
    # with PYCODDES), so it can only come from the declared config.
    joincols = {}
    for ft, fc, tt, tc in joins:
        joincols.setdefault(ft.upper(), set()).add(fc.upper())
        joincols.setdefault(tt.upper(), set()).add(tc.upper())
    # A lookup table's LABEL column is what turns a code into the name the
    # question asked for. No vocabulary in the question points at it
    # ("division name" shares nothing with PYCODDES), so it can only come from
    # the declared config in m3_code_lookup_sources.
    for t, code_c, label_c, disc_c in lookup:
        for c in (code_c, label_c, disc_c):
            joincols.setdefault(t.upper(), set()).add(c.upper())
    # A table's DISPLAY LABEL (migration 028) is what a human means by "which
    # employees" — the question points at no token in PYEMPNAM, so it can only
    # be known by declaration. Unconditional, like the keys.
    for t, lbl in labels:
        joincols.setdefault(t.upper(), set()).add(lbl.upper())

    def prune(table, question):
        """Set A (structural, unconditional) union top-N of set B (matched)."""
        items = by_tbl.get(table, [])
        if len(items) <= CAP_PER_TABLE:
            return {i["col"] for i in items}, set()      # nothing to prune
        keep_a = {i["col"] for i in items
                  if i["pk"] or i["fk"]
                  or i["col"] in joincols.get(table, set())
                  or "DATE" in i["dt"] or "TIMESTAMP" in i["dt"]}
        terms = q_terms(question)
        scored = []
        for i in items:
            if i["col"] in keep_a: continue
            hay = (i["col"] + " " + i["ann"]).lower()
            score = sum(1 for w in terms
                        if w in hay or (len(w) >= 3 and w[:3] in hay))
            scored.append((score, i["col"]))
        scored.sort(reverse=True)
        room = CAP_PER_TABLE
        keep_b = {c for s, c in scored[:room] if s > 0}
        kept = keep_a | keep_b
        dropped = {i["col"] for i in items} - kept
        return kept, dropped

    tot_cases = unsafe = 0
    tot_cols = tot_kept = 0
    details = []
    for c in suite.cases_for():
        need_cols = golden_columns(c["golden_sql"])
        need_tbls = golden_tables(c["golden_sql"])
        if not need_cols: continue
        tot_cases += 1
        dropped_needed = set()
        for t in need_tbls:
            kept, dropped = prune(t, c["question"])
            tot_cols += len(by_tbl.get(t, []))
            tot_kept += len(kept) if by_tbl.get(t) else 0
            dropped_needed |= (dropped & need_cols)
        if dropped_needed:
            unsafe += 1
            details.append((c["id"], sorted(dropped_needed)))

    print(f"\n  SHADOW MODE — Phase 3 column pruning, {suite.name}, schema {suite.schema}, cap {CAP_PER_TABLE}/table, must-keeps + declared labels + 15 matched\n")
    print(f"  columns in the DDL today          : {tot_cols}")
    print(f"  columns a pruner would send       : {tot_kept}  ({100*tot_kept/tot_cols:.0f}%)")
    print(f"  cases where it drops a NEEDED col : {unsafe}/{tot_cases}")
    for cid, dc in details:
        print(f"     {cid}: would have dropped {dc}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=SUITE_NAMES, default="orbhrm")
    asyncio.run(main(parser.parse_args().suite))
