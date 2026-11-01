"""
schema_exploration/selection.py
────────────────────────────────
Table selection between retrieval and rendering — the SQL pipeline's own
LLM re-ranker (nl_query/table_reranker.py), reused as is.

WHY. Retrieval produces one fused ranking, and render_context spends the
token budget in that order. A question that names several topics ranks the
tables of its most frequent topic first, so they take every full block and
the others are compacted or left out by name — including a table that is
the only source for one of the topics, or the lookup that turns a code into
a label.

The chat pipeline met the same failure for bridge tables and answered it
with a reasoning step: a model reads a compact catalogue of the candidates —
each table's business description, synonyms, grain, role and business
domains (heading_text, the identity card the index builds from the curated
annotations) plus its trusted joins and the datasource's reviewed
conventions — and names the tables the question needs. Running the SAME
step here means a schema question and a data question about the same thing
select their tables the same way.

SAFETY, inherited from rerank_tables and kept by the merge below:
  * it only REORDERS: every candidate stays a candidate, a name the model
    invents is dropped, and at most six tables are promoted per call;
  * exact table mentions are protected (always first);
  * candidates are filtered by the caller's grants, and the catalogue is
    built with the caller's column visibility (restricted columns and joins
    on them never appear);
  * any failure — no model, timeout, unparseable reply, more protected tables
    than slots — leaves the fused order exactly as it was, and leaves the
    session usable: rerank_tables savepoints each of its own metadata reads.

Metadata only, like every module of this package: the catalogue is read from
m3_table_embeddings / column_annotations / table_relationships; nothing here
touches the target datasource.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query import table_reranker
from app.modules.nl_query.schema_exploration.access import AccessScope
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig

logger = logging.getLogger(__name__)

# The re-ranker's own window: it reorders the head of the candidate list
# into this many slots (the chat pipeline's context size). Everything after
# the window keeps its fused order.
_WINDOW = 12

RerankFn = Callable[..., Awaitable[tuple[list[str], dict]]]


@dataclass
class Selection:
    # Every candidate, re-ordered: the tables the model named (after any
    # protected exact mentions), then the rest in their original order.
    ordered: list[str]
    # Tables the model named, in its order, restricted to the candidates.
    picked: list[str] = field(default_factory=list)
    # rerank_tables diagnostics (used / reason / promoted ...), for the log.
    diagnostics: dict[str, Any] = field(default_factory=dict)


async def select_tables(
    question: str,
    candidates: Iterable[str],
    *,
    protected: Iterable[str],
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    scope: AccessScope,
    cfg: SchemaExplorationConfig,
    db: AsyncSession,
    rerank_fn: Optional[RerankFn] = None,
) -> Selection:
    """
    Re-order `candidates` so the tables the question needs come first.

    `question` is what the model is asked about — the current question, plus
    the earlier one on a follow-up turn (the same text retrieval searched).
    Never raises; when the step is off or fails, `ordered` IS `candidates`.
    """
    candidates = list(dict.fromkeys(t for t in candidates if t))
    if not cfg.rerank_enabled or len(candidates) <= _WINDOW:
        # Nothing to choose: every candidate already fits the window.
        return Selection(ordered=candidates, diagnostics={"used": False, "reason":
                         "disabled" if not cfg.rerank_enabled else "no candidates below the cut"})
    rerank = rerank_fn or table_reranker.rerank_tables
    depth = max(_WINDOW, min(cfg.rerank_candidates, len(candidates)))
    try:
        window, diag = await asyncio.wait_for(rerank(
            datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id,
            question=question, fused=candidates[:depth], top_k=_WINDOW, db=db,
            protected_tables=list(protected), allowed_tables=scope.allowed_tables,
            clearance=scope.clearance, candidate_depth=depth, fill_budget=True,
            enabled=True, purpose=cfg.rerank_purpose,
        ), timeout=cfg.rerank_timeout_seconds)
    except Exception as exc:
        # rerank_tables already fails open for model errors; this catches the
        # one it raises on purpose (more protected tables than slots), the
        # deadline above and anything unexpected, so selection can never cost
        # the answer.
        logger.warning("Schema exploration: table selection skipped (%s).", type(exc).__name__)
        return Selection(ordered=candidates, diagnostics={"used": False, "reason": f"error: {type(exc).__name__}"})

    by_key = {t.upper(): t for t in candidates}
    # The window holds names in candidate casing; anything else is dropped.
    head = [by_key[t.upper()] for t in window if t and t.upper() in by_key]
    head = list(dict.fromkeys(head))
    ordered = head + [t for t in candidates if t not in set(head)]
    picked = [by_key[t.upper()] for t in diag.get("picked") or () if t and t.upper() in by_key]
    picked = list(dict.fromkeys(picked))
    if diag.get("used"):
        logger.info("Schema exploration: table selection picked %s (promoted %s) from %d candidates.",
                    picked, diag.get("promoted"), depth)
    else:
        logger.info("Schema exploration: table selection not applied (%s).", diag.get("reason"))
    return Selection(ordered=ordered, picked=picked, diagnostics=diag)
