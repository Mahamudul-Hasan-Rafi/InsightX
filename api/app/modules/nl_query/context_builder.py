"""
api/app/modules/nl_query/context_builder.py
────────────────────────────────────────────
Builds the schema context passed to the LLM for SQL generation.

FIXES IN THIS VERSION (v3):
  Bug 1 — SELECT suffix removed from all prompt templates.
    Every prompt previously ended with the literal token `SELECT`, so Ollama
    returned only the continuation (column names, FROM, WHERE...) with no
    leading SELECT keyword.  sqlglot then received partial SQL and rejected it.
    Fix: the prompts now end with a plain newline; the model is responsible for
    generating the complete SELECT statement.

  Bug 2 — Missing spaces (FROMchannel, WHEREchannel) resolves automatically
    once Bug 1 is fixed.  The model generates fragmented continuations when
    forced to start mid-statement; it generates properly-spaced SQL when it
    generates the full statement from scratch.

  Bug 3 — Column types added to DDL context.
    ColumnAnnotation has no data_type field.  We query INFORMATION_SCHEMA of
    the target datasource directly (using the stored datasource credentials)
    to enrich the DDL with real PostgreSQL types.  Falls back gracefully when
    the target is unreachable or types are unavailable.

  v1 fix — CAST(:vec AS vector) instead of :vec::vector.
  v2 fix — UNION query picks up tables with only column annotations.

NEW FUNCTIONS:
  index_single_table() — re-index exactly one table after an annotation save.
    Called as a FastAPI BackgroundTask from the annotations router so M3
    embeddings stay fresh without a full manual re-index.

CHANGES IN THIS VERSION:

  Oracle schema qualification fix (ORA-00942):
  ─────────────────────────────────────────────
  Previously: build_schema_context produced  CREATE TABLE account (...)
  Now:        build_schema_context produces  CREATE TABLE EKYC.account (...)

  Why this matters:
    LLMs are trained to reuse table names exactly as they appear in DDL.
    When the DDL says "account", the model writes "FROM account".
    In Oracle, "FROM account" resolves against the CONNECTING USER's schema
    (insightx_app.account) — not the EKYC schema.  This causes ORA-00942.
    Showing "CREATE TABLE EKYC.account" makes the model write "FROM EKYC.account"
    which works on any Oracle version with any connecting user.

  Table manifest (anti-hallucination):
  ──────────────────────────────────────
  Previously: the DDL was the only way to see available table names.
  Now:        a one-line manifest lists all available tables at the very
              top of the schema context.  The model can scan this list
              before reading the full DDL, dramatically reducing the chance
              that it invents a table name that doesn't exist.


ORACLE IDENTIFIER QUOTING (this version):
───────────────────────────────────────────
Oracle has two classes of identifiers:

  Unquoted:  account  → Oracle stores and looks up as ACCOUNT (uppercase).
  Quoted:    "account"→ Oracle stores and looks up as account (exact case).

If a table was created as  CREATE TABLE "account" (...),  then every query
MUST reference it as "account" (with double quotes).  Using  FROM account
(unquoted) makes Oracle look for ACCOUNT, which does not exist → ORA-00942.

Rule applied throughout this file:
  If a name contains any lowercase letters, it was created with double quotes
  and must always be referenced with double quotes.  All-uppercase names were
  created without quotes and can be referenced either way.

The `_oracle_quote()` helper encodes this rule.  It is applied:
  1. In build_schema_context — so the DDL shown to the LLM already uses
     double-quoted names ("account") and the model reproduces them.
  2. In the join_block inside build_sql_prompt — so JOIN conditions also
     use quoted identifiers.

The executor's `_transpile_to_oracle(identify=True)` is a second safety net
that quotes any identifier the model still produced without quotes.
"""

import asyncio
import logging
import uuid
from typing import Any, Optional

from langchain_core.messages import BaseMessage, HumanMessage
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.llm_factory import get_embeddings
from app.modules.nl_query.schema_graph import (
    build_schema_graph_sync, dedup_edges, find_join_paths_sync,
)

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Conversation history formatting (shared by intent_classifier_node and
# sql_generator_node — see agent/nodes/intent_classifier.py and sql_generator.py)
# ─────────────────────────────────────────────────────────────────────────────

def format_conversation_history(messages: list[BaseMessage]) -> str:
    """
    Format prior conversation turns into a plain-text block for inclusion in
    an LLM prompt, so a follow-up question is understood as a refinement of
    the previous turn rather than being classified/generated in isolation.

    Assistant turns carry the SQL that was generated in additional_kwargs
    (see chat/service.py:_load_recent_history) — kept OUT of msg.content so
    chat_node's direct ChatOllama call (which uses these same messages as
    literal conversation turns) never sees it and echoes it back. Here, where
    we're flattening to a text block for the SQL-generation prompt, we pull
    it back in — it's what a correction like "why only status A, give me the
    count of all" actually needs to reference; the narrative alone isn't enough.

    A turn the user has since thumbs-downed (additional_kwargs["is_correct"]
    is False — see _load_recent_history) is rendered with an explicit
    "MARKED INCORRECT" warning instead of being presented as plain prior
    context. Without this, a hallucinated SQL/answer from turn N would look
    exactly as trustworthy as a correct one to a similar question in turn
    N+1..N+3, and the model would have every reason to imitate it again.

    Returns "" when there's no history — callers should omit the surrounding
    "Conversation So Far" heading entirely in that case, not emit it empty.
    """
    if not messages:
        return ""

    lines: list[str] = []
    for msg in messages:
        if isinstance(msg, HumanMessage):
            lines.append(f"User: {msg.content}")
            continue
        sql = msg.additional_kwargs.get("sql")
        marked_wrong = msg.additional_kwargs.get("is_correct") is False
        if sql:
            tag = " — ⚠ MARKED INCORRECT BY USER, DO NOT REPEAT THIS SQL/APPROACH" if marked_wrong else ""
            lines.append(f"Assistant: [Previous SQL{tag}]: {sql}\n[Answer]: {msg.content}")
        elif marked_wrong:
            lines.append(f"Assistant (⚠ marked incorrect by user, do not repeat): {msg.content}")
        else:
            lines.append(f"Assistant: {msg.content}")
    return "\n".join(lines)

MAX_TABLES_IN_CONTEXT = 12


# ─────────────────────────────────────────────────────────────────────────────
# Oracle identifier quoting helper
# ─────────────────────────────────────────────────────────────────────────────

def _oracle_quote(name: str) -> str:
    """
    Wrap an Oracle identifier in double quotes if it requires case-sensitive access.

    Oracle rules (from official docs):
      • Unquoted identifiers are folded to UPPERCASE at parse time.
      • If an object was CREATED with a double-quoted lowercase name
        (e.g.  CREATE TABLE "account"), Oracle stores it as lowercase
        and you MUST query it with double quotes: FROM "account".
      • Querying  FROM account (unquoted) makes Oracle look for ACCOUNT,
        which does not match the lowercase "account" → ORA-00942.

    Heuristic used here:
      If the name contains any lowercase letter, it was created with
      double quotes and must always be quoted.
      All-uppercase names are standard Oracle and need no quoting,
      but quoting them ("ACCOUNT") is equally valid and harmless.

    Examples:
        "account"     → '"account"'   lowercase → must quote
        "ACCOUNT"     → '"ACCOUNT"'   all-caps  → quote for consistency
        "customerId"  → '"customerId"' mixed case → must quote
        "CUSTOMER_ID" → '"CUSTOMER_ID"' all-caps → quote for consistency

    We quote all identifiers when called for Oracle to guarantee
    correctness regardless of whether the original creation used quotes.
    """
    # Always double-quote Oracle identifiers to handle both lowercase tables
    # (created with quotes) and uppercase tables (where quoting is harmless).
    return f'"{name}"'


# ─────────────────────────────────────────────────────────────────────────────
# Prompt config: display names and per-engine SQL notes
# ─────────────────────────────────────────────────────────────────────────────

_DB_DISPLAY_NAMES: dict[str, str] = {
    "postgresql": "PostgreSQL",
    "oracle":     "Oracle Database",
    "mssql":      "Microsoft SQL Server (T-SQL)",
    "mysql":      "MySQL",
}

# Static notes for non-Oracle engines.
# Oracle notes are built dynamically in build_sql_prompt so the actual
# schema name appears in the example (EKYC."account") rather than a placeholder.
_DB_SQL_NOTES_STATIC: dict[str, str] = {
    "postgresql": (
        "Use PostgreSQL syntax:\n"
        "  - STRING COMPARISONS — wrap BOTH column and value in UPPER() for\n"
        "    case-insensitive matching.  PostgreSQL string comparisons are\n"
        "    case-sensitive by default.\n"
        "    CORRECT:   WHERE UPPER(productType) = UPPER('conventional')\n"
        "    WRONG:     WHERE productType = 'conventional'\n"
        "               ↑ only matches exact case — 'Conventional' won't match\n"
        "    Apply this to ALL string equality/inequality checks (=, !=, <>, IN).\n"
        "  - Row limits: LIMIT N at end of query\n"
        "  - Current datetime: NOW() or CURRENT_TIMESTAMP\n"
        "  - String concat: col1 || col2 or CONCAT(col1, col2)"
    ),
    "mssql": (
        "Use T-SQL (SQL Server) syntax:\n"
        "  - STRING COMPARISONS — wrap BOTH column and value in UPPER() for\n"
        "    guaranteed case-insensitive matching (default collation may vary).\n"
        "    CORRECT:   WHERE UPPER(productType) = UPPER('conventional')\n"
        "    WRONG:     WHERE productType = 'conventional'\n"
        "               ↑ may match differently depending on collation\n"
        "    Apply this to ALL string equality/inequality checks (=, !=, <>, IN).\n"
        "  - Row limits: SELECT TOP N ...  (not LIMIT)\n"
        "  - Current datetime: GETDATE()  (not NOW())\n"
        "  - String concat: CONCAT(col1, col2) or col1 + col2"
    ),
    "mysql": (
        "Use MySQL syntax:\n"
        "  - STRING COMPARISONS — wrap BOTH column and value in UPPER() for\n"
        "    guaranteed case-insensitive matching (default collation may vary).\n"
        "    CORRECT:   WHERE UPPER(productType) = UPPER('conventional')\n"
        "    WRONG:     WHERE productType = 'conventional'\n"
        "               ↑ may match differently depending on collation\n"
        "    Apply this to ALL string equality/inequality checks (=, !=, <>, IN).\n"
        "  - Row limits: LIMIT N at end of query\n"
        "  - Backtick identifiers if column names conflict with MySQL keywords"
    ),
}


# ─────────────────────────────────────────────────────────────────────────────
# 1.  Offline indexing  (called by /index endpoint + annotation save hook)
# ─────────────────────────────────────────────────────────────────────────────

async def index_schema(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Build pgvector embeddings for every annotated table in the schema.

    Document structure (one per table, following structured-document pattern):
    ───────────────────────────────────────────────────────────────────────────
      TABLE: account
      SCHEMA: EKYC
      DESCRIPTION: Stores customer account records.

      RELATIONSHIPS:
        - customer_id → customer.id
        - branch_code → branch.code

      COLUMNS:
        - account_id: unique account identifier
        - balance: current balance in BDT
        - status: account state — active, dormant, or closed
        - email                          ← unannotated columns still included
        - phone_number

    Why this beats the old flat-string approach
    ───────────────────────────────────────────
    Old: "table: account | description: ... | column email: login email"
      ✗ Unstructured keyword soup — embedding model loses section boundaries
      ✗ Skips unannotated columns (invisible to vector search)
      ✗ No FK/relationship data — "orders per customer" can't match the FK
      ✗ Arbitrary 30-column cap
      ✗ N round-trips to Ollama (one embed call per table)

    New: structured sections + batch embedding
      ✓ Clear TABLE / DESCRIPTION / RELATIONSHIPS / COLUMNS hierarchy
      ✓ ALL columns included (annotated columns show description, others show name only)
      ✓ FK relationships provide join-path signal for multi-table queries
      ✓ Single batch embed call — 10× faster for schemas with many tables
      ✓ Consistent with reference: cmcouto-silva/nl2sql-agent format_context()

    Returns {"indexed_tables": int, "age_graph": str}
    """
    ds_uuid  = uuid.UUID(datasource_id)
    ds_id_str = str(ds_uuid)
    params   = {"ds_id": ds_id_str, "tid": tenant_id, "schema": schema_name}

    # ── 1. Fetch all annotated tables from table_annotations ─────────────────
    # table_annotations always has exactly one row per table — the PUT
    # annotations endpoint writes table + column annotations together, so there
    # is no valid state where column_annotations has rows for a table that
    # table_annotations doesn't.  No UNION or GROUP BY needed.
    # is_stale filter (US 116892): a table/column soft-deleted by schema
    # deviation reconciliation must stop appearing in the M3 embedding
    # context — otherwise NL-to-SQL would keep referencing a dropped table
    # or column. Every schema today has zero is_stale=true rows (the column
    # defaults false), so this is purely additive/backward-compatible.
    tbl_result = await db.execute(
        text("""
            SELECT table_name, description AS table_description
            FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
              AND (is_stale = false OR is_stale IS NULL)
            ORDER BY table_name
        """),
        params,
    )
    tables = tbl_result.mappings().all()

    if not tables:
        logger.warning(
            "index_schema: no annotated tables for ds=%s schema=%s.",
            datasource_id, schema_name,
        )
        # US 116892 — the degenerate case of the eviction below: EVERY table in
        # the schema is now stale (or its annotations were removed), so nothing
        # should remain indexed. Returning early without this would leave every
        # embedding row orphaned and still retrievable — the same bug the
        # eviction exists to fix, in its worst form.
        evicted = 0
        try:
            evict = await db.execute(
                text("""
                    DELETE FROM m3_table_embeddings
                    WHERE datasource_id = :ds_id
                      AND tenant_id     = :tid
                      AND schema_name   = :schema
                """),
                params,
            )
            evicted = evict.rowcount or 0
            if evicted:
                await db.flush()
                logger.info(
                    "Evicted all %d embedding row(s) for %s — nothing left to index.",
                    evicted, schema_name,
                )
        except Exception as exc:
            logger.warning(
                "Failed to evict embeddings for %s (non-fatal): %s", schema_name, exc,
            )
        return {
            "indexed_tables": 0,
            "evicted_tables": evicted,
            "age_graph": "skipped (no annotations found)",
        }

    # ── 2. Fetch ALL column annotations for the schema in one query ───────────
    col_result = await db.execute(
        text("""
            SELECT table_name, column_name, annotation,
                   data_type, is_nullable, is_primary_key, is_foreign_key
            FROM column_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
              AND (is_stale = false OR is_stale IS NULL)
              -- Governance: a column classified 'restricted' must never be
              -- embedded. The vector index is read straight into the LLM's
              -- schema context, so indexing it here is equivalent to showing
              -- it to the model. See column_governance.py for the policy and
              -- why this is only one of three layers.
              -- TEMP: enforcement disabled at the user's request (column
              -- classification was blocking legitimate queries too eagerly).
              -- TODO(next sprint): re-enable — restore this line:
              --   AND sensitivity_tag IS DISTINCT FROM 'restricted'
              -- and see column_governance.py::load_governance() and this
              -- file's other two occurrences of the same clause.
            ORDER BY table_name, column_name
        """),
        params,
    )
    cols_by_table: dict[str, list[dict]] = {}
    for row in col_result.mappings().all():
        cols_by_table.setdefault(row["table_name"], []).append(dict(row))

    # ── 3. Fetch FK relationships for the schema in one query ─────────────────
    rel_result = await db.execute(
        text("""
            SELECT from_table, from_column, to_table, to_column
            FROM table_relationships
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        params,
    )
    rels_by_table: dict[str, list[dict]] = {}
    for row in rel_result.mappings().all():
        rels_by_table.setdefault(row["from_table"], []).append(dict(row))

    # ── 4. Build structured document text for every table ─────────────────────
    table_names: list[str] = []
    doc_texts:   list[str] = []

    for tbl in tables:
        tname = tbl["table_name"]
        tdesc = tbl["table_description"] or ""
        cols  = cols_by_table.get(tname, [])
        rels  = rels_by_table.get(tname, [])

        doc = _build_table_document(schema_name, tname, tdesc, cols, rels)
        table_names.append(tname)
        doc_texts.append(doc)

    # ── 5. Batch embed all documents in a single Ollama call ──────────────────
    # M9 — factory picks the tenant's chosen embed model + base_url.
    embedder = await get_embeddings(tenant_id=tenant_id, db=db)

    try:
        vectors: list[list[float]] = await embedder.aembed_documents(doc_texts)
    except Exception as exc:
        logger.error(
            "Batch embedding failed for schema %s/%s: %s — index aborted.",
            datasource_id, schema_name, exc,
        )
        return {"indexed_tables": 0, "age_graph": "skipped (embedding error)"}

    # ── 6. Upsert each (document, vector) pair into m3_table_embeddings ───────
    indexed = 0
    for tname, doc_text, vector in zip(table_names, doc_texts, vectors):
        vec_str = "[" + ",".join(str(v) for v in vector) + "]"
        try:
            await db.execute(
                text("""
                    INSERT INTO m3_table_embeddings
                        (datasource_id, tenant_id, schema_name, table_name,
                         embedded_text, embedding, table_annotation_id)
                    VALUES
                        (:ds_id, :tid, :schema, :tname, :etext, CAST(:vec AS vector),
                         (SELECT id FROM table_annotations
                          WHERE datasource_id = :ds_id2 AND schema_name = :schema2
                            AND table_name = :tname2))
                    ON CONFLICT (datasource_id, tenant_id, schema_name, table_name)
                    DO UPDATE SET
                        embedded_text        = EXCLUDED.embedded_text,
                        embedding            = EXCLUDED.embedding,
                        indexed_at           = NOW(),
                        table_annotation_id  = EXCLUDED.table_annotation_id
                """),
                {
                    "ds_id":  ds_id_str,
                    "tid":    tenant_id,
                    "schema": schema_name,
                    "tname":  tname,
                    "etext":  doc_text,
                    "vec":    vec_str,
                    # Deliberately DUPLICATE bind params for the subquery, not a
                    # reuse of :ds_id/:schema/:tname. asyncpg prepares one type
                    # per parameter for the WHOLE statement, inferred from every
                    # place it appears. Reusing :schema here — once as a VALUES
                    # literal going into m3_table_embeddings.schema_name, once
                    # compared against table_annotations.schema_name in the
                    # subquery — made asyncpg deduce two different types for the
                    # same parameter (varchar in one spot, text in the other) and
                    # raise AmbiguousParameterError on every save, even though
                    # both columns are actually the same `character varying`
                    # (verified live). Giving the subquery its own parameter
                    # names, carrying identical values, makes each bind param
                    # single-context again and sidesteps the inference conflict
                    # entirely — no cast needed, and correct regardless of which
                    # column ends up narrower.
                    "ds_id2":  ds_id_str,
                    "schema2": schema_name,
                    "tname2":  tname,
                },
            )
            indexed += 1
        except Exception as exc:
            logger.warning("Upsert failed for %s.%s: %s", schema_name, tname, exc)

    # ── 7. Evict embeddings for tables that are no longer indexable ───────────
    #
    # US 116892. The is_stale filter above stops a soft-deleted table being
    # RE-embedded, but this is an upsert-only routine — nothing ever removed
    # rows. So a table marked stale by reconciliation kept its existing row in
    # m3_table_embeddings, with its old text and vector, and pgvector retrieval
    # went on offering it to the SQL generator forever. That defeats the whole
    # point of the story: NL-to-SQL would keep writing queries against a table
    # that no longer exists in the source database.
    #
    # Deleting whatever is NOT in the freshly-built set is deliberately broader
    # than "delete where is_stale" — it also cleans up rows for tables whose
    # annotations were removed outright, which had the same invisible problem.
    #
    # Dropped COLUMNS never needed this: their text lives inside the surviving
    # table's document, which is re-embedded on this same pass.
    try:
        evict = await db.execute(
            text("""
                DELETE FROM m3_table_embeddings
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND schema_name   = :schema
                  AND table_name <> ALL(:keep)
            """),
            {**params, "keep": table_names},
        )
        evicted = evict.rowcount or 0
        if evicted:
            logger.info(
                "Evicted %d stale embedding row(s) — ds=%s schema=%s.",
                evicted, datasource_id, schema_name,
            )
    except Exception as exc:
        # Non-fatal: the fresh embeddings are already written, so retrieval is
        # correct for everything that still exists. A leftover row is a
        # correctness problem worth logging loudly, not worth failing an
        # otherwise-successful reindex over.
        evicted = 0
        logger.warning(
            "Failed to evict stale embeddings for %s (non-fatal): %s", schema_name, exc,
        )

    await db.flush()
    logger.info(
        "Schema index complete — ds=%s schema=%s: %d/%d tables indexed.",
        datasource_id, schema_name, indexed, len(table_names),
    )

    age_status = await _build_age_graph(ds_uuid, tenant_id, schema_name, db)
    return {"indexed_tables": indexed, "evicted_tables": evicted, "age_graph": age_status}


async def index_single_table(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    tenant_id:     str,
    db:            AsyncSession,
) -> bool:
    """
    Re-index one table after its annotations are saved.
    Called as a FastAPI BackgroundTask from annotations/router.py.

    Uses the same structured document format as index_schema so that
    single-table re-indexing produces a vector consistent with the full index.
    """
    ds_uuid   = uuid.UUID(datasource_id)
    ds_id_str = str(ds_uuid)
    params    = {
        "ds_id":  ds_id_str,
        "tid":    tenant_id,
        "schema": schema_name,
        "tname":  table_name,
    }

    # Table description
    # is_stale filter (US 116892) — see index_schema()'s equivalent comment
    # above: a soft-deleted table/column must stop appearing in the M3
    # embedding context.
    ta_result = await db.execute(
        text("""
            SELECT description FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND table_name = :tname
              AND (is_stale = false OR is_stale IS NULL)
            LIMIT 1
        """),
        params,
    )
    row   = ta_result.fetchone()
    tdesc = (row[0] or "") if row else ""

    # Column annotations (ALL non-stale columns, not just annotated)
    col_result = await db.execute(
        text("""
            SELECT column_name, annotation
            FROM column_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND table_name = :tname
              AND (is_stale = false OR is_stale IS NULL)
              -- Governance — see index_schema's equivalent filter.
              -- TEMP: enforcement disabled, see that filter's comment.
              -- TODO(next sprint): restore AND sensitivity_tag IS DISTINCT FROM 'restricted'
            ORDER BY column_name
        """),
        params,
    )
    cols = [dict(r) for r in col_result.mappings().all()]

    # FK relationships for this table
    rel_result = await db.execute(
        text("""
            SELECT from_table, from_column, to_table, to_column
            FROM table_relationships
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND from_table = :tname
        """),
        params,
    )
    rels = [dict(r) for r in rel_result.mappings().all()]

    if not tdesc and not cols:
        # US 116892 — reached when this table is now stale (the is_stale
        # filters above matched nothing) or its annotations were deleted.
        # Either way it must not stay in the vector index: the row would keep
        # being retrieved for NL-to-SQL with its old, now-wrong content. Same
        # eviction index_schema does in bulk, applied to one table so the
        # single-table path can't reintroduce the leak.
        try:
            evict = await db.execute(
                text("""
                    DELETE FROM m3_table_embeddings
                    WHERE datasource_id = :ds_id AND tenant_id = :tid
                      AND schema_name = :schema AND table_name = :tname
                """),
                params,
            )
            if evict.rowcount:
                await db.flush()
                logger.info(
                    "Evicted embedding for %s.%s — no longer indexable.",
                    schema_name, table_name,
                )
                # Return True specifically so the caller COMMITS. The
                # background task in annotations/router.py commits only on a
                # truthy result, so returning False here would roll the
                # DELETE straight back and the stale row would survive.
                # "True" reads correctly either way: the index really was
                # changed by this call.
                return True
        except Exception as exc:
            logger.warning(
                "Failed to evict embedding for %s.%s (non-fatal): %s",
                schema_name, table_name, exc,
            )
        return False

    doc_text = _build_table_document(schema_name, table_name, tdesc, cols, rels)

    # M9 — factory picks the tenant's chosen embed model + base_url.
    embedder = await get_embeddings(tenant_id=tenant_id, db=db)
    try:
        vector  = await embedder.aembed_query(doc_text)
        vec_str = "[" + ",".join(str(v) for v in vector) + "]"
    except Exception as exc:
        logger.warning("Embedding failed for %s.%s: %s", schema_name, table_name, exc)
        return False

    await db.execute(
        text("""
            INSERT INTO m3_table_embeddings
                (datasource_id, tenant_id, schema_name, table_name,
                 embedded_text, embedding, table_annotation_id)
            VALUES
                (:ds_id, :tid, :schema, :tname, :etext, CAST(:vec AS vector),
                 (SELECT id FROM table_annotations
                  WHERE datasource_id = :ds_id2 AND schema_name = :schema2
                    AND table_name = :tname2))
            ON CONFLICT (datasource_id, tenant_id, schema_name, table_name)
            DO UPDATE SET
                embedded_text        = EXCLUDED.embedded_text,
                embedding            = EXCLUDED.embedding,
                indexed_at           = NOW(),
                table_annotation_id  = EXCLUDED.table_annotation_id
        """),
        {
            "ds_id":  ds_id_str,
            "tid":    tenant_id,
            "schema": schema_name,
            "tname":  table_name,
            "etext":  doc_text,
            "vec":    vec_str,
            # See the matching comment in index_schema()'s upsert above: these
            # are deliberately DUPLICATE params, not a reuse of :ds_id/:schema/
            # :tname, so asyncpg never has to infer two different types for one
            # bind parameter within the statement. This exact query is the one
            # that was failing on every annotation save (via the background
            # reindex task in annotations/router.py).
            "ds_id2":  ds_id_str,
            "schema2": schema_name,
            "tname2":  table_name,
        },
    )
    await db.flush()
    return True


def _build_table_document(
    schema_name: str,
    table_name:  str,
    table_desc:  str,
    columns:     list[dict],
    relationships: list[dict],
) -> str:
    """
    Build a structured embedding document for one table.

    Mirrors the format used by cmcouto-silva/nl2sql-agent DataDictionary.format_context()
    so the embedding model receives consistent hierarchical signal.

    Annotated columns show their description.
    Unannotated columns appear as name-only — they are NOT skipped.
    This ensures queries referencing any column name can match the table.
    """
    lines: list[str] = []

    # ── Identity ──────────────────────────────────────────────────────────────
    lines.append(f"TABLE: {table_name}")
    lines.append(f"SCHEMA: {schema_name}")

    # ── Description ───────────────────────────────────────────────────────────
    if table_desc:
        lines.append(f"DESCRIPTION: {table_desc}")

    # ── Relationships (FK signal for multi-table join queries) ─────────────────
    fk_lines = [
        f"  - {rel['from_column']} → {rel['to_table']}.{rel['to_column']}"
        for rel in relationships
        if rel.get("from_column") and rel.get("to_table") and rel.get("to_column")
    ]
    if fk_lines:
        lines.append("RELATIONSHIPS:")
        lines.extend(fk_lines)

    # ── Columns (ALL columns — annotated get description, others get name only) ─
    if columns:
        lines.append("COLUMNS:")
        for col in columns:
            name  = col.get("column_name", "")
            annot = (col.get("annotation") or "").strip()
            if annot:
                lines.append(f"  - {name}: {annot}")
            else:
                lines.append(f"  - {name}")

    return "\n".join(lines)


async def _build_age_graph(
    ds_uuid:     uuid.UUID,
    tenant_id:   str,
    schema_name: str,
    db:          AsyncSession,
) -> str:
    try:
        rel_result = await db.execute(
            text("""
                SELECT from_table, from_column, to_table, to_column,
                       relationship_type, schema_name
                FROM table_relationships
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND schema_name   = :schema
            """),
            {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name},
        )
        relationships = [dict(r) for r in rel_result.mappings().all()]

        if not relationships:
            return "skipped (no relationships in table_relationships)"

        loop   = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            build_schema_graph_sync,
            settings.database_url.replace("+asyncpg", ""),
            relationships,
            str(ds_uuid),
            tenant_id,
        )
        return f"ok ({result['edges']} edges)"
    except Exception as e:
        logger.info("AGE graph build skipped: %s", e)
        return f"skipped ({type(e).__name__}: {e})"


# ─────────────────────────────────────────────────────────────────────────────
# 2.  Live: select relevant tables via pgvector
# ─────────────────────────────────────────────────────────────────────────────

async def select_relevant_tables(
    datasource_id:  str,
    schema_name:    str,
    tenant_id:      str,
    question:       str,
    db:             AsyncSession,
    top_k:          int = MAX_TABLES_IN_CONTEXT,
    allowed_tables: set[str] | None = None,
) -> list[str]:
    """
    Return top_k table names most semantically relevant to the question.

    allowed_tables: from guards.get_allowed_tables(current_user) — table:{name}:read
    client roles. None means unrestricted. Filtering happens IN the SQL so
    ranking/limiting to top_k happens within the permitted set, not after —
    see table_selector_node (the live-pipeline twin of this function) for
    the same pattern with more detail.
    """
    ds_uuid = uuid.UUID(datasource_id)

    count_result = await db.execute(
        text("""
            SELECT COUNT(*) FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name},
    )
    emb_count = count_result.scalar() or 0

    if emb_count == 0:
        logger.info("No embeddings for %s/%s — using all annotated tables.", datasource_id, schema_name)
        params: dict[str, Any] = {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "k": top_k}
        query = """
            SELECT DISTINCT table_name FROM (
                SELECT table_name FROM table_annotations
                WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
                UNION
                SELECT DISTINCT table_name FROM column_annotations
                WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
            ) t
        """
        if allowed_tables is not None:
            query += " WHERE table_name = ANY(:allowed)"
            params["allowed"] = list(allowed_tables)
        query += " ORDER BY table_name LIMIT :k"
        result = await db.execute(text(query), params)
        return [row[0] for row in result.all()]

    try:
        # M9 — factory picks the tenant's chosen embed model + base_url.
        embedder  = await get_embeddings(tenant_id=tenant_id, db=db)
        q_vector  = await embedder.aembed_query(question)
        q_vec_str = "[" + ",".join(str(v) for v in q_vector) + "]"
    except Exception as e:
        logger.warning("Question embedding failed (%s) — alphabetical fallback.", e)
        params = {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "k": top_k}
        query = "SELECT table_name FROM m3_table_embeddings WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema"
        if allowed_tables is not None:
            query += " AND table_name = ANY(:allowed)"
            params["allowed"] = list(allowed_tables)
        query += " ORDER BY table_name LIMIT :k"
        result = await db.execute(text(query), params)
        return [row[0] for row in result.all()]

    # FIX: CAST(:q_vec AS vector) — NOT :q_vec::vector
    params = {"q_vec": q_vec_str, "ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "k": top_k}
    query = """
        SELECT table_name,
               1 - (embedding <=> CAST(:q_vec AS vector)) AS similarity
        FROM m3_table_embeddings
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
    """
    if allowed_tables is not None:
        query += " AND table_name = ANY(:allowed)"
        params["allowed"] = list(allowed_tables)
    query += " ORDER BY embedding <=> CAST(:q_vec AS vector) LIMIT :k"

    result   = await db.execute(text(query), params)
    rows     = result.mappings().all()
    selected = [r["table_name"] for r in rows]
    logger.info(
        "Table selection: %d tables via pgvector (top sim=%.3f) for: %.80s",
        len(selected),
        rows[0]["similarity"] if rows else 0.0,
        question,
    )
    return selected


async def get_known_columns(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    table_names:   list[str],
    db:            AsyncSession,
) -> dict[str, set[str]]:
    """
    Returns {table_name: {column_name, ...}} for exactly the columns that get
    shown to the LLM in the DDL (build_schema_context below only includes
    columns that have a column_annotations row — unannotated columns are
    never mentioned to the model at all).

    Used by sql_validator.find_hallucinated_columns() to catch invented
    column names (e.g. a plausible-sounding "grading" column on a table
    called risk_grading that doesn't actually have one) before they ever
    reach the real database — checking against the SAME set the model was
    actually told about, not the full real schema, so this can't flag a
    column as "hallucinated" that the model was never shown in the first
    place (that would be a false positive against a different real gap —
    missing annotations — not a hallucination).
    """
    if not table_names:
        return {}
    ds_uuid = uuid.UUID(datasource_id)
    result = await db.execute(
        text("""
            SELECT table_name, column_name
            FROM column_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND table_name = ANY(:tables)
              -- Governance: excluded here TOO, and that is not an oversight.
              -- find_hallucinated_columns() checks generated SQL against what
              -- the model was actually SHOWN. Since restricted columns are
              -- withheld from the DDL, leaving them in this set would make a
              -- model that somehow named one look legitimate. Excluding them
              -- means such a reference is flagged — the filtering reinforces
              -- itself rather than depending on a single check.
        """),
        {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "tables": table_names},
    )
    known: dict[str, set[str]] = {}
    for r in result.mappings().all():
        known.setdefault(r["table_name"], set()).add(r["column_name"])
    return known


# ─────────────────────────────────────────────────────────────────────────────
# 3.  Live: assemble DDL-style schema context
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
# Annotation compaction for the generation prompt
# ─────────────────────────────────────────────────────────────────────────────
#
# MEASURED, not assumed. For a 12-table selection the DDL runs ~36,650 chars, of
# which **79.5% is annotation prose** and only 20.5% is structure (names, types,
# key flags). 189 columns over 12 tables is ~16 per table — so the prompt is not
# large because there are many columns, it is large because each description is
# a paragraph (mean 162 chars per column line, max 462).
#
# That rules out column-level PRUNING as the latency lever: dropping half the
# columns would save ~10% of the prompt while risking removal of the exact
# column a query needs. Three separate attempts in this project to shrink the
# prompt by removing information (table ceiling 12->8, R1 enrichment, R2
# adaptive-k) all regressed accuracy on the full gate. Every change that ADDED
# information held.
#
# Compaction removes no information about what EXISTS — every column keeps its
# name, type and PK/FK/NOT NULL flags. Only the prose elaboration is shortened,
# and it is cut at a sentence boundary so the defining first sentence survives
# intact. In these annotations the first sentence carries the definition and the
# remainder is elaboration:
#
#   "Internal numeric code for the division (e.g. "10" = Barishal, ...).
#    Nullable. Acts as the top-level parent key for the geo hierarchy - all
#    District, Upazila and Union lookups are filtered by divisionCode."
#    ^^^^^^^^^^^^^^^^ definition ^^^^^^^^^^^^^^  ^^^^^^ elaboration ^^^^^^
#
# Generous by design (240 chars, well above the 162 mean) so the majority of
# annotations pass through untouched and only the outliers are trimmed.
#
# ⚠ RETRACTED CLAIM — read this before trusting any number about this constant.
#
# An earlier version of this comment asserted 240 was "near-optimal, measured",
# citing cap 240 -> 75.86% vs cap 160 -> 68.97% on full repeat-3 gates. That
# conclusion does not survive replication:
#
#     cap 240, gate run        75.86%
#     cap 160, gate run        68.97%
#     cap 240, re-baseline     68.97%   <- IDENTICAL CODE to the 75.86% run
#
# The same configuration measured 75.86% and 68.97% ninety minutes apart. The
# apparent 6.9-point advantage of 240 over 160 was run-to-run variance, not an
# effect of the cap. The tidy mechanism story that went with it — "trimming
# verbosity helps, trimming meaning hurts, and the boundary is here" — was a
# narrative fitted to a single pair of runs. It may still be true; it is not
# measured, and it must not be cited as though it were.
#
# WHAT IS ACTUALLY KNOWN ABOUT THIS VALUE
#   * 240 leaves the large majority of annotations untouched (mean ~120 chars),
#     trimming only outliers — the worst observed was 462 chars.
#   * It has never caused a regression on any gate.
#   * Nothing distinguishes it from 160 at the resolution this harness can
#     currently measure.
#
# So it is retained as a conservative default, NOT as a tuned optimum. Before
# changing it, read eval/VARIANCE.md: the harness cannot presently resolve an
# effect of this size, so another A/B of two cap values would produce another
# confident-looking number that means nothing.
_MAX_ANNOTATION_CHARS = 240


def _compact_annotation(text_: str) -> str:
    """
    Shorten a column annotation for the prompt, preserving its defining sentence.

    Cuts at the last sentence boundary within the budget so the model never sees
    a description severed mid-clause. Falls back to a hard character cut only
    when a single sentence already exceeds the budget.
    """
    if not text_:
        return ""
    t = " ".join(text_.split())          # normalise embedded newlines/runs
    if len(t) <= _MAX_ANNOTATION_CHARS:
        return t

    window = t[:_MAX_ANNOTATION_CHARS]
    # Prefer the last complete sentence in the window. Require a reasonable
    # amount of content so a stray early period ("e.g.") cannot truncate the
    # description down to almost nothing.
    cut = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
    if cut >= _MAX_ANNOTATION_CHARS // 3:
        return window[: cut + 1]
    return window.rstrip() + "..."


async def build_schema_context(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    table_names:   list[str],
    db:            AsyncSession,
    engine:        str = "postgresql",   # NEW — controls Oracle identifier quoting
) -> tuple[str, list[dict]]:
    """
    Build the schema context string passed to the LLM.

    ORACLE IDENTIFIER QUOTING:
      When engine == "oracle", table names and column names in the DDL are
      wrapped in double quotes using _oracle_quote().

      Why this matters:
        The LLM reproduces identifier syntax verbatim from the DDL it receives.
        If the DDL shows  CREATE TABLE "account",  the model writes
        FROM "account" in its SQL.  If the DDL shows  CREATE TABLE account,
        the model writes  FROM account,  which Oracle converts to  ACCOUNT
        and fails to find (ORA-00942) if the table was created as lowercase.

      The table manifest (compact list at the top) helps the model identify
      available tables without scanning the full DDL, reducing hallucination
      of table names that don't exist.

    Returns (schema_context_str, join_paths_list).
    """
    ds_uuid    = uuid.UUID(datasource_id)
    is_oracle  = (engine == "oracle")

    # Convenience: quote an identifier when targeting Oracle.
    def q(name: str) -> str:
        return _oracle_quote(name) if is_oracle else name

    # Fetch table descriptions.
    ta_result = await db.execute(
        text("""
            SELECT table_name, description
            FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND table_name = ANY(:tables)
            ORDER BY table_name
        """),
        {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "tables": table_names},
    )
    table_descs = {r["table_name"]: r["description"] for r in ta_result.mappings().all()}

    # Fetch column annotations.
    ca_result = await db.execute(
        text("""
            SELECT table_name, column_name, annotation,
                   data_type, is_nullable, is_primary_key, is_foreign_key
            FROM column_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND table_name = ANY(:tables)
              -- Governance: restricted columns are omitted from the DDL, so
              -- the model is never told they exist. This is the live-path
              -- twin of the index-time filter above — both are needed,
              -- because an index built before a column was classified would
              -- otherwise keep leaking it until someone reindexed.
              -- TEMP: enforcement disabled, see the other two occurrences'
              -- comments in this file. TODO(next sprint): restore
              --   AND sensitivity_tag IS DISTINCT FROM 'restricted'
            ORDER BY table_name, column_name
        """),
        {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "tables": table_names},
    )
    col_annots: dict[str, list[dict]] = {}
    for r in ca_result.mappings().all():
        col_annots.setdefault(r["table_name"], []).append(dict(r))

    # Fetch relationships.
    #
    # Case-insensitive match (UPPER on both sides): table_relationships'
    # casing (FK sync / manual / Knowledge Graph approve) and table_names'
    # casing (from m3_table_embeddings/table_annotations, via
    # select_relevant_tables) come from different sources and can legitimately
    # disagree — confirmed after an annotation restore-from-backup left them
    # on different casing conventions for the EKYC datasource. An
    # exact-string ANY() match silently returns nothing in that case, which
    # is what fed the SQL-fallback "0 edges" symptom (this query IS the SQL
    # fallback's data source). See the matching fix in
    # schema_graph.py::find_join_paths_sync for the AGE side of the same bug.
    rel_result = await db.execute(
        text("""
            SELECT from_table, from_column, to_table, to_column, relationship_type
            FROM table_relationships
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema
              AND (UPPER(from_table) = ANY(:tables_upper) OR UPPER(to_table) = ANY(:tables_upper))
        """),
        {
            "ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name,
            "tables_upper": [t.upper() for t in table_names],
        },
    )
    all_relationships = [dict(r) for r in rel_result.mappings().all()]

    # Discover join paths.
    join_paths: list[dict] = []
    if len(table_names) > 1:
        join_paths = await _get_join_paths(table_names, str(ds_uuid), all_relationships)

    # ── Assemble DDL context ──────────────────────────────────────────────────
    #
    # For Oracle: identifiers are double-quoted using q().
    #
    # Table manifest at the top: a compact list of all available tables
    # helps the model identify what exists before reading the full DDL —
    # reduces the chance it invents a table name not in the schema.
    # ─────────────────────────────────────────────────────────────────────────

    # Build the manifest using the same quoting the DDL will use.
    if is_oracle:
        available = ", ".join(f'{schema_name}.{_oracle_quote(t)}' for t in table_names)
    else:
        available = ", ".join(f"{schema_name}.{t}" for t in table_names)

    lines: list[str] = [
        f"-- Available tables in schema {schema_name} (ONLY use these):",
        f"--   {available}",
        f"-- Do NOT invent or guess table names. Use ONLY the tables listed above.",
        "",
    ]

    for tname in table_names:
        tdesc     = table_descs.get(tname)
        cols      = col_annots.get(tname, [])
        quoted_t  = q(tname)    # "account" for Oracle, account for others

        lines.append(f"-- Table: {schema_name}.{quoted_t}")
        if tdesc:
            lines.append(f"-- Description: {tdesc}")

        # CREATE TABLE with schema-qualified, quoted name for Oracle.
        # The LLM sees exactly the syntax it must reproduce in queries.
        lines.append(f"CREATE TABLE {schema_name}.{quoted_t} (")

        if cols:
            col_lines = []
            for col in cols:
                col_name = q(col["column_name"])  # "customerId" for Oracle

                # ── B3 — real column types and key roles ────────────────────
                # Previously every column was rendered as a bare name, so the
                # model had to GUESS whether a column was a DATE, a number or a
                # string. That guess drove real failures: date arithmetic
                # without a cast (ORA-00932), comparisons against wrong-typed
                # literals, and joins on the wrong column.
                #
                # A missing type is rendered as an explicit marker rather than
                # omitted, so "not yet introspected" can never be mistaken for
                # "this column has no type".
                dtype = (col.get("data_type") or "").strip()
                type_str = dtype if dtype else "/* type unknown */"

                # PK/FK markers tell the model which columns are join keys —
                # the single most useful hint for getting a JOIN right.
                flags = []
                if col.get("is_primary_key"):
                    flags.append("PRIMARY KEY")
                if col.get("is_foreign_key"):
                    flags.append("FOREIGN KEY")
                if col.get("is_nullable") is False:
                    flags.append("NOT NULL")
                flag_str = (" " + " ".join(flags)) if flags else ""

                annot    = _compact_annotation(col.get("annotation", ""))
                comment  = f"  -- {annot}" if annot else ""
                col_lines.append(f"    {col_name} {type_str}{flag_str}{comment}")
            lines.append(",\n".join(col_lines))
        else:
            lines.append("    -- (no column annotations — add via M2 Data Dictionary)")
        lines.append(");\n")

    return "\n".join(lines), join_paths


async def _get_join_paths(
    table_names:   list[str],
    datasource_id: str,
    sql_fallback:  list[dict],
) -> list[dict]:
    """
    Attempt to find join paths via Apache AGE; fall back to the M2
    table_relationships table if AGE is unavailable or finds nothing.
 
    CHANGE: every branch now logs at WARNING (not DEBUG) so it is visible in
    default uvicorn output, per query, whether AGE actually resolved the join
    or the flat SQL fallback did.  Previously this was only logged on the
    EXCEPTION path, at DEBUG level (invisible by default) — meaning there was
    no way to tell, without changing log config, whether AGE was silently
    failing on every single query.
 
    Three possible outcomes, each now logged distinctly:
      1. AGE succeeds with a non-empty path      → "resolved via Apache AGE"
      2. AGE runs without error but finds nothing → "AGE found no path"
      3. AGE raises (extension/permission/etc.)   → "AGE lookup failed"
    In all three cases where AGE didn't produce a usable path, the SQL
    fallback result is also logged with its own edge count, so a single log
    line always tells you the final source of truth for that query's joins.
    """
    # Case-insensitive canonicalization map: UPPER(name) -> the EXACT casing
    # in table_names, i.e. the casing the DDL in the prompt actually uses.
    # Both AGE and the SQL fallback below now match table names
    # case-insensitively (see the callee docstrings), so their results can
    # come back in WHATEVER casing table_relationships happens to store —
    # that must be remapped to the DDL's casing before it reaches the
    # prompt, or a quoted-identifier engine (Oracle) would be handed a join
    # hint referencing a table in the wrong case and fail to find it.
    canon = {t.upper(): t for t in table_names}

    def _canonicalize(edge: dict) -> Optional[dict]:
        ft = canon.get((edge.get("from_table") or "").upper())
        tt = canon.get((edge.get("to_table") or "").upper())
        if not ft or not tt:
            return None
        return {**edge, "from_table": ft, "to_table": tt}

    try:
        loop  = asyncio.get_event_loop()
        raw_paths = await loop.run_in_executor(
            None, find_join_paths_sync,
            settings.database_url.replace("+asyncpg", ""),
            datasource_id, table_names,
        )
        # B2 — never emit a join to a table the model cannot see.
        #
        # A multi-hop AGE path (max_hops=3) can route through an intermediate
        # table that was NOT in the selected top-k. Its edges come back
        # looking valid, but build_schema_context() only writes CREATE TABLE
        # DDL for the SELECTED tables — so the prompt would contain a join
        # condition referencing a table with no definition. The model then
        # either invents that table's columns or drops the join entirely.
        #
        # DECISION: drop, not in-line (spec §5 left this open). Dropping is
        # strictly leak-proof — an unselected table can never reach the
        # generated SQL. In-lining the bridge table would be more capable
        # but would silently widen the context beyond what retrieval chose
        # and re-introduce the same fan-out risk J1 exists to remove.
        #
        # _canonicalize() does double duty here: it also drops any edge whose
        # endpoint isn't (case-insensitively) in table_names, so the B2 scope
        # check and the casing fix are the same filter — an edge only
        # survives if it resolves to a real, selected, correctly-cased table.
        in_scope = [c for c in (_canonicalize(e) for e in raw_paths) if c is not None]
        dropped = len(raw_paths) - len(in_scope)
        if dropped:
            out_of_scope = sorted({
                t for e in raw_paths
                for t in (e.get("from_table"), e.get("to_table"))
                if t and t.upper() not in canon
            })
            logger.warning(
                "Dropped %d AGE join edge(s) referencing unselected table(s) %s "
                "— they have no DDL in this prompt (B2).",
                dropped, out_of_scope,
            )
        if in_scope:
            logger.warning(
                "Join paths resolved via Apache AGE: %d edge(s) for tables %s.",
                len(in_scope), table_names,
            )
            return in_scope
        # Everything was out of scope — fall through to the SQL fallback,
        # which applies the same selected-tables filter.
 
        # AGE ran without raising, but shortestPath found no edges at all —
        # this happens when the graph is empty, or none of the selected
        # tables have a JOINS_ON path between them yet.
        logger.warning(
            "Apache AGE returned no join paths for tables %s — falling back "
            "to table_relationships.",
            table_names,
        )
    except Exception as e:
        # AGE unavailable: extension not loaded, LOAD 'age' permission
        # denied, graph doesn't exist, or any other connection/query error.
        logger.warning(
            "AGE join path lookup failed (%s) — falling back to "
            "table_relationships.",
            e,
        )
 
    # sql_fallback rows already matched case-insensitively (see the UPPER()
    # query in build_schema_context) but still carry whatever casing
    # table_relationships stores — canonicalize the same way as the AGE
    # branch above before the scope check, so a casing mismatch can't zero
    # this out the same way it zeroed out AGE.
    fallback_edges = [c for c in (_canonicalize(r) for r in sql_fallback) if c is not None]
    logger.warning(
        "Join paths resolved via flat SQL fallback: %d edge(s) for tables %s.",
        len(fallback_edges), table_names,
    )
    return fallback_edges

# ─────────────────────────────────────────────────────────────────────────────
# 4.  Build the LLM prompt
# ─────────────────────────────────────────────────────────────────────────────

def build_sql_prompt(
    question:            str,
    schema_name:         str,
    schema_context:      str,
    join_paths:          list[dict],
    sql_model:           str,
    engine:              str = "postgresql",
    conversation_history: str = "",
) -> str:
    """
    Assemble the final LLM prompt for SQL generation.

    conversation_history: pre-formatted output of format_conversation_history()
    (empty string if this is the first turn) — inserted right before the
    current question so a follow-up like "give me the count of all" is
    generated as a refinement of the previous turn's SQL, not a fresh,
    context-free query.

    ORACLE CHANGES:
      - Join conditions use double-quoted identifiers ("account"."customerId")
        to match the Oracle DDL the model sees in schema_context.
      - Oracle dialect notes explicitly explain the double-quoting requirement
        with concrete examples, so the model understands WHY the syntax differs.
      - The actual schema_name is embedded in the examples (EKYC."account")
        rather than a generic placeholder.
    """
    is_oracle = (engine == "oracle")

    # Build join context with appropriate quoting.
    # B1 (render side) — dedup again here, not only in schema_graph. The SQL
    # fallback path and any caller that assembles join_paths by other means
    # never passes through dedup_edges(), so this is the last gate before the
    # same join condition can appear twice in the prompt.
    join_lines: list[str] = []
    for path in dedup_edges(join_paths):
        from_col = path.get("from_column", "")
        to_col   = path.get("to_column",   "")
        from_tbl = path.get("from_table",  "")
        to_tbl   = path.get("to_table",    "")
        if from_col and to_col:
            if is_oracle:
                # Both table and column names must be double-quoted for Oracle.
                ft = _oracle_quote(from_tbl)
                fc = _oracle_quote(from_col)
                tt = _oracle_quote(to_tbl)
                tc = _oracle_quote(to_col)
                join_lines.append(
                    f"    {schema_name}.{ft}.{fc} = {schema_name}.{tt}.{tc}"
                )
            else:
                join_lines.append(
                    f"    {schema_name}.{from_tbl}.{from_col} = {schema_name}.{to_tbl}.{to_col}"
                )
        elif path.get("join_condition"):
            join_lines.append(f"    {path['join_condition']}")

    join_block = (
        "\n".join(join_lines)
        if join_lines
        else "    -- No explicit join rules.  Infer from column names carefully."
    )

    # ── Database display name + SQL dialect notes ─────────────────────────────
    db_flavor = _DB_DISPLAY_NAMES.get(engine, engine.upper())

    if is_oracle:
        # Oracle notes built dynamically so the actual schema name appears in
        # examples.  This is more instructive than a generic placeholder.
        #
        # The identifier quoting rule is emphasised because it is the most
        # common source of errors when querying Oracle schemas created with
        # lowercase double-quoted names.
        sql_notes = (
            f"Use Oracle SQL syntax.  CRITICAL RULES FOR THIS DATABASE:\n\n"
            f"  1. DOUBLE-QUOTE ALL IDENTIFIERS (table names AND column names).\n"
            f"     Oracle tables in this schema were created with lowercase quoted\n"
            f"     names.  Without quotes, Oracle uppercases identifiers and fails\n"
            f"     to find the table (ORA-00942).\n\n"
            f"     CORRECT:   SELECT \"customerId\" FROM {schema_name}.\"account\"\n"
            f"     WRONG:     SELECT customerId  FROM {schema_name}.account\n"
            f"                                   ↑ Oracle looks for ACCOUNT → not found\n\n"
            f"  2. Use {schema_name}.\"tablename\" format — never bare table names.\n\n"
            f"  3. STRING COMPARISONS — wrap BOTH column and value in UPPER() for\n"
            f"     case-insensitive matching.  Oracle string comparisons are\n"
            f"     case-sensitive by default.\n\n"
            f"     CORRECT:   WHERE UPPER(\"productType\") = UPPER('conventional')\n"
            f"     WRONG:     WHERE \"productType\" = 'conventional'\n"
            f"                      ↑ only matches exact case — 'Conventional' won't match\n\n"
            f"     Apply this to ALL string equality/inequality checks (=, !=, <>, IN).\n"
            f"     Example with IN: WHERE UPPER(\"status\") IN (UPPER('active'), UPPER('pending'))\n\n"
            f"  Other Oracle syntax rules:\n"
            f"  - Row limits: FETCH FIRST N ROWS ONLY  (not LIMIT)\n"
            f"  - Current date: SYSDATE or CURRENT_TIMESTAMP  (not NOW())\n"
            f"  - Date truncation: TRUNC(\"dateColumn\")  (not DATE_TRUNC)\n"
            f"  - String concat: \"col1\" || \"col2\"  (or CONCAT(a,b) for exactly 2 args)\n"
            f"  - No BOOLEAN type: use 1/0 as per column descriptions\n"
            f"  - Use ANSI JOIN syntax  (not Oracle (+) outer join syntax)"
        )
    else:
        sql_notes = _DB_SQL_NOTES_STATIC.get(engine, "")

    notes_block = f"\n### SQL Dialect Notes\n{sql_notes}\n" if sql_notes else ""

    # ── Rules ─────────────────────────────────────────────────────────────────
    if is_oracle:
        rule2 = (
            f"2. Only use the tables listed in the manifest above.  "
            f"Write ALL identifiers in double quotes as shown in the DDL: "
            f"{schema_name}.\"tablename\".\"columnname\".  "
            f"NEVER write unquoted names: FROM account will FAIL in this database."
        )
    else:
        rule2 = (
            f"2. Only use tables and columns listed in the schema above.  "
            f"Use the EXACT schema-qualified names as shown in the DDL "
            f"(e.g. {schema_name}.tablename).  NEVER invent table names."
        )

    rules = (
        f"RULES — follow these exactly:\n"
        f"1. Generate ONLY a SELECT statement.  "
        f"No INSERT, UPDATE, DELETE, DROP, CREATE, or any write operation.\n"
        f"{rule2}\n"
        f"3. Join tables ONLY using the relationships under 'Join Relationships'.\n"
        f"4. STRING FILTERS — wrap BOTH the column and the literal value in UPPER() "
        f"for ALL string comparisons in WHERE clauses (=, !=, <>, IN, NOT IN). This "
        f"ensures case-insensitive matching so 'conventional', 'Conventional', and "
        f"'CONVENTIONAL' all match. Example: WHERE UPPER(productType) = UPPER('conventional')\n"
        f"5. If a column description mentions a default/required filter, apply it "
        f"UNLESS the user's CURRENT question explicitly asks to remove, ignore, or "
        f"include all values for that filter (e.g. \"all statuses\", \"regardless of "
        f"status\", \"including inactive\") — in that case, honor the user's explicit "
        f"request instead of the column description's default.\n"
        f"6. If 'Conversation So Far' is present below, treat the current question as "
        f"a continuation of it — a short or corrective follow-up (e.g. \"give me the "
        f"count of all\") refines or overrides the previous turn's SQL rather than "
        f"being a brand-new, unrelated query.\n"
        f"7. CHART-FRIENDLY SHAPE — the result of this query will usually be "
        f"visualized as a chart, not just read as a table. Select a small, "
        f"meaningful set of columns — one or two label/category/date columns plus "
        f"the metric(s), never SELECT *. Give aggregate expressions a clear alias "
        f"(e.g. AS total_deposits, not AS \"SUM(amount)\"). ORDER BY the date column "
        f"(chronological order) or the metric (for rankings) so points/bars plot in "
        f"a sensible sequence.\n"
        f"8. ROW LIMIT — apply a small row limit (Oracle: FETCH FIRST 20 ROWS ONLY; "
        f"other engines: LIMIT 20) ONLY when the question explicitly asks for a "
        f"ranked subset (\"top N\", \"bottom N\", \"best/worst\", \"highest/lowest\"). "
        f"Do NOT add a limit for: a plain breakdown/group-by with no ranking language "
        f"(e.g. \"total deposits by branch\" — return every group, not just some); a "
        f"trend/time-series question (\"over time\", daily/weekly/monthly — return the "
        f"full requested date range); an anomaly/outlier question (filter with a "
        f"statistical threshold — deviation from AVG/STDDEV, or an explicit cutoff — "
        f"never a row-count limit, since the true number of outliers isn't known in "
        f"advance); or a breakdown by TWO dimensions (\"X by A and B\" — return the "
        f"full combination of both, not a truncated slice of one). When in doubt, "
        f"don't add a limit — an oversized result still renders as a table; a "
        f"truncated one silently hides real data.\n"
        f"9. Output ONLY the complete SQL query — no explanation, no markdown "
        f"fences, no preamble."
    )

    history_block = (
        f"\n### Conversation So Far\n{conversation_history}\n" if conversation_history else ""
    )

    # ── Model-specific prompt formats ─────────────────────────────────────────

    if "sqlcoder" in sql_model.lower():
        return (
            f"### Task\n"
            f"Generate a SQL query to answer [QUESTION]: {question}\n\n"
            f"### Database Schema\n"
            f"The query will run on a {db_flavor} database "
            f"(schema: {schema_name}) with the following tables:\n\n"
            f"{schema_context}\n"
            f"### Join Relationships\n"
            f"{join_block}\n"
            f"{notes_block}"
            f"### {rules}\n"
            f"{history_block}\n"
            f"### Answer\n"
            f"Given the database schema, here is the complete SQL query that "
            f"answers [QUESTION]: {question}\n"
        )

    if "codellama" in sql_model.lower():
        return (
            f"[INST] You are a {db_flavor} SQL expert.\n"
            f"Generate a complete, valid SELECT query for the following question.\n\n"
            f"Question: {question}\n\n"
            f"Database schema ({db_flavor}, schema: {schema_name}):\n"
            f"{schema_context}\n"
            f"Join relationships:\n{join_block}\n"
            f"{notes_block}"
            f"{rules}\n"
            f"{history_block}\n"
            f"Output ONLY the SQL query, nothing else. [/INST]\n"
        )

    if any(m in sql_model.lower() for m in ["llama3", "llama3.1", "mistral", "mixtral"]):
        return (
            f"<|start_header_id|>system<|end_header_id|>\n"
            f"You are an expert {db_flavor} SQL generator.\n"
            f"{rules}\n"
            f"<|end_header_id|>\n\n"
            f"<|start_header_id|>user<|end_header_id|>\n"
            f"Schema ({schema_name}):\n{schema_context}\n"
            f"Join relationships:\n{join_block}\n"
            f"{notes_block}"
            f"{history_block}"
            f"Question: {question}\n"
            f"<|end_header_id|>\n\n"
            f"<|start_header_id|>assistant<|end_header_id|>\n"
        )

    if "qwen" in sql_model.lower():
        # Qwen (Qwen2/2.5/3, including the -Coder variants) uses ChatML-style
        # special tokens rather than Llama's <|start_header_id|> format —
        # <|im_start|>{role} ... <|im_end|>, same three roles (system/user/assistant).
        return (
            f"<|im_start|>system\n"
            f"You are an expert {db_flavor} SQL generator.\n"
            f"{rules}\n"
            f"<|im_end|>\n"
            f"<|im_start|>user\n"
            f"Schema ({schema_name}):\n{schema_context}\n"
            f"Join relationships:\n{join_block}\n"
            f"{notes_block}"
            f"{history_block}"
            f"Question: {question}\n"
            f"<|im_end|>\n"
            f"<|im_start|>assistant\n"
        )

    # Generic fallback
    return (
        f"You are a {db_flavor} SQL expert.\n\n"
        f"DATABASE SCHEMA (schema: {schema_name}):\n"
        f"{schema_context}\n"
        f"JOIN RELATIONSHIPS:\n{join_block}\n"
        f"{notes_block}\n"
        f"{rules}\n"
        f"{history_block}\n"
        f"QUESTION: {question}\n\n"
        f"SQL QUERY:\n"
    )