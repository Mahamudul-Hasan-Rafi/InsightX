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
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_embeddings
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
    """Validate then quote an identifier (MSSQL brackets, else double quotes)."""
    if not name or not _SAFE_IDENT.match(name):
        raise ValueError(f"Unsafe identifier in code lookup source: {name!r}")
    return f"[{name}]" if engine == "mssql" else f'"{name}"'


def build_lookup_sql(source: dict[str, Any], engine: str) -> str:
    """
    The single read-only SELECT used to read a lookup table. Pure, so the
    quoting/validation contract is unit-testable without a database.
    """
    tbl = quote_ident(source["table_name"], engine)
    disc = quote_ident(source["discriminator_column"], engine)
    code = quote_ident(source["code_column"], engine)
    label = quote_ident(source["label_column"], engine)
    where = [f"{disc} IS NOT NULL", f"{code} IS NOT NULL"]
    if source.get("filter_column"):
        fval = str(source.get("filter_value") or "")
        if not _SAFE_FILTER_VALUE.match(fval):
            raise ValueError(f"Unsafe filter value in code lookup source: {fval!r}")
        where.append(f"{quote_ident(source['filter_column'], engine)} = '{fval}'")
    return (
        f"SELECT {disc}, {code}, {label} FROM {tbl} "
        f"WHERE {' AND '.join(where)} ORDER BY {disc}, {code}"
    )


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
    Index every declared lookup source for (datasource, schema). Flushes only;
    the caller commits (services-flush / routers-commit convention).

    Returns {sources, domains_total, embedded, unchanged, deleted, truncated,
    errors: [..]}.
    """
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql

    ds_uuid = str(uuid.UUID(str(datasource_id)))
    sources = (
        await db.execute(
            text("""
                SELECT id, table_name, discriminator_column, code_column, label_column,
                       filter_column, filter_value, reference_format
                FROM m3_code_lookup_sources
                WHERE datasource_id = :ds AND tenant_id = :tid AND schema_name = :schema
                ORDER BY table_name, discriminator_column
            """),
            {"ds": ds_uuid, "tid": tenant_id, "schema": schema_name},
        )
    ).mappings().all()

    summary: dict[str, Any] = {
        "sources": len(sources), "domains_total": 0, "embedded": 0,
        "unchanged": 0, "deleted": 0, "truncated": [], "errors": [],
    }
    if not sources:
        return summary

    config = await get_datasource_runtime_config(ds_uuid, tenant_id, db)
    config["schema_name"] = schema_name
    engine = config.get("engine", "postgresql")
    embedder = None

    for src in sources:
        src = dict(src)
        label = f"{src['table_name']}.{src['discriminator_column']}"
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

        grouped = group_rows(rows)
        summary["domains_total"] += len(grouped)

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
                discriminator_column=src["discriminator_column"],
                discriminator_value=disc_value,
                code_column=src["code_column"],
                label_column=src["label_column"],
                reference_format=src["reference_format"],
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
            vectors = await embedder.aembed_documents([doc for _, _, doc in pending])
            for (disc_value, values, doc), vec in zip(pending, vectors):
                await _upsert_domain(db, src, ds_uuid, tenant_id, schema_name,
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
                       d.values_json, d.embedded_text, s.reference_format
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
        label_column=row["label_column"],
        reference_format=row["reference_format"],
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
                join_idiom, value_count, values_json, embedded_text, embedding
            ) VALUES (
                :sid, :ds, :tid, :schema, :tbl,
                :disc, :val, :code, :label,
                :idiom, :n, CAST(:values AS jsonb), :doc, CAST(:vec AS vector)
            )
            ON CONFLICT (datasource_id, tenant_id, schema_name, table_name,
                         discriminator_column, discriminator_value)
            DO UPDATE SET
                source_id     = EXCLUDED.source_id,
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
            "code": src["code_column"], "label": src["label_column"], "idiom": idiom,
            "n": len(values), "values": json.dumps(values), "doc": doc, "vec": _vec_literal(vec),
        },
    )


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(str(v) for v in vec) + "]"
