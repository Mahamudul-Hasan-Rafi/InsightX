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

logger = logging.getLogger(__name__)
_CANDIDATE_POOL = 60
_TOP_K_EXAMPLES = 4


def _tables_in(sql: str, engine: str = "oracle") -> set[str]:
    """Physical sources only: exclude CTE aliases and EXTRACT's FROM operand.

    Invalid SQL raises, rather than masquerading as an empty allowed manifest.
    This is context hygiene; downstream safety remains authoritative.
    """
    if not sql.strip():
        return set()
    dialect = {"postgresql": "postgres", "mssql": "tsql"}.get(engine, engine)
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


async def fetch_few_shot_examples(
    datasource_id: str, schema_name: str, tenant_id: str, question: str,
    db: AsyncSession, selected_tables: list[str] | None = None,
    engine: str = "oracle",
) -> str:
    """Rank at most 60 rows per source; never widen the manifest for examples.

    Creation time cannot establish when feedback was reviewed or whether the
    SQL remains valid. Older records therefore carry provenance warnings, not
    automatic exclusion. Current instructions override these historical SQL
    patterns; no business correction or current approval is invented.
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
    golden = await db.execute(text("""
        SELECT question, example_sql AS executed_sql, created_at
        FROM nl_query_examples
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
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
    candidates, seen = [], set()
    terms = _topic_terms(question)
    question_key = " ".join((question or "").lower().split())
    for row in rows:
        key = " ".join((row.get("question") or "").lower().split())
        sql = (row.get("executed_sql") or "").strip()
        if not key or not sql or key in seen:
            continue
        try:
            tables = _tables_in(sql, engine)
        except ValueError:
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
        candidates.append(row)
    logger.info("Few-shot scope/topic: %d of %d examples eligible.", len(candidates), len(rows))
    if len(candidates) <= 1:
        return _format_examples(candidates, engine=engine)
    try:
        embedder = await get_embeddings(tenant_id=tenant_id, db=db)
        vectors = await embedder.aembed_documents([question] + [c["question"] for c in candidates])
        if len(vectors) != len(candidates) + 1:
            raise ValueError("Incomplete embedding response")
        scores = [_cosine_sim(vectors[0], vectors[i+1]) for i in range(len(candidates))]
    except Exception as exc:
        logger.warning("Few-shot embedding failed (%s); using scoped lexical fallback.", type(exc).__name__)
        scores = [len(terms & _topic_terms(c["question"])) / max(1, len(terms | _topic_terms(c["question"]))) for c in candidates]
    top = choose_examples(candidates, question, scores, limit=_TOP_K_EXAMPLES)
    return _format_examples(top, engine=engine)


def _cosine_sim(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError("Embedding dimensions differ")
    mag_a = math.sqrt(sum(x*x for x in a))
    mag_b = math.sqrt(sum(x*x for x in b))
    return sum(x*y for x,y in zip(a,b)) / (mag_a*mag_b) if mag_a and mag_b else 0.0


def _format_examples(examples: list[dict[str, Any]], *, engine: str = "oracle") -> str:
    if not examples:
        return ""
    lines = ["### Reference Examples (historically reviewed SQL; current datasource rules take precedence)",
             "Adapt the demonstrated query structure to the current question. Current datasource rules override historical filters and code mappings."]
    used = 0
    for index, example in enumerate(examples, 1):
        sql = clean_example_sql(example["executed_sql"], engine)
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
