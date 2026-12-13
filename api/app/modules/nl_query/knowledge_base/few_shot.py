"""Bounded reviewed examples, scoped to current tables, topics and rules era."""
from __future__ import annotations
from datetime import timezone
import logging
import math
import uuid
from typing import Any
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.llm_factory import get_embeddings
from .example_selection import choose_examples, clean_example_sql, structural_precedent
from .reviewed_feedback import example_exclusion

logger = logging.getLogger(__name__)
_CANDIDATE_POOL = 60
_TOP_K_EXAMPLES = 4

# ── Relevance gate (2026-10-30) ──────────────────────────────────────────────
# The topic filter below only needs ONE shared content word, and a lone
# eligible candidate used to be returned with no similarity check at all. So
# "Tell me about Mahamudul Hasan's educational status?" was shown a bonus-
# payment example because both questions say "status".
#
# An example is now dropped only when BOTH signals are weak:
#   * its question's embedding similarity is below _MIN_SIMILARITY, AND
#   * it shares no non-hub table with the tables THIS question selected.
# Either signal alone keeps it. That conjunction is deliberate: measured on the
# 77 held-out ORBHRM questions (dev 30, test 35, spare 12) against the 30
# curated examples, every floor applied on its own also removed examples that
# read a table the correct answer needs. The conjunction at 0.40 removed none
# of those (73 of 73 kept) while dropping 5 of 115 that read none of them.
# 0.40 was chosen on the dev split (0.45 already cost dev case H29 a relevant
# example) and confirmed on test. Replay: eval/README.md, "Few-shot relevance
# gate (2026-10-30)".
_MIN_SIMILARITY = 0.40
# A table read by at least half of the example pool cannot show that an
# example is about the same thing as the question (an employee master joins
# almost everything), so it never counts as table evidence. Below this pool
# size frequency means nothing and no table is treated as a hub.
_HUB_MIN_POOL = 6
_HUB_SHARE = 0.5


def _tables_in(sql: str, engine: str = "oracle") -> set[str]:
    """Physical sources only: exclude CTE aliases and EXTRACT's FROM operand.

    Invalid SQL raises, rather than masquerading as an empty allowed manifest.
    This is context hygiene; downstream safety remains authoritative.
    """
    if not sql.strip():
        return set()
    dialect = {"postgresql": "postgres", "mssql": "tsql", "delta_lakehouse": "spark"}.get(engine, engine)
    try:
        statements = sqlglot.parse(sql, read=dialect, error_level=sqlglot.ErrorLevel.RAISE)
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            raise ValueError("An example must contain one query")
        if any(isinstance(node, (exp.DML, exp.DDL, exp.Into)) for node in statements[0].walk()):
            raise ValueError("An example must be read-only")
        return {source.name.upper() for scope in traverse_scope(statements[0])
                for source in scope.sources.values() if isinstance(source, exp.Table)
                # Oracle's built-in one-row source is not a datasource grant.
                # A differently qualified table is still a physical source.
                and not (engine == "oracle" and source.name.upper() == "DUAL"
                         and (not source.db or source.db.upper() == "SYS"))}
    except sqlglot.errors.SqlglotError as exc:
        raise ValueError("Cannot establish example table scope") from exc


async def _active_rules_updated_at(db, params):
    """Identify SQL recorded before a dialect edit; never rewrite its meaning.

    An absent optional dialect table keeps legacy retrieval available. A
    savepoint prevents a failed freshness read from aborting the main session.
    """
    from app.modules.nl_query.dialect import _table_exists
    async with db.begin_nested():
        if not await _table_exists(db):
            return None
        result = await db.execute(text("""
            SELECT updated_at FROM datasource_dialects
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND UPPER(schema_name) = UPPER(:schema) AND is_active = TRUE
              AND (NULLIF(TRIM(syntax_notes), '') IS NOT NULL
                   OR NULLIF(TRIM(business_rules), '') IS NOT NULL)
        """), params)
        row = result.mappings().first()
    return row["updated_at"] if row else None


def _after_rules(created_at, cutoff):
    if cutoff is None:
        return True
    if created_at is None:
        return False
    def utc(value):
        # Legacy naive history timestamps represent UTC, like history writes.
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return utc(created_at) >= utc(cutoff)


def _hub_tables(table_sets: list[set[str]]) -> set[str]:
    """Tables read by at least _HUB_SHARE of the parsed example pool."""
    if len(table_sets) < _HUB_MIN_POOL:
        return set()
    counts: dict[str, int] = {}
    for tables in table_sets:
        for table in tables:
            counts[table] = counts.get(table, 0) + 1
    return {t for t, n in counts.items() if n >= _HUB_SHARE * len(table_sets)}


async def fetch_few_shot_examples(
    datasource_id: str, schema_name: str, tenant_id: str, question: str,
    db: AsyncSession, selected_tables: list[str] | None = None,
    engine: str = "oracle", anchor_tables: list[str] | None = None,
) -> str:
    """Rank at most 60 rows per source; never widen the manifest for examples.

    Creation time cannot establish when feedback was reviewed or whether the
    SQL remains valid. Older records therefore carry provenance warnings, not
    automatic exclusion. Current instructions override these historical SQL
    patterns; no business correction or current approval is invented.

    `anchor_tables` are the tables the QUESTION itself supports (state
    `rule_trigger_tables`: reranker picks, exact pins, grounded lookups — not
    retrieval filler). They feed the relevance gate above; when absent the
    whole manifest stands in, which can only keep more examples.
    """
    from .known_mistakes import _topic_terms
    if selected_tables == []:
        return ""
    params = {"ds_id": str(uuid.UUID(datasource_id)), "tid": tenant_id, "schema": schema_name}
    try:
        cutoff = await _active_rules_updated_at(db, params)
    except Exception as exc:
        logger.warning("Few-shot freshness unavailable (%s); examples omitted.", type(exc).__name__)
        return ""
    # While reviewed feedback is switched off, examples a curator created from
    # a thumbs-down are skipped (reviewed_feedback.py explains the predicate).
    golden = await db.execute(text(f"""
        SELECT question, example_sql AS executed_sql, created_at
        FROM nl_query_examples
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        {example_exclusion("ds_id")}
        ORDER BY created_at DESC, id DESC LIMIT :pool
    """), {**params, "pool": _CANDIDATE_POOL})
    history = await db.execute(text("""
        SELECT question, executed_sql, created_at
        FROM nl_query_history
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
          AND is_correct = TRUE AND executed_sql IS NOT NULL AND question IS NOT NULL
        ORDER BY created_at DESC, id DESC LIMIT :pool
    """), {**params, "pool": _CANDIDATE_POOL})
    rows = [{**dict(r), "_example_source": "curated example"} for r in golden.mappings().all()]
    rows += [{**dict(r), "_example_source": "positive user feedback"} for r in history.mappings().all()]
    for row in rows:
        row["_predates_rules"] = not _after_rules(row.get("created_at"), cutoff)
    logger.info("Few-shot provenance: %d candidates; %d recorded before rules update %s.",
                len(rows), sum(r["_predates_rules"] for r in rows), cutoff)
    allowed = {t.upper() for t in selected_tables} if selected_tables is not None else None
    # Parse every row once: the hub set is measured over the whole pool, not
    # only over the rows that survive the filters below.
    parsed: list[set[str] | None] = []
    for row in rows:
        try:
            parsed.append(_tables_in((row.get("executed_sql") or "").strip(), engine))
        except ValueError:
            parsed.append(None)
    hubs = _hub_tables([t for t in parsed if t])
    candidates, seen = [], set()
    terms = _topic_terms(question)
    question_key = " ".join((question or "").lower().split())
    for row, tables in zip(rows, parsed):
        key = " ".join((row.get("question") or "").lower().split())
        sql = (row.get("executed_sql") or "").strip()
        if not key or not sql or key in seen or tables is None:
            continue
        if not tables or (allowed is not None and not tables <= allowed):
            continue
        # Exact questions remain useful even when all their words are generic
        # (e.g. "How many employees?"). Generic overlap alone is insufficient.
        if key != question_key and not terms.intersection(_topic_terms(row["question"])) and not structural_precedent(question, row["question"]):
            continue
        # Deduplicate after eligibility so a rejected curated example cannot
        # hide a valid history version. Prefer curated when both are eligible.
        seen.add(key)
        candidates.append({**row, "_tables": tables, "_exact": key == question_key})
    logger.info("Few-shot scope/topic: %d of %d examples eligible.", len(candidates), len(rows))
    if not candidates:
        return ""

    # Relevance gate, part 1 (no I/O): which candidates share no non-hub table
    # with the question's own tables. Without any table information (a caller
    # passing neither manifest nor anchors) every candidate counts as having
    # evidence, i.e. the gate is off — never stricter than before.
    anchor_source = anchor_tables or selected_tables
    anchors = ({t.upper() for t in anchor_source} - hubs) if anchor_source else None
    weak = [anchors is not None and not c["_exact"] and not ((c["_tables"] - hubs) & anchors)
            for c in candidates]

    # Similarities are needed to rank two or more candidates (as before) and,
    # new, to judge any table-weak candidate — including a lone one, which used
    # to be returned unchecked.
    scores: list[float] | None = None
    if len(candidates) >= 2 or any(weak):
        try:
            embedder = await get_embeddings(tenant_id=tenant_id, db=db)
            vectors = await embedder.aembed_documents([question] + [c["question"] for c in candidates])
            if len(vectors) != len(candidates) + 1:
                raise ValueError("Incomplete embedding response")
            scores = [_cosine_sim(vectors[0], vectors[i+1]) for i in range(len(candidates))]
        except Exception as exc:
            # Fail open to the pre-gate behaviour: lexical ranking, no floor
            # (a lexical score is not on the embedding scale the floor assumes).
            logger.warning("Few-shot embedding failed (%s); using scoped lexical fallback.", type(exc).__name__)
            lexical = [len(terms & _topic_terms(c["question"])) / max(1, len(terms | _topic_terms(c["question"])))
                       for c in candidates]
            weak = [False] * len(candidates)
            scores = lexical

    # Relevance gate, part 2: drop only when BOTH signals are weak.
    if scores is not None and any(weak):
        kept = [(c, s) for c, s, w in zip(candidates, scores, weak) if not (w and s < _MIN_SIMILARITY)]
        if len(kept) < len(candidates):
            logger.info("Few-shot relevance gate: dropped %d of %d (similarity < %.2f, no shared non-hub table).",
                        len(candidates) - len(kept), len(candidates), _MIN_SIMILARITY)
        candidates = [c for c, _ in kept]
        scores = [s for _, s in kept]
    if len(candidates) <= 1:
        return _format_examples(candidates, engine=engine, schema_name=schema_name)
    top = choose_examples(candidates, question, scores, limit=_TOP_K_EXAMPLES)
    return _format_examples(top, engine=engine, schema_name=schema_name)


def _cosine_sim(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError("Embedding dimensions differ")
    mag_a = math.sqrt(sum(x*x for x in a))
    mag_b = math.sqrt(sum(x*x for x in b))
    return sum(x*y for x,y in zip(a,b)) / (mag_a*mag_b) if mag_a and mag_b else 0.0


def _format_examples(examples: list[dict[str, Any]], *, engine: str = "oracle",
                     schema_name: str | None = None) -> str:
    if not examples:
        return ""
    lines = ["### Reference Examples (historically reviewed SQL; current datasource rules take precedence)",
             "Adapt the demonstrated query structure to the current question. Current datasource rules override historical filters and code mappings."]
    used = 0
    for index, example in enumerate(examples, 1):
        sql = clean_example_sql(example["executed_sql"], engine, schema_name=schema_name)
        if used + len(sql) > 12000:
            continue  # Omit whole examples, never a cut-off SQL statement.
        used += len(sql)
        lines.append(f"Example {index}")
        lines.append(f"-- Question: {example['question'].strip()}")
        if example.get("_example_source"):
            lines.append(f"-- Evidence: {example['_example_source']}; not proof of current business-rule approval.")
        if example.get("_predates_rules"):
            lines.append("-- Provenance: SQL record predates the current datasource rules; review time is unknown. Current rules override this historical example.")
        lines.extend(["SQL:", sql, ""])
    return "\n".join(lines)
