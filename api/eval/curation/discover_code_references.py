"""
eval/curation/discover_code_references.py
─────────────────────────────────────────
Find, FROM THE DATA, every (table, column) in ORBHRM that references a PYCODMAS
code domain — so structural grounding can reach all 76 domains instead of the 8
that happened to have a hand-written relationship row.

    cd api
    python -m eval.curation.discover_code_references            # discover + report
    python -m eval.curation.discover_code_references --apply     # also declare rows

NO GUESSING, AND NO LLM
───────────────────────
The 76 domains' complete code sets are already stored in
`m3_code_domains.values_json`, so the referencing columns can be identified by
VALUE CONTAINMENT rather than by reading column names. That matters here more
than usual: this schema's names actively mislead. `PYGRDCDE` reads as "grade"
but its domain holds ADMIN / STELAR / HIKMAH / SOFTWARE ENGINEERING, and
`PYLEVDTL.PYDEPCDE` reads as "department" while carrying a DV division code.
A name-matching pass would have mis-declared both, and a wrong join_condition
is worse than none — it renders a join that matches nothing and reports zero.

THE DISCRIMINATOR PREFIX IS WHAT MAKES THIS UNAMBIGUOUS
──────────────────────────────────────────────────────
`m3_code_lookup_sources.reference_format` is 'concatenated': a referencing
column stores `PYHDRCDE || PYSOFCDE`, e.g. 'DG000'. The first two characters
ARE the domain identity, so a column whose values all carry one prefix and
whose remaining codes are contained in that domain's code set identifies its
domain uniquely. No threshold is being tuned — containment is measured and the
floor below is a data-integrity allowance, not a ranking knob.

Oracle does the narrowing: one cheap `SELECT DISTINCT SUBSTR(col,1,2)` per
candidate column returns at most a handful of rows, and only columns that come
back with exactly one known discriminator prefix are then checked in full. That
keeps this to two small queries per candidate rather than pulling value sets.

CODE-ONLY COLUMNS ARE REPORTED, NEVER AUTO-DECLARED
───────────────────────────────────────────────────
Some columns store the bare code ('001') with no prefix — `PYEMPMAS.PYEMPSEX`
is the known one, and its relationship uses `PYSOFCDE = col` without the
concatenation. Those CANNOT be resolved by containment: '001' and '002' are
valid codes in nearly every one of the 76 domains, so the test that makes the
concatenated case unambiguous gives no signal at all here. They are listed for
human review instead of declared, because inventing the domain for one is
exactly the "valid SQL that matches nothing" failure the module warns about.

WHAT A DOMAIN WITH NO REFERENCING COLUMN MEANS
──────────────────────────────────────────────
Some of the 76 are not referenced by anything, and that is a fact about the
schema rather than a gap to fill: XX is a catalogue of the other domains' own
names, and TK/SP hold a single 'not applicable' value. A domain nothing points
at has no join to declare and cannot be made reachable — this script reports
those explicitly rather than quietly counting them as covered.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import uuid
from collections import defaultdict
from pathlib import Path

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"
LOOKUP_TABLE = "PYCODMAS"
DISCRIMINATOR, CODE_COL = "PYHDRCDE", "PYSOFCDE"
FILTER_COL, FILTER_VAL = "PYCOMCDE", "999"

# A column qualifies when this fraction of its distinct non-null values resolve
# to one domain's codes. Below 1.0 only to tolerate retired codes still present
# in old rows — legacy data routinely holds a value the lookup no longer lists.
_MIN_CONTAINMENT = 0.80
# Guard against a column whose two or three distinct values coincidentally look
# like codes. Two is enough for a real categorical; one is not evidence.
_MIN_DISTINCT = 2
# Candidate columns are short character columns: 'DG000' is 5 characters.
_MAX_COL_LEN = 12
_MARKER = "curated-code-ref-2026-10-22"


def dicts(res: dict) -> list[dict]:
    """
    `execute_sql` returns {"columns": [...], "rows": [[...], ...]} — positional
    rows, not mappings. Zip them so the callers below can read by name.

    Column names arrive LOWER-cased regardless of how the SELECT spelled them,
    so they are upper-cased here; reading res["rows"][i]["TABLE_NAME"] directly
    raised KeyError on the lower-case key.
    """
    cols = [str(c).upper() for c in (res.get("columns") or [])]
    return [dict(zip(cols, r)) for r in (res.get("rows") or [])]


def jc_concatenated(table: str, column: str, dom: str) -> str:
    return (
        f"{SCHEMA}.{LOOKUP_TABLE}.{DISCRIMINATOR} || {SCHEMA}.{LOOKUP_TABLE}.{CODE_COL}"
        f" = {SCHEMA}.{table}.{column}"
        f" AND {SCHEMA}.{LOOKUP_TABLE}.{DISCRIMINATOR} = '{dom}'"
        f" AND {SCHEMA}.{LOOKUP_TABLE}.{FILTER_COL} = '{FILTER_VAL}'"
    )


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--out", default="eval/curation/code_references.jsonl")
    ap.add_argument("--all-tables", action="store_true",
                    help="Scan every table in the schema, not just annotated ones. "
                         "DIAGNOSTIC ONLY: an unannotated table is never indexed and "
                         "so never reaches a prompt, which means a domain referenced "
                         "only from one cannot be grounded no matter what is declared. "
                         "Use it to tell 'nothing references this domain' apart from "
                         "'only an undocumented table does'.")
    args = ap.parse_args()

    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal
    from app.modules.datasources.service import _datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql

    async with AsyncSessionLocal() as db:
        # ── the 76 domains and their complete code sets (metadata DB, free) ──
        rows = (await db.execute(text(
            """SELECT discriminator_value AS d, domain_label AS lbl, values_json
               FROM m3_code_domains
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s"""),
            {"d": DS, "s": SCHEMA})).mappings().all()
        codes: dict[str, set[str]] = {}
        labels: dict[str, str] = {}
        for r in rows:
            vals = r["values_json"] if isinstance(r["values_json"], list) \
                else json.loads(r["values_json"] or "[]")
            codes[r["d"]] = {str(v.get("code", "")).strip() for v in vals}
            labels[r["d"]] = r["lbl"]
        print(f"domains: {len(codes)}  (code sets from metadata, no target read)")

        # ── tables we are allowed to consider ───────────────────────────────
        tables = (await db.execute(text(
            """SELECT DISTINCT upper(table_name) AS t FROM table_annotations
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s
                 AND COALESCE(is_stale, false) = false"""),
            {"d": DS, "s": SCHEMA})).scalars().all()
        annotated = sorted(set(tables) - {LOOKUP_TABLE})
        tables = annotated  # widened below, from the LIVE schema, when asked
        print(f"tables to scan: {len(tables)}"
              f"{'  (ALL — diagnostic)' if args.all_tables else '  (annotated only)'}")

        already = {
            (r["ft"].upper(), r["fc"].upper()) for r in (await db.execute(text(
                """SELECT from_table AS ft, from_column AS fc
                   FROM table_relationships
                   WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s
                     AND upper(to_table) = :lt AND join_condition IS NOT NULL"""),
                {"d": DS, "s": SCHEMA, "lt": LOOKUP_TABLE})).mappings().all()
        }
        declared_conditions = [r["jc"] for r in (await db.execute(text(
            """SELECT join_condition AS jc FROM table_relationships
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s
                 AND upper(to_table) = :lt AND join_condition IS NOT NULL"""),
            {"d": DS, "s": SCHEMA, "lt": LOOKUP_TABLE})).mappings().all()]
        print(f"already declared: {len(already)}")

        # `_datasource_runtime_config` is SYNC and takes the ORM row, not an id.
        from sqlalchemy import select
        from app.db.models.datasource import Datasource
        ds_row = (await db.execute(
            select(Datasource).where(Datasource.id == uuid.UUID(DS)))).scalar_one()
        cfg = _datasource_runtime_config(ds_row)

    if args.all_tables:
        # The live catalogue, not the annotation tables — `column_annotations`
        # only ever covers the annotated set, so reading it here returned the
        # same 61 tables and made the flag a no-op.
        live = await execute_sql(cfg, (
            "SELECT TABLE_NAME FROM ALL_TABLES "
            f"WHERE OWNER = '{SCHEMA}' ORDER BY TABLE_NAME"), max_rows=5000)
        tables = sorted({r["TABLE_NAME"].upper() for r in dicts(live)} - {LOOKUP_TABLE})
        print(f"live tables in schema: {len(tables)}  "
              f"(annotated: {len(annotated)})")

    # ── candidate columns: short character columns, one query ────────────────
    cand_sql = (
        "SELECT TABLE_NAME, COLUMN_NAME FROM ALL_TAB_COLUMNS "
        f"WHERE OWNER = '{SCHEMA}' AND DATA_TYPE IN ('CHAR','VARCHAR2','NCHAR','NVARCHAR2') "
        f"AND CHAR_LENGTH <= {_MAX_COL_LEN} "
        f"AND TABLE_NAME IN ({','.join(chr(39) + t + chr(39) for t in tables)}) "
        "ORDER BY TABLE_NAME, COLUMN_NAME"
    )
    res = await execute_sql(cfg, cand_sql, max_rows=20000)
    cands = [(r["TABLE_NAME"], r["COLUMN_NAME"]) for r in dicts(res)]
    print(f"candidate short character columns: {len(cands)}")

    known_prefixes = set(codes)
    findings: list[dict] = []
    code_only: list[dict] = []
    errors = 0

    # ── pass 1: one cheap prefix probe per candidate ─────────────────────────
    for i, (tbl, col) in enumerate(cands, 1):
        if i % 100 == 0:
            print(f"   probed {i}/{len(cands)} … found {len(findings)}")
        try:
            probe = await execute_sql(cfg, (
                f'SELECT DISTINCT SUBSTR("{col}", 1, 2) AS P '
                f'FROM {SCHEMA}."{tbl}" WHERE "{col}" IS NOT NULL '
                "AND ROWNUM <= 100000"), max_rows=60)
        except Exception:
            errors += 1
            continue
        prefixes = {str(r["P"]).strip() for r in dicts(probe) if r["P"] is not None}
        if not prefixes:
            continue
        hits = prefixes & known_prefixes
        # Exactly one known discriminator, and it explains every prefix present.
        if len(hits) != 1 or len(prefixes) != 1:
            if prefixes and all(re.fullmatch(r"\d{2}", p) for p in prefixes):
                code_only.append({"table": tbl, "column": col,
                                  "distinct_prefixes": sorted(prefixes)[:8]})
            continue
        dom = next(iter(hits))

        # ── pass 2: verify the full codes are this domain's ──────────────────
        try:
            vals = await execute_sql(cfg, (
                f'SELECT DISTINCT "{col}" AS V FROM {SCHEMA}."{tbl}" '
                f'WHERE "{col}" IS NOT NULL AND ROWNUM <= 100000'), max_rows=3000)
        except Exception:
            errors += 1
            continue
        distinct = {str(r["V"]).strip() for r in dicts(vals) if r["V"] is not None}
        if len(distinct) < _MIN_DISTINCT:
            continue
        good = sum(1 for v in distinct
                   if len(v) > 2 and v[:2] == dom and v[2:] in codes[dom])
        containment = good / len(distinct)
        if containment < _MIN_CONTAINMENT:
            continue
        findings.append({
            "table": tbl, "column": col, "domain": dom,
            "domain_label": labels[dom], "reference_format": "concatenated",
            "distinct_values": len(distinct), "resolved": good,
            "containment": round(containment, 4),
            "already_declared": (tbl.upper(), col.upper()) in already,
            "join_condition": jc_concatenated(tbl, col, dom),
        })

    # ── report ───────────────────────────────────────────────────────────────
    by_dom: dict[str, list[dict]] = defaultdict(list)
    for f in findings:
        by_dom[f["domain"]].append(f)
    new = [f for f in findings if not f["already_declared"]]

    print(f"\nprobe errors (skipped): {errors}")
    print(f"columns resolved to a domain: {len(findings)}  ({len(new)} new)")
    # Domains already declared through the code_only shape (PYEMPMAS.PYEMPSEX ->
    # SX) are reachable but are invisible to the containment pass by
    # construction, so they must be added back or the count understates itself.
    declared_doms = set(re.findall(
        r"PYHDRCDE\s*=\s*'([A-Z]{2})'", " ".join(declared_conditions)))
    reached = set(by_dom) | declared_doms
    print(f"DOMAINS REACHED: {len(reached)} of {len(codes)}"
          f"   (containment {len(by_dom)} + already-declared {len(declared_doms)})")
    unreached = sorted(set(codes) - reached)
    print(f"domains with no referencing column: {len(unreached)}")
    print(f"   {unreached}")
    print(f"\ncode-only candidates for review (cannot be resolved by containment): "
          f"{len(code_only)}")
    for c in code_only[:12]:
        print(f"   {c['table']}.{c['column']}  prefixes={c['distinct_prefixes']}")

    print("\nper-domain coverage (new rows marked +):")
    for dom in sorted(by_dom):
        cols = by_dom[dom]
        marks = ", ".join(
            f"{'+' if not c['already_declared'] else ' '}{c['table']}.{c['column']}"
            f"({c['containment']:.2f})" for c in cols[:5])
        print(f"   {dom}  n={len(cols):<3} {labels[dom][:34]:36} {marks}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(json.dumps(f) for f in findings) + "\n", encoding="utf-8")
    print(f"\nwrote {out}")

    if not args.apply:
        print("\nDRY RUN — nothing declared. Re-run with --apply.")
        return 0

    async with AsyncSessionLocal() as db:
        for f in new:
            await db.execute(text(
                """INSERT INTO table_relationships
                   (id, datasource_id, tenant_id, schema_name,
                    from_table, from_column, to_table, to_column,
                    relationship_type, is_discovered, discovery_method,
                    join_condition, join_rule, created_at, updated_at)
                   VALUES (:i, CAST(:d AS uuid), :t, :s, :ft, :fc, :lt, :cc,
                           'many-to-one', true, 'manual', :jc, :jr, now(), now())"""),
                {"i": uuid.uuid4(), "d": DS, "t": TENANT, "s": SCHEMA,
                 "ft": f["table"], "fc": f["column"], "lt": LOOKUP_TABLE,
                 "cc": CODE_COL, "jc": f["join_condition"],
                 "jr": (f"{f['table']}.{f['column']} holds a concatenated "
                        f"{f['domain']} code (PYHDRCDE || PYSOFCDE). Verified by value "
                        f"containment {f['containment']:.2f} over {f['distinct_values']} "
                        f"distinct values [{_MARKER}].")})
        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(DS)
        await bump_context_version(DS, db)
        await db.commit()
        n = (await db.execute(text(
            """SELECT count(*) FROM table_relationships
               WHERE datasource_id = CAST(:d AS uuid) AND upper(to_table) = :lt
                 AND join_condition IS NOT NULL"""),
            {"d": DS, "lt": LOOKUP_TABLE})).scalar()
        print(f"\nDECLARED {len(new)} new rows; PYCODMAS relationship rows now {n}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
