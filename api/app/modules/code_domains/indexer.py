"""
app/modules/code_domains/indexer.py
───────────────────────────────────
Builds the code-value catalog (Phase B1): for every DECLARED lookup source,
read its rows from the TARGET database and upsert one embedded
`m3_code_domains` row per discriminator value.

    index_code_domains(datasource_id, schema_name, tenant_id, db)

Steps per source:
  1. One read-only SELECT of (discriminator, code, label) for the whole table,
     optionally filtered by the declared (filter_column, filter_value) pair.
     One query rather than 76 per-domain queries: ORBHRM PYCODMAS is ~10k
     rows, trivially small, and one round trip is far cheaper over a VPN.
  2. Group by discriminator -> ordered (code, label) value list.
  3. Build each domain's document (rendering.build_domain_document) and
     compare it with the stored `embedded_text`; only CHANGED or NEW domains
     are embedded (same incremental rule context_builder.index_schema uses —
     the vector is a pure function of the document, so text equality is an
     authoritative "nothing to do").
  4. Upsert changed domains; delete domains of this source that no longer
     exist in the target.

0026 — STRUCTURE IS OPTIONAL. Per source, first every row annotation is
re-checked against the live table (row_annotations.refresh_source_rows), then:
  category  -> the steps above (one domain per discriminator value)
  hierarchy -> group_hierarchy(): one domain per PARENT code with its direct
               children (domain_kind='hierarchy', parent column stored in
               discriminator_column, references are the bare child code)
  flat      -> no domains at all; annotated rows are the whole contribution
Row-annotation notes are folded into the matching domain values before the
documents are built, so a domain is retrievable by the organisation's wording.

Human review state (`proposed_label`, `label_status`, `domain_label`) is
PRESERVED across re-indexing — a re-run must never discard a reviewer's work.

Identifiers are validated and quoted exactly the way
knowledge_graph/containment_verifier.py does it; the filter value is bound as
an escaped literal after validation. Nothing from the declaration is ever
spliced into SQL unvalidated.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import embed_documents_batched, get_embeddings
from app.modules.code_domains.rendering import build_domain_document, join_idiom

logger = logging.getLogger(__name__)

# Safety ceiling on rows read from one lookup table. ORBHRM PYCODMAS is ~10k.
# Hitting it is logged loudly as truncation, never silently accepted.
MAX_LOOKUP_ROWS = 100_000

# Same identifier rule as knowledge_graph/containment_verifier.py::_SAFE_IDENT,
# plus '#', which Oracle permits in unquoted identifiers.
_SAFE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]*$")
# Filter values are short codes such as '999' — anything more exotic is refused
# rather than escaped, since this is a configuration value, not user data.
_SAFE_FILTER_VALUE = re.compile(r"^[A-Za-z0-9 _\-./]{1,100}$")


def quote_ident(name: str, engine: str) -> str:
    """
    Validate then quote an identifier: MSSQL brackets, Spark backticks, else
    double quotes. Spark reads "name" as a string literal, so double quotes
    there would return the column's NAME as every row's value.
    """
    if not name or not _SAFE_IDENT.match(name):
        raise ValueError(f"Unsafe identifier in code lookup source: {name!r}")
    if engine == "mssql":
        return f"[{name}]"
    return f"`{name}`" if engine == "delta_lakehouse" else f'"{name}"'


def build_lookup_sql(source: dict[str, Any], engine: str) -> str:
    """
    The single read-only SELECT used to read a STRUCTURED lookup table. Pure,
    so the quoting/validation contract is unit-testable without a database.

    Always returns three columns — (group, code, label):
      category  : (discriminator, code, label); rows without a discriminator
                  are skipped, exactly as before 0026.
      hierarchy : (parent, code, label-or-code); rows with a NULL parent are
                  KEPT — they are roots, and a root's label names the group of
                  its children.
    Row filters (0026: a list, AND-ed; the legacy single pair still read) are
    a quoted identifier plus a validated literal — never raw SQL.
    """
    from app.modules.code_domains.data_browser import effective_row_filters, table_ref

    # Same FROM target as the data browser: PostgreSQL/MSSQL are schema-
    # qualified (their executors set no search_path / default schema, so a
    # bare name resolved to public / dbo and every group read on a non-default
    # schema failed with "relation does not exist" — measured on ERP Benchmark,
    # schema erp, 2026-11-02). Oracle stays unqualified, byte-identical to before.
    tbl = table_ref(engine, source.get("schema_name"), source["table_name"])
    code = quote_ident(source["code_column"], engine)
    hierarchy = bool(source.get("parent_column")) and not source.get("discriminator_column")
    group = quote_ident(source["parent_column"] if hierarchy else source["discriminator_column"], engine)
    label = quote_ident(source["label_column"], engine) if source.get("label_column") else code
    where = [f"{code} IS NOT NULL"] if hierarchy else [f"{group} IS NOT NULL", f"{code} IS NOT NULL"]
    for f in effective_row_filters(source):
        fval = str(f.get("value") or "")
        if not _SAFE_FILTER_VALUE.match(fval):
            raise ValueError(f"Unsafe filter value in code lookup source: {fval!r}")
        where.append(f"{quote_ident(f['column'], engine)} = '{fval}'")
    return (
        f"SELECT {group}, {code}, {label} FROM {tbl} "
        f"WHERE {' AND '.join(where)} ORDER BY {group}, {code}"
    )


def group_hierarchy(
    rows: list[list[Any]],
    root_markers: list[Optional[str]] | None,
) -> tuple[dict[str, list[dict[str, str]]], dict[str, str]]:
    """
    (parent, code, label) rows -> ({parent_code: [{code, label}, ...]},
                                   {code: label} for every row).

    One group per parent with at least one child — the unit a question is
    usually about ("which leave types…" = the children of the LEAVE node).
    A row whose parent is a ROOT MARKER (NULL, '***', '0', … as declared) is a
    top-level row: it heads a group but belongs to none. A row that names
    itself as parent is skipped (a one-row cycle would make it its own
    child). A parent with no row of its own (an orphan reference) still forms
    a group — the children are real — and is logged so a steward can look.
    """
    markers = {None if m is None else str(m).strip() for m in (root_markers or [None])}
    groups: dict[str, list[dict[str, str]]] = {}
    labels: dict[str, str] = {}
    seen: dict[str, set[str]] = {}
    for r in rows:
        if len(r) < 3 or r[1] is None:
            continue
        code = str(r[1]).strip()
        if not code:
            continue
        label = "" if r[2] is None else str(r[2]).strip()
        labels.setdefault(code, label)
        parent = None if r[0] is None else (str(r[0]).strip() or None)
        if parent in markers or parent == code:
            if parent == code:
                logger.info("Hierarchy row %r names itself as parent — skipped.", code)
            continue
        if code in seen.setdefault(parent, set()):
            continue
        seen[parent].add(code)
        groups.setdefault(parent, []).append({"code": code, "label": label})
    orphans = [p for p in groups if p not in labels]
    if orphans:
        logger.info("Hierarchy has %d parent code(s) with no row of their own: %s", len(orphans), orphans[:10])
    return groups, labels


def group_rows(rows: list[list[Any]]) -> dict[str, list[dict[str, str]]]:
    """
    (discriminator, code, label) rows -> {discriminator: [{code, label}, ...]}.

    Values are trimmed (legacy CHAR columns pad with spaces). A duplicate code
    within a domain keeps its FIRST label — duplicates only arise when no
    company filter was declared, and the rows are already ordered.
    """
    grouped: dict[str, list[dict[str, str]]] = {}
    seen: dict[str, set[str]] = {}
    for r in rows:
        if len(r) < 3 or r[0] is None or r[1] is None:
            continue
        disc = str(r[0]).strip()
        code = str(r[1]).strip()
        label = "" if r[2] is None else str(r[2]).strip()
        if not disc or not code:
            continue
        if code in seen.setdefault(disc, set()):
            continue
        seen[disc].add(code)
        grouped.setdefault(disc, []).append({"code": code, "label": label})
    return grouped


async def index_code_domains(
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
) -> dict[str, Any]:
    """
    Index every declared lookup source for (datasource, schema).

    COMMITS PER SOURCE, deliberately departing from the services-flush /
    routers-commit convention — see the commit at the end of the source loop
    for why. The caller should still commit afterwards to pick up any trailing
    work (e.g. its own grounding-cache bump).

    A source that fails is recorded in `errors` and skipped; the run continues
    and returns normally, so one unreadable or un-embeddable lookup table can
    no longer fail the whole index.

    Returns {sources, domains_total, embedded, unchanged, deleted, truncated,
    errors: [..]}.
    """
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql

    ds_uuid = str(uuid.UUID(str(datasource_id)))
    sources = (
        await db.execute(
            text("""
                SELECT id, schema_name, table_name, discriminator_column, code_column, label_column,
                       key_columns, parent_column, root_markers, row_filters,
                       filter_column, filter_value, reference_format
                FROM m3_code_lookup_sources
                WHERE datasource_id = :ds AND tenant_id = :tid AND schema_name = :schema
                ORDER BY table_name
            """),
            {"ds": ds_uuid, "tid": tenant_id, "schema": schema_name},
        )
    ).mappings().all()

    summary: dict[str, Any] = {
        "sources": len(sources), "domains_total": 0, "embedded": 0,
        "unchanged": 0, "deleted": 0, "rows_checked": 0, "rows_stale": 0,
        "rows_embedded": 0, "truncated": [], "errors": [],
    }
    if not sources:
        return summary

    config = await get_datasource_runtime_config(ds_uuid, tenant_id, db)
    config["schema_name"] = schema_name
    engine = config.get("engine", "postgresql")
    embedder = None

    from app.modules.code_domains.row_annotations import refresh_source_rows

    for src in sources:
        src = dict(src)
        src["id"] = str(src["id"])
        label = src["table_name"]

        # ── Row annotations (every source, structured or flat) ───────────────
        # First, so their notes can be folded into this run's domain values.
        notes: dict[tuple, str] = {}
        try:
            rows_out = await refresh_source_rows(config=config, source=src, tenant_id=tenant_id, db=db)
            summary["rows_checked"] += rows_out["checked"]
            summary["rows_stale"] += rows_out["stale"]
            summary["rows_embedded"] += rows_out["embedded"]
            notes = rows_out["notes"]
        except Exception as exc:  # noqa: BLE001 — report per source, keep going
            logger.warning("Row-annotation refresh failed for %s: %s", label, exc)
            summary["errors"].append(f"{label} (row annotations): {type(exc).__name__}: {str(exc)[:200]}")

        # ── Structured groups ─────────────────────────────────────────────────
        is_category = bool(src.get("discriminator_column"))
        is_hierarchy = bool(src.get("parent_column")) and not is_category
        if not (is_category or is_hierarchy):
            # FLAT table: nothing to group. Its annotated rows (above) are its
            # whole contribution — and any domains left from an earlier
            # structure are removed so they cannot keep answering questions.
            res = await db.execute(text("DELETE FROM m3_code_domains WHERE source_id = :sid"), {"sid": src["id"]})
            summary["deleted"] += res.rowcount or 0
            continue

        kind = "category" if is_category else "hierarchy"
        group_col = src["discriminator_column"] if is_category else src["parent_column"]
        try:
            sql = build_lookup_sql(src, engine)
            result = await execute_sql(config, sql, max_rows=MAX_LOOKUP_ROWS)
        except Exception as exc:  # noqa: BLE001 — report per source, keep going
            logger.warning("Code-domain read failed for %s: %s", label, exc)
            summary["errors"].append(f"{label}: {type(exc).__name__}: {str(exc)[:200]}")
            continue

        rows = result.get("rows") or []
        if len(rows) >= MAX_LOOKUP_ROWS:
            logger.warning("Code-domain read for %s hit the %d-row ceiling — catalog is TRUNCATED.",
                           label, MAX_LOOKUP_ROWS)
            summary["truncated"].append(label)

        if is_category:
            grouped = group_rows(rows)
        else:
            grouped, _ = group_hierarchy(rows, src.get("root_markers"))
        # Fold row-annotation notes into their values. A value without a note
        # keeps the pre-0026 shape exactly, so its document is unchanged.
        if notes:
            for gval, values in grouped.items():
                for v in values:
                    note = notes.get((gval, v["code"]))
                    if note:
                        v["note"] = note
        summary["domains_total"] += len(grouped)

        # Domains this source built under a DIFFERENT structure (kind or
        # grouping column changed) no longer describe anything declared.
        res = await db.execute(
            text("""
                DELETE FROM m3_code_domains
                WHERE source_id = :sid AND (domain_kind <> :kind OR discriminator_column <> :gcol)
            """),
            {"sid": src["id"], "kind": kind, "gcol": group_col},
        )
        summary["deleted"] += res.rowcount or 0

        # Hierarchy references store the bare child code; category keeps its
        # declared format. Label column falls back to the code column.
        ref_format = src["reference_format"] if is_category else "code_only"
        label_col = src.get("label_column") or src["code_column"]

        existing = {
            r["discriminator_value"]: r
            for r in (
                await db.execute(
                    text("""
                        SELECT id, discriminator_value, embedded_text, domain_label, label_status
                        FROM m3_code_domains WHERE source_id = :sid
                    """),
                    {"sid": str(src["id"])},
                )
            ).mappings().all()
        }

        pending: list[tuple[str, list[dict[str, str]], str]] = []
        for disc_value, values in grouped.items():
            prev = existing.get(disc_value)
            approved = prev["domain_label"] if prev is not None and prev["label_status"] == "approved" else None
            doc = build_domain_document(
                table=src["table_name"],
                discriminator_column=group_col,
                discriminator_value=disc_value,
                code_column=src["code_column"],
                label_column=label_col,
                reference_format=ref_format,
                approved_label=approved,
                values=values,
            )
            if prev is not None and prev["embedded_text"] == doc:
                summary["unchanged"] += 1
                continue
            pending.append((disc_value, values, doc))

        if pending:
            if embedder is None:
                embedder = await get_embeddings(tenant_id=tenant_id, db=db)
            try:
                # Batched — see llm_factory.embed_documents_batched(). One
                # aembed_documents() call carrying EVERY pending domain is what
                # made this endpoint fail on lookup-heavy schemas such as
                # ORBHRM: all of them had to embed inside a single request
                # bounded by settings.embed_timeout_seconds.
                vectors = await embed_documents_batched(embedder, [doc for _, _, doc in pending])
            except Exception as exc:  # noqa: BLE001 — report per source, keep going
                # Contained exactly like the lookup-read and row-annotation
                # failures above. Previously this escaped to the router, which
                # turned the whole call into a 502 and — because nothing had
                # been committed — discarded the work of every source already
                # processed, so a retry restarted from zero and normally died
                # at the same table.
                logger.warning("Code-domain embedding failed for %s: %s", label, exc)
                summary["errors"].append(
                    f"{label} (domain embedding): {type(exc).__name__}: {str(exc)[:200]}"
                )
                # Keep what this source already achieved (its row annotations).
                await db.commit()
                continue
            shaped = {**src, "discriminator_column": group_col, "label_column": src.get("label_column"),
                      "reference_format": ref_format, "domain_kind": kind}
            for (disc_value, values, doc), vec in zip(pending, vectors):
                await _upsert_domain(db, shaped, ds_uuid, tenant_id, schema_name,
                                     disc_value, values, doc, vec)
            summary["embedded"] += len(pending)

        # Domains that vanished from the target lookup table.
        gone = [v for v in existing if v not in grouped]
        if gone:
            res = await db.execute(
                text("DELETE FROM m3_code_domains WHERE source_id = :sid AND discriminator_value = ANY(:gone)"),
                {"sid": str(src["id"]), "gone": gone},
            )
            summary["deleted"] += res.rowcount or 0

        # ── Commit this source ───────────────────────────────────────────────
        # Deliberate deviation from services-flush / routers-commit, for
        # resumability: indexing a large schema takes minutes, and with one
        # commit at the very end ANY failure (embed timeout, dropped VPN,
        # restarted container) threw away every source that had already
        # succeeded. Sources are independent and `_upsert_domain` is
        # idempotent, so committing here lets a retry RESUME instead of
        # restart. Safe to do mid-request: get_db() holds no outer
        # transaction, and the sessionmaker sets expire_on_commit=False, so
        # nothing already loaded goes stale.
        await db.commit()

    await db.flush()
    logger.info("Code-domain index for %s/%s: %s", ds_uuid, schema_name, summary)
    return summary


async def reembed_domain(domain_id: str, tenant_id: str, db: AsyncSession) -> bool:
    """
    Rebuild and re-embed ONE domain after its approved label changed (the label
    is part of the embedded document). Flushes only. Returns False when the
    domain no longer exists.
    """
    row = (
        await db.execute(
            text("""
                SELECT d.id, d.table_name, d.discriminator_column, d.discriminator_value,
                       d.code_column, d.label_column, d.domain_label, d.label_status,
                       d.values_json, d.embedded_text, d.domain_kind, s.reference_format
                FROM m3_code_domains d JOIN m3_code_lookup_sources s ON s.id = d.source_id
                WHERE d.id = :id AND d.tenant_id = :tid
            """),
            {"id": str(domain_id), "tid": tenant_id},
        )
    ).mappings().first()
    if row is None:
        return False
    doc = build_domain_document(
        table=row["table_name"],
        discriminator_column=row["discriminator_column"],
        discriminator_value=row["discriminator_value"],
        code_column=row["code_column"],
        # Same argument shaping as index_code_domains, so a re-embed after a
        # label change produces exactly the document a full index would.
        label_column=row["label_column"] or row["code_column"],
        reference_format=row["reference_format"] if row["domain_kind"] == "category" else "code_only",
        approved_label=row["domain_label"] if row["label_status"] == "approved" else None,
        values=list(row["values_json"] or []),
    )
    if doc == row["embedded_text"]:
        return True
    embedder = await get_embeddings(tenant_id=tenant_id, db=db)
    vec = await embedder.aembed_query(doc)
    await db.execute(
        text("""
            UPDATE m3_code_domains
               SET embedded_text = :doc, embedding = CAST(:vec AS vector),
                   indexed_at = NOW(), updated_at = NOW()
             WHERE id = :id
        """),
        {"doc": doc, "vec": _vec_literal(vec), "id": str(domain_id)},
    )
    await db.flush()
    return True


async def _upsert_domain(
    db: AsyncSession,
    src: dict[str, Any],
    ds_uuid: str,
    tenant_id: str,
    schema_name: str,
    disc_value: str,
    values: list[dict[str, str]],
    doc: str,
    vec: list[float],
) -> None:
    idiom = join_idiom(src["table_name"], src["discriminator_column"], disc_value,
                       src["code_column"], src["reference_format"])
    await db.execute(
        text("""
            INSERT INTO m3_code_domains (
                source_id, datasource_id, tenant_id, schema_name, table_name,
                discriminator_column, discriminator_value, code_column, label_column,
                domain_kind, join_idiom, value_count, values_json, embedded_text, embedding
            ) VALUES (
                :sid, :ds, :tid, :schema, :tbl,
                :disc, :val, :code, :label,
                :kind, :idiom, :n, CAST(:values AS jsonb), :doc, CAST(:vec AS vector)
            )
            ON CONFLICT (datasource_id, tenant_id, schema_name, table_name,
                         discriminator_column, discriminator_value)
            DO UPDATE SET
                source_id     = EXCLUDED.source_id,
                domain_kind   = EXCLUDED.domain_kind,
                code_column   = EXCLUDED.code_column,
                label_column  = EXCLUDED.label_column,
                join_idiom    = EXCLUDED.join_idiom,
                value_count   = EXCLUDED.value_count,
                values_json   = EXCLUDED.values_json,
                embedded_text = EXCLUDED.embedded_text,
                embedding     = EXCLUDED.embedding,
                indexed_at    = NOW(),
                updated_at    = NOW()
                -- proposed_label / label_status / domain_label deliberately
                -- NOT updated: re-indexing must never discard review work.
        """),
        {
            "sid": str(src["id"]), "ds": ds_uuid, "tid": tenant_id, "schema": schema_name,
            "tbl": src["table_name"], "disc": src["discriminator_column"], "val": disc_value,
            "code": src["code_column"], "label": src.get("label_column"), "idiom": idiom,
            "kind": src.get("domain_kind") or "category",
            "n": len(values), "values": json.dumps(values), "doc": doc, "vec": _vec_literal(vec),
        },
    )


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(str(v) for v in vec) + "]"
