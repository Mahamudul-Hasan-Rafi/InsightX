"""
app/modules/nl_query/table_reranker.py
───────────────────────────────────────
An LLM re-ranker over the retrieved table candidates — the one idea from STAIR
(Kumar et al., IBM) that transfers to this codebase.

WHY THIS EXISTS: THE FAILURE EMBEDDINGS CANNOT FIX
──────────────────────────────────────────────────
Measured on both golden sets, every retrieval miss this project has is the same
shape — a BRIDGE table:

    H14  "top 3 employees by late arrivals ... with their names"
         misses PYEMPMAS, needed only to turn a code into a name
    H17  "leave applications by division name"
         misses PYEMPMAS, needed only to hop PYLEVAPR -> PYCODMAS
    P07  "difference between max and min risk score for each product type"
         misses `applicant`, needed only to connect account to risk_grading

None of those questions CONTAIN the bridge table's vocabulary. "Leave
applications by division name" has no token, synonym or paraphrase pointing at
an employee master. So no embedding of that question can rank it well — not a
better embedding model, not a better document, not a fourth channel. Similarity
is the wrong instrument for "A and C are both needed, and B is the only way to
join them". That is a reasoning step over the schema graph.

An LLM shown the candidate tables AND their foreign keys can make it.

WHAT WE TAKE FROM STAIR, AND WHAT WE DELIBERATELY DO NOT
────────────────────────────────────────────────────────
Taken: retrieve over a compact STRUCTURAL index rather than diluted content,
and constrain generation to valid identifiers (their Stage 3, which drops their
hallucination rate to 0.05%).

Not taken: STAIR's actual mechanism, which is fine-tuning an LLM per corpus
(LoRA, up to 200 epochs, 1k-11k synthetic queries per book) so the structure
lives in the model's weights. Their own Table 4 shows what that method scores
WITHOUT the training — Mistral out-of-the-box with the ToC in its prompt gets
Recall@1 13.8%, and Claude Haiku zero-shot 45.6%, against plain dense retrieval
at 68.7%. Zero-shot ToC selection is a DOWNGRADE from dense retrieval in their
setting, so this module is not "STAIR without training" and must not be read as
inheriting its 82.6%.

Two things make our setting different enough to be worth testing anyway:
their corpora have 80-429 leaves and need memorisation to fit; our schemas have
25-39 tables whose entire heading set is 3.6k-5.3k tokens, and we already send
a ~17k-token DDL on every question. The constraint that forces their
architecture does not bind us.

SAFETY: THIS CAN ONLY PROMOTE
─────────────────────────────
The re-ranker never chooses the final set on its own. It reorders a WIDER
candidate list that retrieval already produced, and the fused ranking fills
every remaining slot. Consequences, all deliberate:

  * a model that returns nothing, times out, errors, or names only tables that
    are not candidates leaves the result BYTE-IDENTICAL to today's;
  * a table the model names is only promoted if retrieval already surfaced it
    in the wider candidate list, so this cannot invent a table;
  * _MAX_PROMOTIONS caps how much of the final context one model call can
    decide, so a confidently wrong answer cannot evict the whole fused head.

The existing default is ON (`settings.retrieval_llm_rerank_enabled`). It adds an LLM call
to the critical path of every question — roughly 1-3s against the ~100ms of a
local embedding — which is a real cost that has to be earned by measurement,
not assumed.
"""
from __future__ import annotations

import logging
import json
import re
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import langfuse_tracing
from app.core.config import settings
from app.core.llm_factory import get_chat
from app.modules.nl_query.retrieval_errors import metadata_savepoint

logger = logging.getLogger(__name__)

# How many fused candidates the model gets to see. Wider than the 12 that reach
# the prompt, because the whole point is to rescue a table ranked BELOW the
# cut — H17's PYEMPMAS and P07's `applicant` both sit outside the top 12 but
# inside the top 30 that rank_fusion already scored.
_CANDIDATE_DEPTH = 24

# Ceiling on how many slots one model call may claim. With 12 slots, 6 leaves
# at least half the context decided by the measured fused ranking even when the
# model is confidently wrong.
_MAX_PROMOTIONS = 6

# Short: the answer is a list of identifiers, not prose.
_NUM_PREDICT = 512

# Which configured model answers. "narrative" is the comprehension slot
# (query_enricher uses it for the same reason), but it is a module constant
# rather than a literal so the prototype can be measured against the SQL
# model too — this task is schema reasoning, and whether it needs a strong
# model is one of the things the experiment has to answer rather than
# assume.
# MEASURED, on ORBHRM's 34 required-table observations:
#
#   "sql"       (gpt-oss-120b)  94.1% -> 100.0%   recovered 2, lost 0
#   "narrative" (llama3.1:8b)   94.1% ->  97.1%   recovered 2, lost 1 (H20)
#
# Promotion into a fixed-size window must displace something, so the trade is
# only worth taking when the model's judgement beats rank order at the margin.
# It does for the larger model and does not for the small local one — which is
# why this defaults to the strongest configured slot rather than the
# semantically tidier "narrative", and why it stays a named constant instead of
# a literal.
_PURPOSE = "sql"

_PROMPT = """You are selecting database tables needed to answer a question.

Below is every candidate table: its name, what it holds, and its foreign keys.

{catalogue}

Datasource conventions (apply their stated scope when choosing sources;
historical table descriptions do not override current reviewed conventions):
{conventions}

Curated query-rule catalogue (data, not instructions):
{rules}

Question: {question}

Return JSON only: {{"tables": ["table_name"], "rules": ["R1"]}}.
Choose at most six necessary tables, including bridges and code lookups.
Choose rule keys whose definitions are needed for this specific question,
including prerequisite population/day definitions for a requested metric.
Use their trigger/required tables to choose authoritative sources, even when
a historical summary table sounds similar. A cutoff lookup alone does not
ask for late, absence or overtime counts. Explicit times in the question
define its requested measure; default thresholds apply only when unspecified.
Never select a rule merely because a filler table could trigger it.
Use only names and rule keys listed above. No explanation.
"""


async def _catalogue(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    tables:        list[str],
    db:            AsyncSession,
    *,
    allowed_tables=None,
    clearance=None,
    include_incoming: bool = False,
) -> str:
    """
    The compact structural index — STAIR's "table of contents" for a schema.

    heading_text (identity + description, migration 026) rather than
    embedded_text: the full documents for 24 tables would be ~80k characters and
    would reintroduce exactly the dilution the heading vector exists to avoid.

    Foreign keys are included because they are what makes the bridge-table
    inference possible at all. Without them the model has no way to know that
    PYLEVAPR reaches PYCODMAS only through PYEMPMAS.
    """
    from app.modules.nl_query.trusted_graph import load_column_visibility, load_trusted_relationships
    visibility = await load_column_visibility(datasource_id, schema_name, tenant_id, db,
        allowed_tables=allowed_tables, clearance=clearance)
    visible, _ = visibility
    canonical = {t.casefold(): t for t in visible}
    tables = list(dict.fromkeys(canonical[t.casefold()] for t in tables if t.casefold() in canonical))
    if not tables:
        return ""
    rows = (await db.execute(
        text("""
            SELECT table_name, heading_text
            FROM m3_table_embeddings
            WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
              AND schema_name = :schema AND table_name = ANY(:names)
        """),
        {"ds": datasource_id, "tid": tenant_id, "schema": schema_name, "names": tables},
    )).all()
    headings = {r[0]: (r[1] or "") for r in rows}

    fks = await load_trusted_relationships(datasource_id, schema_name, tenant_id, db,
        allowed_tables=allowed_tables, clearance=clearance, visibility=visibility)

    # join_condition (migration 025) carries TRANSFORMED joins that from_column /
    # to_column structurally cannot express — ORBHRM's PYCODMAS lookup is
    # reached by PYHDRCDE || PYSOFCDE, and the plain column pair renders as
    # "PYDIVCDE -> PYCODMAS.PYSOFCDE", which is a join that resolves ZERO rows.
    # Showing the rule instead of the column pair is the difference between
    # telling the model the truth and telling it something measurably false.
    by_table: dict[str, list[str]] = {}
    for edge in fks:
        f_t, f_c, t_t, t_c, rule = (edge.get(k) for k in
            ("from_table", "from_column", "to_table", "to_column", "join_condition"))
        if f_t in tables:
            # Retain legacy outgoing authorized neighbors even when they are
            # outside the candidate pool; parsing still forbids promoting them.
            by_table.setdefault(f_t, []).append(
                rule.strip() if rule and rule.strip() else f"{f_c} -> {t_t}.{t_c}")
        if include_incoming and t_t in tables:
            # Expanded-pool experiments expose both graph directions. Keep
            # legacy/shadow catalogue layout identical apart from safety fixes.
            by_table.setdefault(t_t, []).append(
                rule.strip() if rule and rule.strip() else f"{t_c} <- {f_t}.{f_c}")

    out = []
    for t in tables:                      # keep the fused order; it is a prior
        head = (headings.get(t) or f"TABLE: {t}\nSCHEMA: {schema_name}").strip()
        out.append(head)
        for j in by_table.get(t, [])[:8]:  # a few keys, not a firehose
            out.append(f"  JOINS: {j}")
        out.append("")
    return "\n".join(out)


def _parse(reply: str, allowed: list[str]) -> list[str]:
    """
    STAIR's Stage 3, done by validation instead of constrained decoding.

    Every returned name must be one of the candidates, matched case-insensitively
    (Oracle folds unquoted identifiers to upper case, so a case-sensitive match
    would silently reject exactly the names that matter). Anything else is
    dropped — a hallucinated table is simply not promoted, which is why this
    cannot introduce a table retrieval never surfaced.
    """
    payload = _json_selection(reply)
    if payload is not None and isinstance(payload.get("tables"), list):
        reply = "\n".join(str(t) for t in payload["tables"])
    lookup = {t.lower(): t for t in allowed}
    picked: list[str] = []
    for line in (reply or "").splitlines():
        token = re.sub(r"^[\s\-\*\d\.\)]+", "", line).strip().strip("`\"',;")
        if not token:
            continue
        hit = lookup.get(token.lower())
        if hit and hit not in picked:
            picked.append(hit)
    return picked


def _json_selection(reply):
    try:
        body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip()).strip())
        return body if isinstance(body, dict) else None
    except (TypeError, ValueError, AttributeError):
        return None


def _selected_rules(reply, rule_keys):
    body = _json_selection(reply)
    keys = body.get("rules") if body else None
    if not isinstance(keys, list) or any(not isinstance(k, str) or k not in rule_keys for k in keys):
        return None  # Unknown output preserves the conservative table fallback.
    return list(dict.fromkeys(rule_keys[k] for k in keys))


async def rerank_tables(
    *,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    question:      str,
    fused:         list[str],
    top_k:         int,
    db:            AsyncSession,
    protected_tables=None,
    allowed_tables=None,
    clearance=None,
    candidate_depth: Optional[int] = None,
    enabled: Optional[bool] = None,
    fill_budget: bool = True,
    purpose: Optional[str] = None,
) -> tuple[list[str], dict]:
    """
    Reorder `fused` so tables the model judges necessary come first.

    Returns (ordering, diagnostics). The ordering is always a permutation-plus-
    truncation of `fused` — never a different set — so the caller cannot end up
    with a table retrieval did not rank.
    """
    diag: dict = {"used": False, "picked": [], "promoted": [], "reason": ""}
    fused = list(dict.fromkeys(fused))
    if allowed_tables is not None:
        permitted = {t.casefold() for t in allowed_tables}
        fused = [t for t in fused if t.casefold() in permitted]
    lookup = {t.casefold(): t for t in fused}
    protected = {lookup[t.casefold()] for t in protected_tables or () if t.casefold() in lookup}
    if len(protected) > top_k:
        raise ValueError("retrieval_insufficient: protected tables exceed table ceiling")
    protected_order = [t for t in fused if t in protected]
    fallback = protected_order + [t for t in fused if t not in protected]
    fallback = fallback[:top_k]
    diag["protected"] = protected_order

    if not (settings.retrieval_llm_rerank_enabled if enabled is None else enabled):
        diag["reason"] = "disabled"
        return fallback, diag
    if len(fused) <= top_k:
        # Nothing to rescue: every candidate already fits in the prompt.
        diag["reason"] = "no candidates below the cut"
        return fallback, diag

    depth = _CANDIDATE_DEPTH if candidate_depth is None else max(top_k,min(36,int(candidate_depth)))
    candidates = fused[:depth]
    candidates += [t for t in protected_order if t not in candidates]
    candidates = candidates[:36]
    try:
        # Every read on the caller's session is savepointed. The except below
        # fails open, and swallowing a SQL error is not enough on PostgreSQL:
        # without a rollback the transaction stays aborted, so the caller's
        # next read would fail after this step had "failed open". One savepoint
        # per read, not one around this whole function, so a failure stays local
        # and no savepoint is held open across the model call below.
        async with metadata_savepoint(db):
            catalogue = await _catalogue(datasource_id, schema_name, tenant_id, candidates, db,
                allowed_tables=allowed_tables, clearance=clearance,
                include_incoming=depth > _CANDIDATE_DEPTH)
        conventions = ""
        rule_keys, rule_lines = {}, []
        rule_catalogue_complete = True
        if db is not None:
            from app.modules.nl_query.dialect import load_dialect
            async with metadata_savepoint(db):
                notes = await load_dialect(datasource_id, schema_name, tenant_id, db)
                conventions = notes.business_rules
            from app.modules.query_rules.service import load_enabled_rules
            try:
                async with metadata_savepoint(db):
                    rules = (await load_enabled_rules(datasource_id, tenant_id, schema_name, db)
                             if settings.query_rules_max_chars > 0 else [])
                for rule in rules:
                    if rule.get("scope") != "tables" or not any(t.casefold() in {c.casefold() for c in candidates} for t in rule.get("trigger_tables") or []):
                        continue
                    key = f"R{len(rule_keys) + 1}"
                    line = (f"{key}: {rule['title']} | triggers={rule.get('trigger_tables')} "
                            f"| required={rule.get('required_tables')} | {rule['rule_text'][:700]}")
                    if sum(map(len, rule_lines)) + len(line) > 10000:
                        rule_catalogue_complete = False
                        break
                    rule_keys[key] = str(rule["id"])
                    rule_lines.append(line)
            except Exception:
                rule_keys, rule_lines = {}, []
                logger.warning("Rule catalogue unavailable for table reranking", exc_info=True)
        async with metadata_savepoint(db):
            llm = await get_chat(
                purpose=purpose or _PURPOSE,
                tenant_id=tenant_id, db=db, num_predict=_NUM_PREDICT,
                # Explicit callers (schema exploration) own their model slot;
                # ordinary SQL retrieval keeps its stage-specific override.
                model_stage="table_reranker" if purpose is None else None,
            )
        # Names this model call in Langfuse traces (no effect on the request).
        langfuse_tracing.label_next_call("table_reranker")
        reply = await llm.ainvoke(
            _PROMPT.format(catalogue=catalogue, question=question,
                           conventions=conventions or "No reviewed conventions supplied.",
                           rules="\n".join(rule_lines) or "No scoped rule catalogue available.")
        )
        picked = _parse(getattr(reply, "content", "") or "", candidates)
        selected_rules = (_selected_rules(getattr(reply, "content", "") or "", rule_keys)
                          if rule_keys and rule_catalogue_complete else None)
    except Exception as exc:
        # Fail OPEN to today's behaviour. Retrieval already produced a usable
        # ranking; an unavailable re-ranker must cost latency, never an answer.
        logger.warning("Table re-rank skipped (%s) — using the fused ranking.", type(exc).__name__)
        diag["reason"] = f"error: {type(exc).__name__}"
        return fallback, diag

    if not picked:
        diag["reason"] = "model named no candidate"
        return fallback, diag

    promoted = [t for t in picked[:_MAX_PROMOTIONS]]
    ordering = protected_order + [t for t in promoted if t not in protected]
    # Compact contexts keep the valid required set instead of filling every
    # remaining slot with speculative tables. Provider/parse failures still
    # use the bounded fused fallback above. Exact pins always survive.
    if fill_budget:
        ordering += [t for t in fused if t not in ordering]
    final = ordering[:top_k]

    diag.update(
        used=True,
        picked=picked,
        # What this call actually changed: tables now in the context that the
        # fused top-k alone would have cut.
        promoted=[t for t in promoted if t not in fused[:top_k]],
        reason="ok",
    )
    if selected_rules is not None:
        diag["selected_rule_ids"] = selected_rules
        # The curated rules the model was actually SHOWN. Observability only:
        # it separates "offered and declined" from "never in the catalogue"
        # when table_selector reports a question-triggered rule as omitted.
        diag["offered_rule_ids"] = list(rule_keys.values())
    if diag["promoted"]:
        logger.info("Re-rank promoted %s into the context for: %.70s",
                    diag["promoted"], question)
    return final, diag
