"""
app/modules/code_domains/retrieval.py
─────────────────────────────────────
Question-time value grounding (Phases B1 + B2), called from
`table_selector_node` AFTER the table ranking — i.e. after intent
classification, and without ever touching `glossary_context`.

    ground_question()
      1. bound glossary terms matching the question   (glossary/resolution.py)
      2. cosine search over m3_code_domains, reusing the question vector
         table_selector already computed — the question is never embedded twice
      3. domains pinned by a resolved term are added even if the vector search
         missed them (a hard constraint whose codes are invisible is useless)
      4. render both prompt blocks; report lookup tables that must be appended

ZERO COST WHEN UNUSED
─────────────────────
The first thing it does is two cheap indexed existence checks. A datasource
with no indexed code domains and no bound glossary terms (EKYC today) returns
an empty GroundingResult, and table_selector returns exactly what it would
have returned before this module existed.

THE SIMILARITY FLOOR IS NOT TUNED ON THE EVAL SUITE
───────────────────────────────────────────────────
CODE_DOMAIN_MIN_SIMILARITY is a conservative starting value, justified
mechanically: on this deployment's embedding model, table-document top
similarities sit around 0.30-0.45, and domain documents are shorter and more
topical, so a question that is genuinely about a domain clears 0.30
comfortably while unrelated questions mostly do not. Misjudging it errs toward
ADDING context (the direction every measured change in this pipeline has
tolerated). Every similarity is recorded in the per-hit trace so the value can
be re-derived from retrieval-only traces — NOT by nudging it until the 30-case
gate passes, which the anti-overfitting protocol forbids.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.code_domains.rendering import (
    question_tokens,
    render_code_domain_block,
    render_code_row_block,
    render_resolved_terms_block,
)
from app.modules.glossary.resolution import match_resolved_terms

logger = logging.getLogger(__name__)

# Defaults only — the live values come from settings (code_domain_top_k /
# code_domain_min_similarity, code_row_top_k / code_row_min_similarity), so
# they can be re-derived from retrieval-only traces. See the module docstring
# before changing them.
CODE_DOMAIN_TOP_K = settings.code_domain_top_k
CODE_DOMAIN_MIN_SIMILARITY = settings.code_domain_min_similarity
# Each annotated-row channel reads this deep before fusion (same depth as
# context_builder's table channels).
ROW_CHANNEL_DEPTH = 30


@dataclass
class GroundingResult:
    """Everything value grounding contributes to one turn."""
    code_domain_context:    str = ""
    code_domain_hits:       list[dict[str, Any]] = field(default_factory=list)
    resolved_terms_context: str = ""
    resolved_terms:         list[dict[str, Any]] = field(default_factory=list)
    # Annotated lookup rows (0026) — the structure-free grounding unit.
    code_row_context:       str = ""
    code_row_hits:          list[dict[str, Any]] = field(default_factory=list)
    # Lookup tables required by a hit or a resolved term that were NOT in the
    # semantic top-k. Appended by table_selector — never evicting anything —
    # so the model always has the DDL for a table it is told to join.
    appended_tables:        list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.code_domain_context or self.resolved_terms_context
                    or self.code_row_context or self.appended_tables)


async def ground_question(
    *,
    question: str,
    q_vec_str: Optional[str],
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    allowed_tables: Optional[list[str]],
    glossary_term_ids: list[str],
    selected_tables: list[str],
    db: AsyncSession,
) -> GroundingResult:
    """Compute value grounding for one question. See the module docstring."""
    ds_uuid = str(uuid.UUID(str(datasource_id)))

    # ── 1. Bound glossary terms (B2) ─────────────────────────────────────────
    resolved = await match_resolved_terms(
        question=question,
        datasource_id=ds_uuid,
        tenant_id=tenant_id,
        explicit_term_ids=glossary_term_ids,
        allowed_tables=allowed_tables,
        db=db,
    )

    has_domains = (
        await db.execute(
            text("""
                SELECT EXISTS (
                    SELECT 1 FROM m3_code_domains
                    WHERE datasource_id = :ds AND tenant_id = :tid AND schema_name = :schema
                )
            """),
            {"ds": ds_uuid, "tid": tenant_id, "schema": schema_name},
        )
    ).scalar()

    has_rows = await _has_annotated_rows(ds_uuid, tenant_id, schema_name, db)

    if not has_domains and not resolved and not has_rows:
        return GroundingResult()

    # ── 2. Similarity search over code domains (B1) ─────────────────────────
    domains: list[dict[str, Any]] = []
    if has_domains and q_vec_str:
        params: dict[str, Any] = {
            "q_vec": q_vec_str, "ds": ds_uuid, "tid": tenant_id,
            "schema": schema_name, "k": settings.code_domain_top_k,
        }
        # Authorization is applied INSIDE the query, before LIMIT — the same
        # rule table_selector follows, so a forbidden lookup table can neither
        # leak into the prompt nor occupy a top-k slot.
        allowed_clause = ""
        if allowed_tables is not None:
            allowed_clause = " AND UPPER(d.table_name) = ANY(:allowed_upper)"
            params["allowed_upper"] = [t.upper() for t in allowed_tables]
        rows = (
            await db.execute(
                text(f"""
                    SELECT d.id, d.table_name, d.discriminator_column, d.discriminator_value,
                           d.code_column, d.label_column, d.domain_label, d.label_status,
                           d.values_json, s.reference_format,
                           1 - (d.embedding <=> CAST(:q_vec AS vector)) AS similarity
                    FROM m3_code_domains d
                    JOIN m3_code_lookup_sources s ON s.id = d.source_id
                    WHERE d.datasource_id = :ds AND d.tenant_id = :tid AND d.schema_name = :schema
                    {allowed_clause}
                    ORDER BY d.embedding <=> CAST(:q_vec AS vector)
                    LIMIT :k
                """),
                params,
            )
        ).mappings().all()
        for r in rows:
            sim = float(r["similarity"]) if r["similarity"] is not None else 0.0
            if sim < settings.code_domain_min_similarity:
                continue
            domains.append(_domain_dict(r, similarity=sim, reason="similarity"))

    # ── 3. Domains pinned by resolved terms ──────────────────────────────────
    for term in resolved:
        match = next((d for d in domains if _same_domain(d, term)), None)
        if match is None and has_domains:
            row = (
                await db.execute(
                    text("""
                        SELECT d.id, d.table_name, d.discriminator_column, d.discriminator_value,
                               d.code_column, d.label_column, d.domain_label, d.label_status,
                               d.values_json, s.reference_format, NULL AS similarity
                        FROM m3_code_domains d
                        JOIN m3_code_lookup_sources s ON s.id = d.source_id
                        WHERE d.datasource_id = :ds AND d.tenant_id = :tid AND d.schema_name = :schema
                          AND UPPER(d.table_name) = :tbl
                          AND UPPER(d.discriminator_column) = :disc
                          AND d.discriminator_value = :val
                        LIMIT 1
                    """),
                    {"ds": ds_uuid, "tid": tenant_id, "schema": schema_name,
                     "tbl": term["table"].upper(), "disc": term["discriminator"].upper(),
                     "val": term["discriminator_value"]},
                )
            ).mappings().first()
            if row is not None:
                match = _domain_dict(row, similarity=None, reason="resolved_term")
                domains.append(match)
        if match is not None:
            match.setdefault("pinned_codes", [])
            match["pinned_codes"] = sorted(set(match["pinned_codes"]) | set(term["codes"]))
            term["reference_format"] = match["reference_format"]
        else:
            # Catalog not indexed for this domain — render the binding anyway,
            # with ORBHRM's convention as the default reference format.
            term.setdefault("reference_format", "concatenated")

    # ── 4. Annotated lookup rows (0026) ─────────────────────────────────────
    rows: list[dict[str, Any]] = []
    if has_rows:
        rows = await _retrieve_rows(
            question=question, q_vec_str=q_vec_str, ds_uuid=ds_uuid, tenant_id=tenant_id,
            schema_name=schema_name, allowed_tables=allowed_tables, db=db,
        )
        rows = drop_rows_covered_by_domains(rows, domains)

    # ── 5. Render + tables to append ────────────────────────────────────────
    selected_upper = {t.upper() for t in selected_tables}
    appended: list[str] = []
    for name in [d["table"] for d in domains] + [t["table"] for t in resolved] + [r["table"] for r in rows]:
        if name.upper() not in selected_upper and name.upper() not in {a.upper() for a in appended}:
            appended.append(name)

    hits = [
        {k: d[k] for k in ("domain_id", "table", "discriminator_column", "discriminator_value",
                           "code_column", "domain_label", "similarity", "reason")}
        for d in domains
    ]
    if domains or resolved:
        logger.info(
            "Value grounding: %d code domain(s) %s, %d resolved term(s) %s, appended tables %s",
            len(domains),
            [f"{d['discriminator_value']}@{d['similarity']:.3f}" if d["similarity"] is not None
             else f"{d['discriminator_value']}@pinned" for d in domains],
            len(resolved), [t["keyword"] for t in resolved], appended,
        )

    if rows:
        logger.info("Value grounding: %d annotated row(s) %s",
                    len(rows), [f"{r['table']}:{r['reason']}" for r in rows])

    return GroundingResult(
        code_domain_context=render_code_domain_block(domains, question, schema_name),
        code_domain_hits=hits,
        resolved_terms_context=render_resolved_terms_block(resolved, schema_name),
        resolved_terms=resolved,
        code_row_context=render_code_row_block(rows, schema_name),
        code_row_hits=[
            {k: r[k] for k in ("row_id", "table", "row_key", "similarity", "reason")} for r in rows
        ],
        appended_tables=appended,
    )


def _domain_dict(row: Any, *, similarity: Optional[float], reason: str) -> dict[str, Any]:
    """Normalise a DB row into the shape rendering.render_code_domain_block expects."""
    approved = row["domain_label"] if row["label_status"] == "approved" else None
    return {
        "domain_id":            str(row["id"]),
        "table":                row["table_name"],
        "discriminator_column": row["discriminator_column"],
        "discriminator_value":  row["discriminator_value"],
        "code_column":          row["code_column"],
        "label_column":         row["label_column"],
        "domain_label":         approved,
        "reference_format":     row["reference_format"] or "concatenated",
        "values":               list(row["values_json"] or []),
        "similarity":           round(similarity, 4) if similarity is not None else None,
        "reason":               reason,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Annotated lookup rows (0026)
# ─────────────────────────────────────────────────────────────────────────────
#
# Three channels, fused by Reciprocal Rank Fusion exactly like table retrieval
# (context_builder.rank_fusion), because no single one is reliable alone:
#   dense   — cosine over the row document (annotation-led), reusing the
#             question vector table_selector already computed;
#   lexical — full-text over the same document ('simple' config: rows are
#             mostly codes and proper names, which stemming mangles), OR-ed
#             prefix terms so one missing word cannot zero a row;
#   exact   — a question token equal to a real key value (not for fingerprint
#             keys, whose "key" is every column), or a declared synonym that
#             appears verbatim in the question.
# A DENSE-ONLY hit must clear code_row_min_similarity; a lexical or exact hit
# is a direct, checkable match and is always kept.
#
# Every channel runs in its own SAVEPOINT. A failed statement would otherwise
# abort the request's whole transaction and take the query-rules read (and
# everything after it) down with it — e.g. on a database where 0026's DDL has
# not been applied yet. Each channel fails OPEN to "no hits".

_ROW_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


def _scope_sql(alias: str = "r") -> str:
    return (f"{alias}.datasource_id = :ds AND {alias}.tenant_id = :tid "
            f"AND {alias}.schema_name = :schema AND NOT {alias}.is_stale")


async def _has_annotated_rows(ds_uuid: str, tenant_id: str, schema_name: str, db: AsyncSession) -> bool:
    try:
        async with db.begin_nested():
            return bool((await db.execute(
                text(f"SELECT EXISTS (SELECT 1 FROM m3_code_row_annotations r WHERE {_scope_sql()})"),
                {"ds": ds_uuid, "tid": tenant_id, "schema": schema_name},
            )).scalar())
    except Exception as exc:  # noqa: BLE001 — additive feature, fail open
        logger.info("Annotated-row check skipped (%s).", type(exc).__name__)
        return False


async def _channel(db: AsyncSession, sql: str, params: dict[str, Any]) -> list[Any]:
    try:
        async with db.begin_nested():
            return list((await db.execute(text(sql), params)).all())
    except Exception as exc:  # noqa: BLE001
        logger.info("Annotated-row channel skipped (%s: %s).", type(exc).__name__, str(exc)[:120])
        return []


def lexical_query(question: str) -> str:
    """OR-ed prefix tsquery from content tokens ([a-z0-9] only, so always valid syntax)."""
    return " | ".join(f"{t}:*" for t in question_tokens(question))


def exact_tokens(question: str) -> list[str]:
    """Lower-cased alphanumeric tokens of ≥2 chars — codes like 'lv003' included."""
    return sorted({t.lower() for t in _ROW_TOKEN_RE.findall(question or "") if len(t) >= 2})


async def _retrieve_rows(
    *,
    question: str,
    q_vec_str: Optional[str],
    ds_uuid: str,
    tenant_id: str,
    schema_name: str,
    allowed_tables: Optional[list[str]],
    db: AsyncSession,
) -> list[dict[str, Any]]:
    """Top annotated rows for the question (see the section comment above)."""
    from app.modules.nl_query.context_builder import rank_fusion

    base = {"ds": ds_uuid, "tid": tenant_id, "schema": schema_name, "depth": ROW_CHANNEL_DEPTH}
    allowed = ""
    if allowed_tables is not None:
        # Authorization INSIDE each query, before LIMIT — a forbidden table can
        # neither leak into the prompt nor occupy a slot.
        allowed = " AND UPPER(r.table_name) = ANY(:allowed_upper)"
        base["allowed_upper"] = [t.upper() for t in allowed_tables]

    dense: list[str] = []
    sims: dict[str, float] = {}
    if q_vec_str:
        for rid, sim in await _channel(db, f"""
            SELECT r.id::text, 1 - (r.embedding <=> CAST(:q_vec AS vector))
            FROM m3_code_row_annotations r
            WHERE {_scope_sql()} AND r.embedding IS NOT NULL{allowed}
            ORDER BY r.embedding <=> CAST(:q_vec AS vector)
            LIMIT :depth
        """, {**base, "q_vec": q_vec_str}):
            dense.append(rid)
            sims[rid] = float(sim or 0.0)

    lexical: list[str] = []
    tsq = lexical_query(question)
    if tsq:
        lexical = [r[0] for r in await _channel(db, f"""
            SELECT r.id::text
            FROM m3_code_row_annotations r
            WHERE {_scope_sql()}{allowed}
              AND to_tsvector('simple', coalesce(r.embedded_text, '')) @@ to_tsquery('simple', :tsq)
            ORDER BY ts_rank_cd(to_tsvector('simple', coalesce(r.embedded_text, '')),
                                to_tsquery('simple', :tsq)) DESC
            LIMIT :depth
        """, {**base, "tsq": tsq})]

    exact: list[str] = []
    toks = exact_tokens(question)
    if toks:
        exact = [r[0] for r in await _channel(db, f"""
            SELECT r.id::text
            FROM m3_code_row_annotations r
            WHERE {_scope_sql()}{allowed}
              AND (
                (r.key_kind <> 'fingerprint' AND EXISTS (
                    SELECT 1 FROM jsonb_each_text(r.row_key) kv WHERE lower(kv.value) = ANY(:toks)))
                OR EXISTS (
                    SELECT 1 FROM jsonb_array_elements_text(coalesce(r.synonyms, '[]'::jsonb)) s
                    WHERE length(s) >= 3 AND position(lower(s) IN :q_lower) > 0)
              )
            LIMIT :depth
        """, {**base, "toks": toks, "q_lower": (question or "").lower()})]

    ranked = select_row_ids(
        dense=dense, sims=sims, lexical=lexical, exact=exact,
        top_k=settings.code_row_top_k, min_similarity=settings.code_row_min_similarity,
        fuse=rank_fusion,
    )
    if not ranked:
        return []

    details = await _channel(db, """
        SELECT r.id::text AS row_id, r.table_name, r.row_key, r.key_kind, r.row_snapshot,
               r.annotation, r.synonyms,
               s.key_columns, s.code_column, s.label_column, s.discriminator_column,
               s.parent_column, s.reference_format
        FROM m3_code_row_annotations r
        JOIN m3_code_lookup_sources s ON s.id = r.source_id
        WHERE r.id = ANY(CAST(:ids AS uuid[]))
    """, {"ids": [rid for rid, _ in ranked]})
    by_id = {d.row_id: d for d in details}
    out: list[dict[str, Any]] = []
    for rid, reason in ranked:
        d = by_id.get(rid)
        if d is None:
            continue
        out.append({
            "row_id": rid,
            "table": d.table_name,
            "row_key": dict(d.row_key or {}),
            "key_kind": d.key_kind,
            "snapshot": dict(d.row_snapshot or {}),
            "annotation": d.annotation,
            "synonyms": list(d.synonyms or []) or None,
            "source": {
                "key_columns": d.key_columns, "code_column": d.code_column,
                "label_column": d.label_column, "discriminator_column": d.discriminator_column,
                "parent_column": d.parent_column, "reference_format": d.reference_format,
            },
            "similarity": round(sims[rid], 4) if rid in sims else None,
            "reason": reason,
        })
    return out


def select_row_ids(
    *,
    dense: list[str],
    sims: dict[str, float],
    lexical: list[str],
    exact: list[str],
    top_k: int,
    min_similarity: float,
    fuse,
) -> list[tuple[str, str]]:
    """
    Pure fusion + floor: [(row_id, reason)] best first. `reason` names the
    strongest evidence ('exact' > 'lexical' > 'similarity') for the trace.
    """
    fused = fuse({"document": dense, "lexical": lexical, "exact": exact}, top_k=len(dense) + len(lexical) + len(exact))
    lex, ex = set(lexical), set(exact)
    out: list[tuple[str, str]] = []
    for rid in fused:
        if rid in ex:
            reason = "exact"
        elif rid in lex:
            reason = "lexical"
        elif sims.get(rid, 0.0) >= min_similarity:
            reason = "similarity"
        else:
            continue  # a weak dense-only hit is noise, not grounding
        out.append((rid, reason))
        if len(out) >= top_k:
            break
    return out


def drop_rows_covered_by_domains(rows: list[dict[str, Any]], domains: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Remove a row hit whose meaning is ALREADY in the code-domain block: the
    indexer folds a row's annotation into its domain value as `note`, so the
    same sentence would otherwise appear twice in the prompt.
    """
    covered = {
        (d["table"].upper(), str(d["discriminator_value"]), str(v.get("code")))
        for d in domains for v in (d.get("values") or []) if v.get("note")
    }
    if not covered:
        return rows
    kept = []
    for r in rows:
        src = r.get("source") or {}
        group_col = src.get("discriminator_column") or src.get("parent_column")
        code_col = src.get("code_column")
        snap = {k.upper(): v for k, v in (r.get("snapshot") or {}).items()}
        if group_col and code_col:
            key = (r["table"].upper(), str(snap.get(group_col.upper())), str(snap.get(code_col.upper())))
            if key in covered:
                continue
        kept.append(r)
    return kept


def _same_domain(domain: dict[str, Any], term: dict[str, Any]) -> bool:
    return (
        domain["table"].upper() == term["table"].upper()
        and domain["discriminator_column"].upper() == term["discriminator"].upper()
        and domain["discriminator_value"] == term["discriminator_value"]
    )
