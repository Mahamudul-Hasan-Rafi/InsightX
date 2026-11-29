"""
scripts/benchmarks/register_datasources.py
───────────────────────────────────────────
Turn a loaded benchmark schema (load_tpcds.py / load_job.py) into a fully
onboarded InsightX datasource — the same steps an admin performs in the UI,
run in-process through the SAME service functions the routers call:

    create         register the datasource (credentials AES-encrypted by
                   datasources.service.create_datasource)
    annotate       "Generate with AI" for every table (annotations.service.
                   generate_annotations — the M2 generator with its governed
                   data profile), then SAVE each table's suggestions through
                   put_table_annotations, exactly what pressing Save sends
    relationships  store the benchmark's official foreign keys as `manual`
                   relationships (a trusted method for KG join paths)
    index          build embeddings + AGE graph + column index
                   (context_builder.index_schema)
    deactivate     set is_active=false after a benchmark run (re-test reactivates)
    retest         re-test the saved connection, which reactivates it

    # from api/, all steps for one benchmark
    python scripts/benchmarks/register_datasources.py --benchmark tpcds --steps create,annotate,relationships,index
    python scripts/benchmarks/register_datasources.py --benchmark job   --steps create,annotate,relationships,index

WHAT IS DELIBERATELY NOT DONE
  - No Keycloak role sync. The router's create endpoint schedules
    _sync_keycloak_roles_for_new_datasource; calling the service directly
    skips it, so no feat:/table: client roles are published to the shared
    realm and only insightx-admin users can see these datasources.
  - No hand-written annotations and no tuning toward the eval questions: the
    generator's output is saved as produced (overwrite=False on a fresh
    datasource = every field is generated once).
  - No few-shot examples or known mistakes are seeded — a fresh datasource
    starts cold, like any new customer's.

CONNECTION
  The benchmark schemas live inside the metadata database (benchmark
  decision 2026-11-29: the app role cannot CREATE DATABASE), so the datasource
  connects with the DATABASE_URL credentials. Generated SQL runs inside a
  READ ONLY transaction (nl_query.executor), so it cannot write; the
  datasource is admin-only (no Keycloak roles) and should be deactivated
  between benchmark runs.

Idempotent: every step can be re-run. `create` reuses an existing datasource
of the same name, `annotate` skips tables that already have a saved table
annotation (use --reannotate to regenerate), relationships are upserts, and
`index` is incremental unless --force-index.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

_API_DIR = Path(__file__).resolve().parents[2]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db.session import AsyncSessionLocal  # noqa: E402

TENANT = "InsightX"            # the tenant every eval suite runs under
CREATED_BY = "benchmark-setup"  # audit value on the datasource row

BENCHMARKS = {
    "tpcds": {"name": "Benchmark TPC-DS SF1", "schema": "bench_tpcds"},
    "job":   {"name": "Benchmark JOB IMDB",   "schema": "bench_imdb"},
    # BIRD dev databases (load_bird.py). `bird_db` is the BIRD db_id; their
    # relationships and official column documentation are read from the
    # extracted BIRD dev folder (--bird-dir).
    "bird_financial": {"name": "Benchmark BIRD financial", "schema": "bench_bird_financial",
                       "bird_db": "financial"},
    "bird_formula_1": {"name": "Benchmark BIRD formula_1", "schema": "bench_bird_formula_1",
                       "bird_db": "formula_1"},
    "bird_debit_card_specializing": {"name": "Benchmark BIRD debit_card_specializing",
                                     "schema": "bench_bird_debit_card_specializing",
                                     "bird_db": "debit_card_specializing"},
}
BIRD_DIR: Path | None = None   # set from --bird-dir

# How many tables are annotated at once. Each is one model call per column
# batch; three in flight keeps a 24-table schema to a few minutes without
# hammering the provider.
ANNOTATE_CONCURRENCY = 3


def _relationships(benchmark: str) -> list[dict]:
    """The benchmark's official FK list as create_relationship payload dicts."""
    if benchmark == "tpcds":
        from scripts.benchmarks.tpcds_schema import COMPOSITE_RELATIONSHIPS, FOREIGN_KEYS
        rels = [dict(from_table=a, from_column=b, to_table=c, to_column=d) for a, b, c, d in FOREIGN_KEYS]
        rels += [dict(from_table=a, from_column=b, to_table=c, to_column=d, join_condition=j)
                 for a, b, c, d, j in COMPOSITE_RELATIONSHIPS]
        return rels
    if benchmark == "job":
        from scripts.benchmarks.job_schema import FOREIGN_KEYS
        return [dict(from_table=a, from_column=b, to_table=c, to_column=d) for a, b, c, d in FOREIGN_KEYS]
    # BIRD: the official dev_tables.json foreign_keys — pairs of column
    # indices, (referencing column, referenced column). Names are lower-cased
    # to match load_bird.py.
    import json
    meta = {t["db_id"]: t for t in json.loads((_bird_dir() / "dev_tables.json").read_text(encoding="utf-8"))}
    m = meta[BENCHMARKS[benchmark]["bird_db"]]
    cols, tables = m["column_names_original"], m["table_names_original"]
    out, seen = [], set()
    for a, b in m["foreign_keys"]:
        (ta, ca), (tb, cb) = cols[a], cols[b]
        rel = (tables[ta].lower(), ca.lower(), tables[tb].lower(), cb.lower())
        if rel not in seen and rel[0] != rel[2]:
            seen.add(rel)
            out.append(dict(from_table=rel[0], from_column=rel[1], to_table=rel[2], to_column=rel[3]))
    for rel in BIRD_EXTRA_RELATIONSHIPS.get(BENCHMARKS[benchmark]["bird_db"], []):
        if rel not in seen:
            seen.add(rel)
            out.append(dict(from_table=rel[0], from_column=rel[1], to_table=rel[2], to_column=rel[3]))
    return out


# Keys BIRD's dev_tables.json leaves undeclared although the schema plainly
# uses them: debit_card_specializing declares only yearmonth -> customers, yet
# transactions_1k carries customerid / gasstationid / productid, each the
# primary key of its own table (and BIRD's gold SQL joins on exactly these).
# A steward onboarding the database would enter them, so they are added as
# manual relationships — never inferred from the eval questions.
BIRD_EXTRA_RELATIONSHIPS: dict[str, list[tuple[str, str, str, str]]] = {
    "debit_card_specializing": [
        ("transactions_1k", "customerid", "customers", "customerid"),
        ("transactions_1k", "gasstationid", "gasstations", "gasstationid"),
        ("transactions_1k", "productid", "products", "productid"),
    ],
}


def _bird_dir() -> Path:
    if BIRD_DIR is None:
        raise SystemExit("--bird-dir is required for the BIRD benchmarks")
    return BIRD_DIR


def _official_bird_annotations(bird_db: str) -> dict[str, dict[str, str]]:
    """
    BIRD's database_description/<table>.csv → {table: {column: annotation}}.

    Each CSV row documents one column: original_column_name, column_name (an
    expanded human name), column_description, data_format, value_description
    (code meanings, units, caveats). The annotation keeps all of it, in that
    order, because the value description is where BIRD puts the facts a
    reader cannot infer ('A' = contract finished, no problems; unit: month).
    Files mix encodings and carry stray spaces in names, so both are cleaned.
    """
    import csv
    import io
    import re as _re

    folder = _bird_dir() / "dev_databases" / bird_db / "database_description"
    out: dict[str, dict[str, str]] = {}
    for f in sorted(folder.glob("*.csv")):
        raw = f.read_bytes()
        try:
            text_ = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text_ = raw.decode("cp1252", errors="replace")
        cols: dict[str, str] = {}
        for row in csv.DictReader(io.StringIO(text_)):
            row = {(k or "").strip().lower(): (v or "") for k, v in row.items()}
            name = row.get("original_column_name", "").strip()
            if not name:
                continue
            clean = lambda s: _re.sub(r"\s+", " ", s or "").strip(" ,")
            parts = []
            human, desc = clean(row.get("column_name")), clean(row.get("column_description"))
            if human and human.lower() != name.lower() and human.lower() != desc.lower():
                parts.append(f"{human}:")
            if desc:
                parts.append(desc.rstrip(".") + ".")
            if clean(row.get("data_format")):
                parts.append(f"Format: {clean(row.get('data_format'))}.")
            if clean(row.get("value_description")):
                parts.append(f"Values: {clean(row.get('value_description'))}")
            if parts:
                cols[name.lower()] = " ".join(parts)[:2000]
        out[f.stem.lower()] = cols
    return out


async def step_official_descriptions(ds_id: str, cfg: dict) -> None:
    """Save BIRD's official column documentation as the column annotations."""
    from app.modules.annotations import service as ann_service
    from app.modules.annotations.schemas import ColumnAnnotationItem, TableAnnotationPutPayload

    docs = _official_bird_annotations(cfg["bird_db"])
    live = set(await _tables(cfg["schema"]))
    saved = 0
    for table, cols in docs.items():
        if table not in live or not cols:
            print(f"official_descriptions: skip {table} (not a loaded table)" if table not in live else "")
            continue
        payload = TableAnnotationPutPayload(
            annotations=[ColumnAnnotationItem(column_name=c, annotation=a) for c, a in cols.items()])
        async with AsyncSessionLocal() as db:
            await ann_service.put_table_annotations(ds_id, cfg["schema"], table, TENANT, payload, db)
            await db.commit()
        saved += len(cols)
    print(f"official_descriptions: {saved} column annotation(s) from BIRD's database_description")


async def _datasource_id(name: str) -> str | None:
    from app.db.models.datasource import Datasource
    async with AsyncSessionLocal() as db:
        row = (await db.execute(select(Datasource).where(
            Datasource.tenant_id == TENANT, Datasource.name == name))).scalar_one_or_none()
        return str(row.id) if row else None


async def step_create(cfg: dict) -> str:
    """Register the datasource (or reuse the existing one of the same name)."""
    from app.modules.datasources import service as ds_service
    from app.modules.datasources.schemas import DatasourcePayload

    existing = await _datasource_id(cfg["name"])
    if existing:
        print(f"create: reusing existing datasource {cfg['name']!r} ({existing})")
        return existing

    url = make_url(settings.database_url)   # never printed: holds the password
    payload = DatasourcePayload(
        name=cfg["name"], engine="postgresql",
        host=url.host, port=url.port or 5432, database=url.database,
        default_schema=cfg["schema"], auth_method="password",
        credentials={"method": "password", "username": url.username, "password": url.password},
    )
    # Same pre-save check the wizard runs (/test) — fail here, not mid-annotation.
    test = await ds_service.test_datasource_connection(payload)
    if not test.get("success", test.get("ok", True)):
        raise SystemExit(f"connection test failed: {test.get('message') or test}")
    async with AsyncSessionLocal() as db:
        created = await ds_service.create_datasource(payload, TENANT, CREATED_BY, db)
        await db.commit()
    print(f"create: registered {cfg['name']!r} -> {created['id']} (schema {cfg['schema']})")
    return str(created["id"])


async def _tables(schema: str) -> list[str]:
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = :s AND table_type = 'BASE TABLE' ORDER BY 1"), {"s": schema})).all()
    return [r[0] for r in rows]


async def _annotated_tables(ds_id: str, schema: str) -> set[str]:
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(text(
            "SELECT table_name FROM table_annotations WHERE datasource_id = CAST(:d AS uuid) "
            "AND tenant_id = :t AND schema_name = :s AND description IS NOT NULL"),
            {"d": ds_id, "t": TENANT, "s": schema})).all()
    return {r[0] for r in rows}


async def _annotate_one(ds_id: str, schema: str, table: str) -> tuple[str, int, str]:
    """
    Run the M2 generator for one table and save what it suggests.

    The generator streams (event, data) pairs and writes nothing itself
    (2026-10-27 owner decision: a human presses Save). The payload built here
    is what the annotation page's buildSavePayload() sends for an untouched
    draft: the table description + structured table fields, and one item per
    column with its annotation + structured column fields.
    """
    from app.modules.annotations import service as ann_service
    from app.modules.annotations.schemas import ColumnAnnotationItem, TableAnnotationPutPayload

    table_fields: dict = {}
    description = None
    columns: dict[str, dict] = {}
    error = ""
    async for event, data in ann_service.generate_annotations(
        datasource_id=ds_id, schema_name=schema, table_name=table,
        tenant_id=TENANT, overwrite=False,
    ):
        if event == "table":
            description = data.get("description") or description
            table_fields.update(data.get("metadata") or {})
        elif event == "table_description":
            description = data.get("description") or description
        elif event == "column":
            columns[data["column_name"]] = {
                **(data.get("metadata") or {}),
                **({"annotation": data["annotation"]} if data.get("annotation") else {}),
            }
        elif event == "error":
            error = data.get("message") or "generation error"

    if not description and not columns:
        return table, 0, error or "nothing generated"

    payload = TableAnnotationPutPayload(
        description=description, **table_fields,
        annotations=[ColumnAnnotationItem(column_name=c, **fields) for c, fields in columns.items()],
    )
    async with AsyncSessionLocal() as db:
        await ann_service.put_table_annotations(ds_id, schema, table, TENANT, payload, db)
        await db.commit()
    return table, len(columns), error


async def step_annotate(ds_id: str, cfg: dict, reannotate: bool) -> None:
    schema = cfg["schema"]
    tables = await _tables(schema)
    done = set() if reannotate else await _annotated_tables(ds_id, schema)
    todo = [t for t in tables if t not in done]
    print(f"annotate: {len(todo)} of {len(tables)} table(s) to generate "
          f"({len(done)} already annotated)")
    sem = asyncio.Semaphore(ANNOTATE_CONCURRENCY)

    async def run(t: str):
        async with sem:
            t0 = time.perf_counter()
            try:
                table, n_cols, err = await _annotate_one(ds_id, schema, t)
            except Exception as exc:          # one bad table must not stop the rest
                table, n_cols, err = t, 0, f"{type(exc).__name__}: {exc}"
            note = f"  WARN {err}" if err else ""
            print(f"  {table:<26} {n_cols:>3} column(s)  {time.perf_counter() - t0:5.1f}s{note}",
                  flush=True)

    await asyncio.gather(*(run(t) for t in todo))


async def step_relationships(ds_id: str, cfg: dict, benchmark: str) -> None:
    from app.modules.annotations import service as ann_service
    from app.modules.annotations.schemas import RelationshipCreatePayload

    rels = _relationships(benchmark)
    async with AsyncSessionLocal() as db:
        for r in rels:
            await ann_service.create_relationship(
                ds_id, cfg["schema"], TENANT,
                RelationshipCreatePayload(relationship_type="many-to-one", **r), db)
        await db.commit()
    print(f"relationships: {len(rels)} manual relationship(s) upserted")


async def step_index(ds_id: str, cfg: dict, force: bool) -> None:
    from app.modules.nl_query.context_builder import index_schema
    t0 = time.perf_counter()
    async with AsyncSessionLocal() as db:
        result = await index_schema(ds_id, cfg["schema"], TENANT, db, force=force)
        await db.commit()
    print(f"index: {result}  ({time.perf_counter() - t0:.1f}s)")


async def step_knowledge(ds_id: str, cfg: dict, benchmark: str) -> None:
    """
    Store the curated dialect + query rules from benchmark_knowledge.py — the
    benchmark equivalent of scripts/seed_orbhrm_dialect.py and the 20 ORBHRM
    query rules. Dialect: same upsert as the ORBHRM seed. Rules: through
    query_rules.service.create_rule (validates trigger tables against the live
    scope); an existing rule with the same title is updated in place.
    """
    from app.modules.query_rules import service as qr_service
    from app.modules.query_rules.schemas import QueryRuleCreate, QueryRuleUpdate
    from scripts.benchmarks.benchmark_knowledge import KNOWLEDGE

    k = KNOWLEDGE[benchmark]
    schema = cfg["schema"]
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            INSERT INTO datasource_dialects
                (datasource_id, tenant_id, schema_name, syntax_notes, business_rules,
                 version, updated_by, is_active)
            VALUES (CAST(:ds AS uuid), :tid, :schema, :syntax, :rules, 1, :by, TRUE)
            ON CONFLICT (datasource_id, schema_name) DO UPDATE SET
                syntax_notes = EXCLUDED.syntax_notes, business_rules = EXCLUDED.business_rules,
                version = datasource_dialects.version + 1, updated_by = EXCLUDED.updated_by,
                is_active = TRUE, updated_at = NOW()
        """), {"ds": ds_id, "tid": TENANT, "schema": schema, "syntax": k["syntax"],
               "rules": k["business_rules"], "by": "benchmark_knowledge.py"})

        existing = {r["title"]: r for r in
                    (await qr_service.list_rules(ds_id, TENANT, schema, db))["rules"]}
        for rule in k["rules"]:
            if rule["title"] in existing:
                await qr_service.update_rule(ds_id, TENANT, schema, existing[rule["title"]]["id"],
                                             CREATED_BY, QueryRuleUpdate(**rule), db)
            else:
                await qr_service.create_rule(ds_id, TENANT, schema, CREATED_BY,
                                             QueryRuleCreate(**rule), db)
        await qr_service.invalidate_rules_cache(ds_id, db)
        await db.commit()
    print(f"knowledge: dialect upserted, {len(k['rules'])} query rule(s) stored")


async def step_code_domains(ds_id: str, cfg: dict, benchmark: str) -> None:
    """
    Declare the schema's flat lookup tables as code lookup sources, then run
    the product's own "Generate with AI" for their rows and save every
    suggestion (the row equivalent of `annotate`). Flat sources produce no
    category domains; their annotated rows ARE the grounding unit
    (code_domains/retrieval.py), embedded on save by upsert_row_annotation.
    """
    from app.modules.code_domains import declarations, row_annotations, row_generation
    from app.modules.code_domains import service as cd_service
    from app.modules.code_domains.indexer import index_code_domains
    from app.modules.code_domains.schemas import CodeLookupSourceCreate
    from scripts.benchmarks.benchmark_knowledge import KNOWLEDGE

    schema = cfg["schema"]
    for table in KNOWLEDGE[benchmark]["lookups"]:
        async with AsyncSessionLocal() as db:
            try:   # re-runs reuse the existing declaration
                src = await cd_service.get_source_by_table(ds_id, schema, table, TENANT, db)
            except ValueError:
                src = None
            if src is None:
                payload = CodeLookupSourceCreate(schema_name=schema, table_name=table)
                payload.table_name = await declarations.validate_declaration(
                    payload, datasource_id=ds_id, tenant_id=TENANT, schema_name=schema,
                    table_name=table, allowed_tables=None, db=db)
                created = await cd_service.create_source(ds_id, TENANT, CREATED_BY, payload, db)
                await db.commit()
                source_id = created["id"]
            else:
                source_id = str(src.id)

        saved = 0
        warnings: list[str] = []
        async for event, data in row_generation.generate_row_annotations(
                datasource_id=ds_id, source_id=source_id, tenant_id=TENANT, overwrite=False):
            if event == "row" and data.get("annotation"):
                async with AsyncSessionLocal() as db:
                    src = await cd_service.get_source(ds_id, source_id, TENANT, db)
                    await row_annotations.upsert_row_annotation(
                        datasource_id=ds_id, source=cd_service.source_view(src), tenant_id=TENANT,
                        user_id=CREATED_BY, row_key=data["row_key"], annotation=data["annotation"],
                        synonyms=data.get("synonyms"), db=db)
                    await db.commit()
                saved += 1
            elif event in ("warning", "error"):
                warnings.append(data.get("message", event))
        print(f"code_domains: {table:<16} {saved:>4} row annotation(s) saved"
              + (f"  WARN {warnings}" if warnings else ""), flush=True)

    async with AsyncSessionLocal() as db:
        result = await index_code_domains(ds_id, schema, TENANT, db)
        await cd_service.invalidate_grounding_cache(ds_id, db)
        await db.commit()
    print(f"code_domains: index {result}")


async def step_deactivate(ds_id: str) -> None:
    from app.modules.datasources import service as ds_service
    async with AsyncSessionLocal() as db:
        await ds_service.deactivate_datasource(ds_id, TENANT, db)
        await db.commit()
    print("deactivate: is_active=false (run --steps retest to reactivate)")


async def step_retest(ds_id: str) -> None:
    from app.modules.datasources import service as ds_service
    async with AsyncSessionLocal() as db:
        result = await ds_service.retest_saved_datasource(ds_id, TENANT, db)
        await db.commit()
    print(f"retest: {result.get('message') or result.get('status') or 'done'}")


async def amain(args) -> None:
    cfg = BENCHMARKS[args.benchmark]
    steps = [s.strip() for s in args.steps.split(",") if s.strip()]
    ds_id = await step_create(cfg) if "create" in steps else await _datasource_id(cfg["name"])
    if not ds_id:
        raise SystemExit(f"datasource {cfg['name']!r} not registered — run --steps create first")
    if "retest" in steps:
        await step_retest(ds_id)
    if "official_descriptions" in steps:
        await step_official_descriptions(ds_id, cfg)
    if "annotate" in steps:
        await step_annotate(ds_id, cfg, args.reannotate)
    if "relationships" in steps:
        await step_relationships(ds_id, cfg, args.benchmark)
    if "knowledge" in steps:
        await step_knowledge(ds_id, cfg, args.benchmark)
    if "code_domains" in steps:
        await step_code_domains(ds_id, cfg, args.benchmark)
    if "index" in steps:
        await step_index(ds_id, cfg, args.force_index)
    if "deactivate" in steps:
        await step_deactivate(ds_id)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--benchmark", choices=sorted(BENCHMARKS), required=True)
    ap.add_argument("--steps", default="create,annotate,relationships,index",
                    help="comma list of: create, retest, annotate, relationships, knowledge, "
                         "code_domains, index, deactivate")
    ap.add_argument("--reannotate", action="store_true", help="regenerate tables already annotated")
    ap.add_argument("--force-index", action="store_true", help="re-embed everything")
    ap.add_argument("--bird-dir", type=Path, help="extracted BIRD dev folder (BIRD benchmarks only)")
    args = ap.parse_args()
    global BIRD_DIR
    BIRD_DIR = args.bird_dir
    asyncio.run(amain(args))


if __name__ == "__main__":
    main()
