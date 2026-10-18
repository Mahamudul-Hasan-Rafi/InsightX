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
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.code_domains.rendering import (
    render_code_domain_block,
    render_resolved_terms_block,
)
from app.modules.glossary.resolution import match_resolved_terms

logger = logging.getLogger(__name__)

# At most this many domains are retrieved by similarity (plan §B1: top-5).
CODE_DOMAIN_TOP_K = 5
# See the module docstring before changing this.
CODE_DOMAIN_MIN_SIMILARITY = 0.30


@dataclass
class GroundingResult:
    """Everything value grounding contributes to one turn."""
    code_domain_context:    str = ""
    code_domain_hits:       list[dict[str, Any]] = field(default_factory=list)
    resolved_terms_context: str = ""
    resolved_terms:         list[dict[str, Any]] = field(default_factory=list)
    # Lookup tables required by a hit or a resolved term that were NOT in the
    # semantic top-k. Appended by table_selector — never evicting anything —
    # so the model always has the DDL for a table it is told to join.
    appended_tables:        list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.code_domain_context or self.resolved_terms_context or self.appended_tables)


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

    if not has_domains and not resolved:
        return GroundingResult()

    # ── 2. Similarity search over code domains (B1) ─────────────────────────
    domains: list[dict[str, Any]] = []
    if has_domains and q_vec_str:
        params: dict[str, Any] = {
            "q_vec": q_vec_str, "ds": ds_uuid, "tid": tenant_id,
            "schema": schema_name, "k": CODE_DOMAIN_TOP_K,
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
            if sim < CODE_DOMAIN_MIN_SIMILARITY:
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

    # ── 4. Render + tables to append ────────────────────────────────────────
    selected_upper = {t.upper() for t in selected_tables}
    appended: list[str] = []
    for name in [d["table"] for d in domains] + [t["table"] for t in resolved]:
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

    return GroundingResult(
        code_domain_context=render_code_domain_block(domains, question, schema_name),
        code_domain_hits=hits,
        resolved_terms_context=render_resolved_terms_block(resolved, schema_name),
        resolved_terms=resolved,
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


def _same_domain(domain: dict[str, Any], term: dict[str, Any]) -> bool:
    return (
        domain["table"].upper() == term["table"].upper()
        and domain["discriminator_column"].upper() == term["discriminator"].upper()
        and domain["discriminator_value"] == term["discriminator_value"]
    )
