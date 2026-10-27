"""
eval/curation/diagnose_unreached_domains.py
───────────────────────────────────────────
Why is a PYCODMAS domain not structurally reachable? Classify every short
character column in ORBHRM into the reason it does or does not identify a
domain, so "all 76 reachable" can be answered with evidence instead of a guess.

    cd api
    python -m eval.curation.diagnose_unreached_domains

FOUR DISTINCT REASONS, AND THEY NEED DIFFERENT ANSWERS
──────────────────────────────────────────────────────
  concatenated  The column stores 'DG000'. The two-character prefix IS the
                domain, so containment settles it. `discover_code_references`
                declares these.
  EMPTY         The column has no non-null values at all. The containment
                probe returns nothing and silently skips it — which is how a
                domain referenced only from an unpopulated table disappears
                from the coverage count without ever being reported as
                unresolved. This is the gap worth measuring: on a dev HR
                database the appraisal, education and training tables are
                routinely unpopulated.
  code_only     Bare codes ('001'), no prefix. Containment cannot choose
                between domains here — '001' is a valid code in almost all 76
                — so the number of domains that fully contain the column's
                values is reported, and only a UNIQUE container is a usable
                answer.
  unmatched     Values are not codes (names, dates, flags, company codes like
                '10'/'20'), or they span several discriminators.

Nothing is declared from this script. It only measures, so that the choice
about the ambiguous cases is made with the distribution in front of you.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import uuid
from collections import Counter, defaultdict

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA = "ORBHRM"
LOOKUP_TABLE = "PYCODMAS"
_MAX_COL_LEN = 12


def dicts(res: dict) -> list[dict]:
    cols = [str(c).upper() for c in (res.get("columns") or [])]
    return [dict(zip(cols, r)) for r in (res.get("rows") or [])]


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--annotated-only", action="store_true")
    args = ap.parse_args()

    from sqlalchemy import select, text
    from app.db.session import AsyncSessionLocal
    from app.db.models.datasource import Datasource
    from app.modules.datasources.service import _datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql

    async with AsyncSessionLocal() as db:
        rows = (await db.execute(text(
            """SELECT discriminator_value AS d, domain_label AS lbl, values_json
               FROM m3_code_domains
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s"""),
            {"d": DS, "s": SCHEMA})).mappings().all()
        codes, labels = {}, {}
        for r in rows:
            vals = r["values_json"] if isinstance(r["values_json"], list) \
                else json.loads(r["values_json"] or "[]")
            codes[r["d"]] = {str(v.get("code", "")).strip() for v in vals}
            labels[r["d"]] = r["lbl"]

        annotated = {t.upper() for t in (await db.execute(text(
            """SELECT DISTINCT table_name FROM table_annotations
               WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s
                 AND COALESCE(is_stale, false) = false"""),
            {"d": DS, "s": SCHEMA})).scalars().all()}

        ds_row = (await db.execute(
            select(Datasource).where(Datasource.id == uuid.UUID(DS)))).scalar_one()
        cfg = _datasource_runtime_config(ds_row)

    tbl_filter = "" if not args.annotated_only else (
        f" AND TABLE_NAME IN ({','.join(chr(39) + t + chr(39) for t in sorted(annotated))})")
    cands = dicts(await execute_sql(cfg, (
        "SELECT TABLE_NAME, COLUMN_NAME FROM ALL_TAB_COLUMNS "
        f"WHERE OWNER = '{SCHEMA}' AND DATA_TYPE IN ('CHAR','VARCHAR2','NCHAR','NVARCHAR2') "
        f"AND CHAR_LENGTH <= {_MAX_COL_LEN} AND TABLE_NAME <> '{LOOKUP_TABLE}'"
        f"{tbl_filter} ORDER BY TABLE_NAME, COLUMN_NAME"), max_rows=20000))
    print(f"candidate columns: {len(cands)}  "
          f"(scope: {'annotated' if args.annotated_only else 'whole schema'})")

    known = set(codes)
    verdicts = Counter()
    empty_cols: list[tuple[str, str]] = []
    code_only_unique: dict[str, list] = defaultdict(list)
    code_only_ambiguous: list[dict] = []
    reached_concat: set[str] = set()

    for i, c in enumerate(cands, 1):
        tbl, col = c["TABLE_NAME"], c["COLUMN_NAME"]
        if i % 200 == 0:
            print(f"   {i}/{len(cands)} …")
        try:
            vals = dicts(await execute_sql(cfg, (
                f'SELECT DISTINCT "{col}" AS V FROM {SCHEMA}."{tbl}" '
                f'WHERE "{col}" IS NOT NULL AND ROWNUM <= 50000'), max_rows=3000))
        except Exception:
            verdicts["probe_error"] += 1
            continue
        distinct = {str(r["V"]).strip() for r in vals if r["V"] is not None}
        distinct.discard("")
        if not distinct:
            verdicts["EMPTY"] += 1
            empty_cols.append((tbl, col))
            continue

        prefixes = {v[:2] for v in distinct if len(v) > 2}
        hit = prefixes & known
        if len(prefixes) == 1 and len(hit) == 1:
            dom = next(iter(hit))
            good = sum(1 for v in distinct if v[:2] == dom and v[2:] in codes[dom])
            if good / len(distinct) >= 0.80:
                verdicts["concatenated"] += 1
                reached_concat.add(dom)
                continue

        # bare-code shape: every value is a plain 3-char numeric code
        if all(re.fullmatch(r"\d{1,3}", v) for v in distinct):
            containers = [d for d in known if distinct <= codes[d]]
            if len(containers) == 1:
                verdicts["code_only_UNIQUE"] += 1
                code_only_unique[containers[0]].append((tbl, col, len(distinct)))
            else:
                verdicts["code_only_ambiguous"] += 1
                code_only_ambiguous.append(
                    {"table": tbl, "column": col, "distinct": len(distinct),
                     "containers": sorted(containers)})
            continue
        verdicts["unmatched"] += 1

    print("\nverdict distribution:")
    for k, v in verdicts.most_common():
        print(f"   {k:22} {v}")

    print(f"\ndomains reached by concatenated containment: {len(reached_concat)}")
    uniq = set(code_only_unique)
    print(f"domains a UNIQUE bare-code column would add: "
          f"{len(uniq - reached_concat)}  {sorted(uniq - reached_concat)}")
    for d in sorted(uniq - reached_concat):
        for t, c, n in code_only_unique[d][:3]:
            print(f"   {d} <- {t}.{c}  ({n} distinct)   {labels[d][:40]}")

    still = sorted(known - reached_concat - uniq)
    print(f"\nSTILL unreachable by any value evidence: {len(still)}")
    for d in still:
        print(f"   {d}  n={len(codes[d]):<4} {labels[d]}")

    print(f"\nEMPTY columns (no non-null values anywhere): {len(empty_cols)}")
    by_tbl = Counter(t for t, _ in empty_cols)
    for t, n in by_tbl.most_common(12):
        print(f"   {t:32} {n} empty column(s)"
              f"{'' if t in annotated else '   [not annotated]'}")

    print(f"\nambiguous bare-code columns: {len(code_only_ambiguous)} "
          f"(shown: 8, with how many domains contain their values)")
    for x in sorted(code_only_ambiguous, key=lambda x: len(x["containers"]))[:8]:
        print(f"   {x['table']}.{x['column']:14} distinct={x['distinct']:<4} "
              f"contained by {len(x['containers'])} domains: {x['containers'][:6]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
