"""
scripts/rescope_code_domains.py
────────────────────────────────
Re-enumerate `m3_code_domains` from the live lookup table, applying the
source's declared (filter_column, filter_value) scope.

    cd api
    python -m scripts.rescope_code_domains --dry-run
    python -m scripts.rescope_code_domains --apply

WHY THIS EXISTS
───────────────
`m3_code_lookup_sources` has carried `filter_column` / `filter_value` since
Alembic 0019, whose own comment calls the pair "STRUCTURED on purpose — applied
as a quoted identifier plus a validated literal". **Nothing in the application
reads either column.** And nothing in the application WRITES `m3_code_domains`
either — `code_grounding.py` only joins it. The 76 ORBHRM domains were loaded
by something no longer in this tree, unscoped.

The consequence is measurable. ORBHRM's designation domain DG is stored with
`value_count = 806`, which is the distinct code count across ALL companies; the
company-999 vocabulary that every employee-master reference actually uses has
792. The stored values therefore include company-200-only labels, and the
labels genuinely disagree:

    DG009  WEB DEVELOPER (999)      vs  ASSISTANT OFFICER (200)
    DG010  SENIOR OFFICER (999)     vs  ASSISTANT OFFICER (CASH) (200)
    DG011  ASST. TECHNICIAN (999)   vs  ASSISTANT OFFICER (FD) (200)

So code-domain grounding could offer the model "ASSISTANT OFFICER -> DG009"
while the employee master means WEB DEVELOPER by that code. That is a wrong
answer that executes cleanly and reads as correct — the worst shape available.

WHAT THIS DOES NOT TOUCH
────────────────────────
The stored `embedding`. Domain SELECTION in `code_grounding.py` is STRUCTURAL,
derived from `table_relationships.join_condition`, not from a vector search —
that approach was measured and abandoned because a wrong hit outscored a
correct one. A stale embedding is therefore inert for selection. Re-embedding
would need the tenant's embed model and buys nothing today; it is left for
whoever revives vector selection.

READ-ONLY AGAINST THE TARGET. The only statements issued to the customer
database are `SELECT`s inside a READ ONLY transaction.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys

import oracledb
from sqlalchemy import text

from app.db.session import AsyncSessionLocal
from app.modules.datasources.service import get_datasource_runtime_config

DATASOURCE_ID = "4a969ece-60be-44fd-a011-3d388d3dabc5"
TENANT_ID     = "InsightX"

# The scope ORBHRM's lookup table actually uses. Settled with the owner on
# 2026-10-18: company 999 is the lookup vocabulary; company 200 is transaction
# data and is NOT a lookup scope.
FILTER_COLUMN = "PYCOMCDE"
FILTER_VALUE  = "999"

# Identifiers are interpolated, so they are constrained to a plain-identifier
# shape and the literal is always bound. A lookup source is admin-declared, but
# "admin-declared" is not the same as "safe to splice into SQL".
_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,29}$")


def _ident(name: str, what: str) -> str:
    if not _IDENT.match(name or ""):
        raise ValueError(f"{what} {name!r} is not a plain Oracle identifier")
    return name.upper()


async def main(apply: bool) -> int:
    async with AsyncSessionLocal() as db:
        src = (await db.execute(
            text("""
                SELECT id, schema_name, table_name, discriminator_column,
                       code_column, label_column, filter_column, filter_value,
                       reference_format
                FROM m3_code_lookup_sources
                WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
            """),
            {"ds": DATASOURCE_ID, "tid": TENANT_ID},
        )).mappings().fetchone()
        if src is None:
            print("ERROR: no lookup source registered for this datasource.")
            return 2

        schema = _ident(src["schema_name"], "schema")
        table  = _ident(src["table_name"], "table")
        disc   = _ident(src["discriminator_column"], "discriminator_column")
        code   = _ident(src["code_column"], "code_column")
        label  = _ident(src["label_column"], "label_column")
        fcol   = _ident(FILTER_COLUMN, "filter_column")

        print(f"Source : {schema}.{table} disc={disc} code={code} label={label}")
        print(f"Scope  : {fcol} = '{FILTER_VALUE}' "
              f"(stored: {src['filter_column']!r} = {src['filter_value']!r})")

        domains = (await db.execute(
            text("""
                SELECT id, discriminator_value, domain_label, value_count
                FROM m3_code_domains
                WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
                ORDER BY discriminator_value
            """),
            {"ds": DATASOURCE_ID, "tid": TENANT_ID},
        )).mappings().all()
        print(f"Domains: {len(domains)} stored\n")

        cfg = await get_datasource_runtime_config(DATASOURCE_ID, TENANT_ID, db)
        creds = cfg["credentials"]
        kw = {"sid" if cfg["oracle_connection_type"] == "sid" else "service_name": cfg["database"]}
        conn = await oracledb.connect_async(
            user=creds["username"], password=creds["password"],
            host=cfg["host"], port=cfg["port"], **kw,
        )
        cur = conn.cursor()
        await cur.execute("SET TRANSACTION READ ONLY")

        changed = 0
        for d in domains:
            await cur.execute(
                f'SELECT "{code}", "{label}" FROM "{schema}"."{table}" '
                f'WHERE "{disc}" = :dv AND "{fcol}" = :fv '
                f'ORDER BY "{code}"',
                {"dv": d["discriminator_value"], "fv": FILTER_VALUE},
            )
            rows = await cur.fetchall()
            values = [{"code": (c or "").strip(), "label": (l or "").strip()}
                      for c, l in rows]
            if len(values) == d["value_count"]:
                continue
            changed += 1
            print(f"  {d['discriminator_value']:<4} {d['value_count']:>5} -> {len(values):>5}"
                  f"   {(d['domain_label'] or '')[:38]}")
            if apply:
                await db.execute(
                    text("""
                        UPDATE m3_code_domains
                        SET values_json = CAST(:vals AS jsonb),
                            value_count = :n,
                            updated_at  = NOW()
                        WHERE id = :id
                    """),
                    {"vals": json.dumps(values), "n": len(values), "id": d["id"]},
                )
        await conn.close()

        print(f"\n{changed} domain(s) differ from the scoped enumeration.")
        if apply:
            # Record the scope on the source so the intent is stored even
            # though no reader consumes it yet — whoever writes the real
            # indexer inherits the declaration rather than rediscovering it.
            await db.execute(
                text("""
                    UPDATE m3_code_lookup_sources
                    SET filter_column = :fc, filter_value = :fv, updated_at = NOW()
                    WHERE id = :id
                """),
                {"fc": FILTER_COLUMN, "fv": FILTER_VALUE, "id": src["id"]},
            )
            await db.commit()
            from app.modules.nl_query.result_cache import bump_context_version
            async with AsyncSessionLocal() as db2:
                await bump_context_version(DATASOURCE_ID, db2)
                await db2.commit()
            print("APPLIED (scope recorded on the lookup source; context version bumped).")
        else:
            print("DRY RUN — nothing written. Re-run with --apply.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    sys.exit(asyncio.run(main(apply=ap.parse_args().apply)))
