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
import re
import logging
import uuid
from typing import Any, Optional

from langchain_core.messages import BaseMessage, HumanMessage
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.core.config import settings
from app.core.llm_factory import get_embed_fingerprint, get_embeddings
from app.modules.nl_query import column_pruner
from app.modules.nl_query.column_governance import hide_restricted_columns
from app.modules.nl_query.schema_graph import (
    build_schema_graph_sync, dedup_edges, edge_key, find_join_paths_sync,
    purge_schema_graph_sync,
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
        # Set by intent/context_policy.sql_history_for when the CURRENT message
        # corrects this answer — the model must not treat it as a template.
        marked_wrong = (
            msg.additional_kwargs.get("is_correct") is False
            or msg.additional_kwargs.get("corrected_by_user") is True
        )
        if sql:
            tag = " — ⚠ MARKED INCORRECT BY USER, DO NOT REPEAT THIS SQL/APPROACH" if marked_wrong else ""
            lines.append(f"Assistant: [Previous SQL{tag}]: {sql}\n[Answer]: {msg.content}")
        elif marked_wrong:
            lines.append(f"Assistant (⚠ marked incorrect by user, do not repeat): {msg.content}")
        else:
            lines.append(f"Assistant: {msg.content}")
    return "\n".join(lines)

MAX_TABLES_IN_CONTEXT = 12


# Every annotation row that is a CANDIDATE for indexing, plus the one fact
# is_indexable_table() needs to judge it. Shared verbatim by index_schema and
# reconcile_index_membership so the two can never disagree about what is in
# the index — a disagreement there would have one path evict exactly what the
# other re-adds, forever. tests/test_retrieval_quality.py pins that they share
# the Python predicate; this constant is the SQL half of the same guarantee.
_ANNOTATION_ROWS_SQL = """
    SELECT t.table_name,
           t.description AS table_description,
           EXISTS (
               SELECT 1 FROM column_annotations c
                WHERE c.datasource_id = t.datasource_id
                  AND c.tenant_id     = t.tenant_id
                  AND c.schema_name   = t.schema_name
                  AND c.table_name    = t.table_name
                  AND COALESCE(TRIM(c.annotation), '') <> ''
                  AND (c.is_stale = false OR c.is_stale IS NULL)
           ) AS has_annotated_column
    FROM table_annotations t
    WHERE t.datasource_id = :ds_id AND t.tenant_id = :tid AND t.schema_name = :schema
      AND (t.is_stale = false OR t.is_stale IS NULL)
    ORDER BY t.table_name
"""


def is_indexable_table(description: Optional[str], has_annotated_column: bool) -> bool:
    """
    Whether a table carries enough curated signal to belong in the vector index.

    A table with no description AND no annotated column has nothing a human
    wrote about it. `_build_table_document` then renders it as a bare list of
    identifiers, which is not a weak retrieval candidate but a dangerously
    strong one: every token is a potential query term with no prose diluting
    it, so it beats properly documented tables whose signal is spread over
    kilobytes. Since the context is a fixed top-12, each one admitted evicts a
    real business table.

    Shared by index_schema and index_single_table so a single-table save can
    never re-introduce a row a full reindex just evicted.
    """
    return bool((description or "").strip() or has_annotated_column)


# ─────────────────────────────────────────────────────────────────────────────
# Binary columns are never shown to the SQL model
# ─────────────────────────────────────────────────────────────────────────────
#
# Photos, signatures, scanned documents and uploaded files (ORBHRM alone has
# them in six tables: PYEMPMAS.PYEIMAGE / PYEIMAGE2, PYEMPIMG, PYLEVDTL,
# PYPAYSLP, PYCOMMAS, PYXLSSAL). A chat answer, chart or PDF cannot display
# them — the executor replaces any that are fetched with "[binary data]" — so
# the only thing selecting one achieves is a wider, slower result. Keeping
# them out of the DDL means the model never selects them in the first place.
#
# Matched as a PostgreSQL regex on column_annotations.data_type. Deliberately
# LARGE-binary types only: short RAW(n) / varbinary(n) stay visible, because
# Oracle commonly uses RAW(16) for GUID keys and hiding a key column would
# break joins. CLOB stays visible — it is text.
#
# Applied in build_schema_context AND get_known_columns — the same matched
# pair as the governance filter. If only the DDL hid them, a model that named
# one anyway would pass find_hallucinated_columns; hiding them in both makes
# such a reference a flagged hallucination, i.e. a retry.
#
# NOT applied to the embedding documents (index_schema / index_single_table):
# a column NAME in a retrieval document costs nothing, and changing the
# documents would re-embed every affected table for no gain.
BINARY_COLUMN_TYPE_PATTERN = r"^\s*(blob|long raw|bfile|bytea|image|varbinary\s*\(\s*max\s*\))\s*$"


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

def needs_reembed(
    new_doc:      str,
    stored_doc:   Optional[str],
    new_model:    Optional[str] = None,
    stored_model: Optional[str] = None,
) -> bool:
    """
    Should this table be embedded again?

    Compares the document that WOULD be embedded against the one that WAS, AND
    the model that would produce the vector against the one that did. Both are
    required: a vector is a pure function of (document, MODEL), not of the
    document alone.

    The model half exists because M9 lets an admin change the embedding model
    from the Settings modal (app/core/model_allowlist.py offers three). That
    changes no document, so a document-only comparison judges every table
    unchanged and keeps every stored vector — leaving one index holding vectors
    from two models whose cosine distances are not comparable. Nothing errors,
    nothing is logged, and retrieval quietly degrades. `embed_model` (migration
    027) is NULL for rows indexed before that column existed, which reads as
    "unknown provenance" and is deliberately treated as stale.

    Passing neither model argument preserves the old document-only behaviour,
    for callers that genuinely cannot know the model.

    The document half is authoritative rather than heuristic: identical text
    under an identical model means an identical vector, so the embedding call
    is pure waste.

    Chosen over a timestamp comparison
    (GREATEST(table_annotations.updated_at, MAX(column_annotations.updated_at))
    > m3_table_embeddings.indexed_at) because that misses two real cases and
    needs no extra query to beat:
      - a DELETED column annotation or table_relationships row bumps no
        updated_at anywhere, yet shortens the document;
      - generate_annotations() writes annotations and indexes in the SAME
        transaction, so both timestamps get the identical NOW() and any
        >= comparison marks every AI-generated table permanently stale.

    Requires the document to be deterministic — see the DISTINCT + ORDER BY on
    the relationships query, without which every multi-FK table looks changed
    on every run.
    """
    if stored_doc != new_doc:
        return True
    # Only compare models when the caller supplied one — see the docstring.
    if new_model is not None and stored_model != new_model:
        return True
    return False


async def index_schema(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
    force:         bool = False,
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
    params   = {
        "ds_id": ds_id_str, "tid": tenant_id, "schema": schema_name,
        # No clearance: this index is shared by every caller, so it is built at
        # the strictest setting. See the column query's own comment below.
        "hide_restricted": hide_restricted_columns(None),
    }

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
    # CONTENT FILTER — a table with no description AND no annotated column is
    # NOT indexed.
    #
    # This is the same stance knowledge_graph/column_embedder.py already takes
    # for columns, in its own words: an unannotated column "has no text to embed
    # meaningfully and — more importantly — has no curated signal to match
    # against; it would just add noise". It applies at least as strongly to a
    # whole table.
    #
    # WHY IT MATTERS, measured rather than assumed. reconcile_deviations
    # (US 116892) creates a stub table_annotations row — description NULL, no
    # column annotations — for EVERY live table and view, with no name
    # filtering, and the same request fires a full reindex. Without this filter
    # every scratch table in the source schema becomes a retrieval candidate.
    # On the EKYC datasource that meant 6 of 45 indexed tables were content-free
    # (TEST_PRIV, TEST_NASER, naser, TEMP_NRB_TO_RB, TEMP_FOREIGN_TO_RB,
    # TEMP_PEP_IP_MAKE_NO), and _build_table_document renders such a table as a
    # bare keyword list:
    #
    #     TABLE: TEMP_NRB_TO_RB / SCHEMA: EKYC / COLUMNS:
    #       - ACCOUNT_NUMBER  - ACCOUNT_OPEN_DATE  - DISTRICT  - GENDER ...
    #
    # That is not a weak match, it is a DANGEROUSLY STRONG one: every token is a
    # query term with no prose diluting it, while a properly documented table
    # spreads its signal over kilobytes of description. Measured on
    # nl_query_history.tables_selected, these six were displacing real business
    # tables out of the fixed top-12 in 63-100% of questions — `applicant` and
    # `account` were being evicted from questions that needed exactly them.
    #
    # Deliberately NOT keyed on a name pattern (TEMP_/TEST_): brittle, and it
    # would have missed `naser`. "Has a human written anything about it" is the
    # property that actually matters.
    #
    # The stub table_annotations rows are left alone — they are M2's "here is
    # what is undocumented" signal and the Schema Drift tab renders them. Only
    # the EMBEDDING is withheld, and annotating the table makes it eligible
    # again on the next index with no further action.
    tbl_result = await db.execute(text(_ANNOTATION_ROWS_SQL), params)
    all_annotation_rows = tbl_result.mappings().all()

    tables = [
        r for r in all_annotation_rows
        if is_indexable_table(r["table_description"], r["has_annotated_column"])
    ]
    _kept = {r["table_name"] for r in tables}
    skipped_undocumented = [
        r["table_name"] for r in all_annotation_rows if r["table_name"] not in _kept
    ]
    if skipped_undocumented:
        logger.info(
            "index_schema: skipping %d undocumented table(s) for ds=%s schema=%s "
            "— no description and no annotated columns, so they carry no curated "
            "signal and would only displace documented tables in retrieval: %s",
            len(skipped_undocumented), datasource_id, schema_name,
            sorted(skipped_undocumented),
        )

    if not tables:
        # FAIL CLOSED, but say WHY.
        #
        # Two distinct situations reach here and they need different messages,
        # because "0 tables indexed" on its own reads as a broken product:
        #   - nothing is annotated at all (a schema nobody has touched), or
        #   - annotation ROWS exist for every table but not one of them carries
        #     a description or a single annotated column — the shape
        #     reconcile_deviations produces on a freshly-onboarded datasource.
        # The second is by far the more confusing, because the Tables grid is
        # full and the Schema Drift tab looks healthy, yet retrieval finds
        # nothing. Naming the cause turns it into an instruction.
        if skipped_undocumented:
            reason = (
                f"all {len(skipped_undocumented)} table annotation(s) are "
                f"undocumented — none has a description or any annotated column"
            )
            logger.warning(
                "index_schema: nothing indexed for ds=%s schema=%s — %s. "
                "Annotate at least one table (or run AI-assisted generation) "
                "before querying this schema.",
                datasource_id, schema_name, reason,
            )
        else:
            reason = "no annotated tables found"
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
            "age_graph": f"skipped ({reason})",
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
              --
              -- NO CLEARANCE IS PASSED HERE, deliberately. m3_table_embeddings
              -- is ONE index shared by every caller, so it has to be built at
              -- the strictest setting — a cleared user reaching a restricted
              -- column through a per-request DDL is fine, an uncleared one
              -- reaching it through a shared index is not. Retrieval only
              -- picks TABLES, so nothing is lost by omitting the column here.
              -- index_single_table below must agree, or a single-table save
              -- would re-add exactly what a full reindex removed.
              AND (NOT :hide_restricted OR sensitivity_tag IS DISTINCT FROM 'restricted')
            ORDER BY table_name, column_name
        """),
        params,
    )
    cols_by_table: dict[str, list[dict]] = {}
    for row in col_result.mappings().all():
        cols_by_table.setdefault(row["table_name"], []).append(dict(row))

    # ── 3. Fetch FK relationships for the schema in one query ─────────────────
    # DISTINCT + ORDER BY are both load-bearing, for different reasons.
    #
    # DISTINCT: table_relationships genuinely holds duplicates — measured 38
    # rows for 19 distinct relationships on EKYC, 14 for 7 on InsightX, with a
    # single table carrying 14 FK rows. Each duplicate renders another
    # identical line in the document's RELATIONSHIPS section, diluting the
    # table's real signal with repetition.
    #
    # ORDER BY: without it Postgres may return these rows in any order, so
    # _build_table_document emits the FK lines in a different sequence run to
    # run. That is harmless while every table is re-embedded unconditionally,
    # but the incremental path below decides what to re-embed by comparing the
    # new document against the stored one — an unordered query would make
    # every table with more than one FK look changed on every single run,
    # silently defeating the optimisation.
    rel_result = await db.execute(
        text("""
            SELECT DISTINCT from_table, from_column, to_table, to_column
            FROM table_relationships
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
            ORDER BY from_table, from_column, to_table, to_column
        """),
        params,
    )
    rels_by_table: dict[str, list[dict]] = {}
    for row in rel_result.mappings().all():
        rels_by_table.setdefault(row["from_table"], []).append(dict(row))

    # ── 4. Build structured document text for every table ─────────────────────
    table_names: list[str] = []
    doc_texts:   list[str] = []
    # Kept so the heading (identity + description) can be embedded separately
    # from the document — see table_heading() and rank_fusion().
    descriptions: dict[str, str] = {}

    for tbl in tables:
        tname = tbl["table_name"]
        tdesc = tbl["table_description"] or ""
        cols  = cols_by_table.get(tname, [])
        rels  = rels_by_table.get(tname, [])

        doc = _build_table_document(schema_name, tname, tdesc, cols, rels)
        table_names.append(tname)
        doc_texts.append(doc)
        descriptions[tname] = tdesc

    # ── 4b. Skip tables whose document is byte-identical to what is indexed ───
    #
    # This routine used to re-embed every table on every call, and it is called
    # far more often than "a schema changed": the chat page fires it on every
    # datasource+schema selection. On a 29-table schema that is ~13s of work
    # against an Ollama host this deployment shares across models from 3B to
    # 120B parameters, to produce vectors identical to the ones already stored.
    #
    # embedded_text holds the exact document that produced each stored vector,
    # so comparing against it catches description edits, column annotation
    # edits, FK changes AND deletions uniformly, with no new column, no
    # migration and no timestamp bookkeeping. See needs_reembed().
    # The MODEL is compared alongside the document — see needs_reembed(). This
    # is resolved before the embedder is built, because the embedder is only
    # constructed when there is pending work and the fingerprint is part of
    # deciding what "pending" means.
    embed_fingerprint = await get_embed_fingerprint(tenant_id=tenant_id, db=db)

    existing_docs:   dict[str, str] = {}
    existing_models: dict[str, Optional[str]] = {}
    if not force:
        try:
            for r in (await db.execute(
                text("""
                    SELECT table_name, embedded_text, embed_model
                    FROM m3_table_embeddings
                    WHERE datasource_id = :ds_id
                      AND tenant_id     = :tid
                      AND schema_name   = :schema
                """),
                params,
            )).mappings().all():
                existing_docs[r["table_name"]]   = r["embedded_text"]
                existing_models[r["table_name"]] = r["embed_model"]
        except Exception as exc:
            # Fall back to re-embedding everything: correct, just slower. A
            # failure to read the CACHE must never fail the index itself.
            logger.warning(
                "Could not read existing embedding documents for %s (%s) — "
                "re-embedding the whole schema.", schema_name, exc,
            )
            existing_docs   = {}
            existing_models = {}

    pending = [
        (tname, doc)
        for tname, doc in zip(table_names, doc_texts)
        if force or needs_reembed(
            doc,
            existing_docs.get(tname),
            embed_fingerprint,
            existing_models.get(tname),
        )
    ]
    skipped_unchanged = len(table_names) - len(pending)

    # ── 5. Batch embed the changed documents in a single Ollama call ──────────
    # M9 — factory picks the tenant's chosen embed model + base_url.
    vectors: list[list[float]] = []
    heading_vectors: list[list[float]] = []
    headings: list[str] = []
    if pending:
        embedder = await get_embeddings(tenant_id=tenant_id, db=db)
        # The heading is embedded SEPARATELY, in the same batch call — see
        # rank_fusion(). One call, documents first then headings, so the
        # provider round trip is unchanged.
        headings = [
            table_heading(schema_name, tname, descriptions.get(tname, ""))
            for tname, _ in pending
        ]
        try:
            both = await embedder.aembed_documents([d for _, d in pending] + headings)
            vectors, heading_vectors = both[: len(pending)], both[len(pending):]
        except Exception as exc:
            logger.error(
                "Batch embedding failed for schema %s/%s: %s — index aborted.",
                datasource_id, schema_name, exc,
            )
            return {"indexed_tables": 0, "age_graph": "skipped (embedding error)"}
    else:
        logger.info(
            "Schema index for %s/%s: all %d table document(s) unchanged — "
            "nothing to embed.", datasource_id, schema_name, len(table_names),
        )

    # ── 6. Upsert each (document, vector) pair into m3_table_embeddings ───────
    indexed = 0
    for (tname, doc_text), vector, heading_text_, heading_vector in zip(
        pending, vectors, headings, heading_vectors
    ):
        vec_str = "[" + ",".join(str(v) for v in vector) + "]"
        head_vec_str = "[" + ",".join(str(v) for v in heading_vector) + "]"
        try:
            await db.execute(
                text("""
                    INSERT INTO m3_table_embeddings
                        (datasource_id, tenant_id, schema_name, table_name,
                         embedded_text, embedding, heading_text, heading_embedding,
                         embed_model, table_annotation_id)
                    VALUES
                        (:ds_id, :tid, :schema, :tname, :etext, CAST(:vec AS vector),
                         :htext, CAST(:hvec AS vector), :emodel,
                         (SELECT id FROM table_annotations
                          WHERE datasource_id = :ds_id2 AND schema_name = :schema2
                            AND table_name = :tname2))
                    ON CONFLICT (datasource_id, tenant_id, schema_name, table_name)
                    DO UPDATE SET
                        embedded_text        = EXCLUDED.embedded_text,
                        embedding            = EXCLUDED.embedding,
                        heading_text         = EXCLUDED.heading_text,
                        heading_embedding    = EXCLUDED.heading_embedding,
                        embed_model          = EXCLUDED.embed_model,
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
                    "htext":  heading_text_,
                    "hvec":   head_vec_str,
                    "emodel": embed_fingerprint,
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
            # `table_names` — the FULL indexable set — NOT `pending`.
            #
            # This is the single most dangerous line in the incremental path.
            # `pending` holds only the tables whose document changed, so
            # passing it here would delete every UNCHANGED table's embedding
            # on every run: the better the incremental skip works, the more of
            # the index it would destroy, and a 39-table schema would silently
            # collapse to whatever was edited last. Pinned by
            # tests/test_index_freshness.py.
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
        "Schema index complete — ds=%s schema=%s: %d table(s) indexed "
        "(%d re-embedded, %d unchanged), %d evicted.",
        datasource_id, schema_name,
        indexed + skipped_unchanged, indexed, skipped_unchanged, evicted,
    )

    # Rebuild the AGE join graph only when something actually moved.
    #
    # _build_age_graph PURGES this datasource+schema's slice and rebuilds it,
    # and its own documented failure mode is that a failed rebuild leaves the
    # slice EMPTY — join hints silently vanish until the next successful
    # index. That was an acceptable risk when indexing was a deliberate,
    # occasional admin action; it is not one to take on every chat message now
    # that this routine is cheap enough to call routinely. Nothing that feeds
    # the graph (table_relationships) can have changed if no document changed
    # and nothing was evicted.
    if force or pending or evicted:
        age_status = await _build_age_graph(ds_uuid, tenant_id, schema_name, db)
    else:
        age_status = "skipped (nothing changed)"

    return {
        # Tables present in the index after this run — NOT the number embedded.
        # Callers and the UI use this as "how much of the schema is queryable",
        # which must not drop to 0 just because a run had nothing to do.
        "indexed_tables":    indexed + skipped_unchanged,
        "reembedded_tables": indexed,
        "skipped_unchanged": skipped_unchanged,
        "evicted_tables":    evicted,
        "age_graph":         age_status,
    }


async def reconcile_index_membership(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    CHEAP. Answer "is the index made of the right tables?" and fix it if not.

    Metadata-DB only - no embedding model, no live datasource connection, no
    AGE. Two SELECTs and a conditional DELETE, all on indexed columns. That is
    what makes it safe to run inline on every question, which is the point: an
    embedding row for a table that should no longer be indexed does not merely
    go unused, it actively competes for the fixed 12 retrieval slots and
    evicts a real business table from the prompt. Measured on this deployment,
    89 undocumented ORBHRM tables were doing exactly that, and the only way to
    clear them was an admin remembering to call POST /index by hand.

    Deliberately MEMBERSHIP, not content freshness. Whether a table's
    description changed is already covered by index_single_table (fired on
    every annotation save) and by the now-incremental index_schema; asking
    that question here would put a multi-way timestamp join on the latency
    path of every chat message to detect something another trigger already
    handles.

    Returns {"evicted", "indexable_count", "embedded_count", "missing"}.
    """
    ds_id_str = str(uuid.UUID(datasource_id))
    params = {"ds_id": ds_id_str, "tid": tenant_id, "schema": schema_name}

    rows = (await db.execute(text(_ANNOTATION_ROWS_SQL), params)).mappings().all()
    # The same Python predicate index_schema uses - not a re-expression of it
    # in SQL, which is how the two would drift apart.
    indexable = {
        r["table_name"] for r in rows
        if is_indexable_table(r["table_description"], r["has_annotated_column"])
    }

    embedded = {
        r[0] for r in (await db.execute(
            text("""
                SELECT table_name FROM m3_table_embeddings
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND schema_name   = :schema
            """),
            params,
        )).all()
    }

    to_evict = embedded - indexable
    evicted = 0
    if to_evict:
        # Only issue the DELETE when there is something to delete. This runs
        # inside the live query's transaction, which then goes on to make
        # several multi-second LLM calls - an unconditional DELETE would take
        # row locks on m3_table_embeddings and hold them for that whole time,
        # on every question, to accomplish nothing.
        result = await db.execute(
            text("""
                DELETE FROM m3_table_embeddings
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND schema_name   = :schema
                  AND table_name    = ANY(:evict)
            """),
            {**params, "evict": sorted(to_evict)},
        )
        evicted = result.rowcount or 0
        await db.flush()
        logger.info(
            "Evicted %d embedding row(s) for ds=%s schema=%s - no longer "
            "indexable (stale, or annotations removed): %s",
            evicted, datasource_id, schema_name, sorted(to_evict),
        )

    return {
        "evicted":         evicted,
        "indexable_count": len(indexable),
        "embedded_count":  len(embedded - to_evict),
        "missing":         sorted(indexable - embedded),
    }


async def ensure_index_fresh(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    The single place the query path keeps its retrieval index honest.

    Called from context_loader (and the SQL-preview path), so it covers socket
    chat, REST /query, resumed conversations AND the external API - every one
    of which routes through the graph. Previously the only automatic trigger
    was the chat page firing POST /index on datasource selection, which misses
    a resumed conversation entirely and cannot cover the external API at all.

    Two tiers, because they have very different costs:
      - membership is always reconciled (cheap, and a stale row actively
        poisons retrieval, so it must never be skipped);
      - embedding runs inline ONLY when there is nothing to retrieve with at
        all, which is the pre-existing behaviour for an unindexed schema. If
        the index is merely incomplete the question proceeds against what is
        already there rather than blocking on Ollama, and the gap is closed by
        the next annotation save or /index call.

    Never raises: table_selector already degrades to an alphabetical listing,
    so a failure here must cost retrieval quality, not the user's question.
    """
    try:
        membership = await reconcile_index_membership(
            datasource_id, schema_name, tenant_id, db
        )
    except Exception as exc:
        logger.warning(
            "Index membership check failed for %s/%s (%s) - proceeding with "
            "the index as-is.", datasource_id, schema_name, exc,
        )
        return {"evicted": 0, "indexed": 0, "status": "check-failed"}

    if membership["indexable_count"] == 0:
        # Fail closed, and say why - the same distinction index_schema draws.
        # Silence here reads as "retrieval is broken" when the real answer is
        # "nothing in this schema has been documented yet".
        logger.warning(
            "No indexable tables for ds=%s schema=%s - none has a description "
            "or any annotated column. Annotate at least one table (or run "
            "AI-assisted generation) before querying this schema.",
            datasource_id, schema_name,
        )
        return {**membership, "indexed": 0, "status": "nothing-indexable"}

    if membership["embedded_count"] == 0 and membership["missing"]:
        # Nothing to retrieve with. Block, exactly as the old
        # `emb_count == 0` auto-index did - the first question on a fresh
        # schema has always paid this, and the alternative is answering it
        # against an empty index.
        logger.info(
            "Schema %s/%s has no usable embeddings - indexing inline.",
            datasource_id, schema_name,
        )
        try:
            result = await index_schema(datasource_id, schema_name, tenant_id, db)
            return {**membership, "indexed": result.get("indexed_tables", 0),
                    "status": "indexed-inline"}
        except Exception as exc:
            logger.warning(
                "Auto-index failed (%s) - proceeding without embeddings.", exc,
            )
            return {**membership, "indexed": 0, "status": "index-failed"}

    if membership["missing"]:
        # Partial index. Usable, so do not make the user wait; just say so.
        logger.info(
            "Schema %s/%s is missing %d table(s) from its index (%s) - "
            "answering with the %d already indexed. They will be picked up by "
            "the next annotation save or /index call.",
            datasource_id, schema_name, len(membership["missing"]),
            membership["missing"][:10], membership["embedded_count"],
        )
        return {**membership, "indexed": 0, "status": "partial"}

    return {**membership, "indexed": 0, "status": "fresh"}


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
        # Same shared index, same strictest setting as index_schema.
        "hide_restricted": hide_restricted_columns(None),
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
              -- Governance — see index_schema's equivalent filter, including
              -- why this one also takes no clearance: same shared index, so
              -- the two must agree exactly.
              AND (NOT :hide_restricted OR sensitivity_tag IS DISTINCT FROM 'restricted')
            ORDER BY column_name
        """),
        params,
    )
    cols = [dict(r) for r in col_result.mappings().all()]

    # FK relationships for this table.
    #
    # DISTINCT + ORDER BY for the same two reasons index_schema's equivalent
    # query carries them, and this path needs them just as much: it runs on
    # every annotation save. table_relationships genuinely holds duplicate rows
    # (measured 38 for 19 distinct relationships on EKYC), each of which
    # renders another identical line in the document's RELATIONSHIPS section;
    # and without an explicit order Postgres may return them differently run to
    # run, which makes needs_reembed() see a changed document for every table
    # with more than one FK and re-embed it pointlessly.
    rel_result = await db.execute(
        text("""
            SELECT DISTINCT from_table, from_column, to_table, to_column
            FROM table_relationships
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND from_table = :tname
            ORDER BY from_table, from_column, to_table, to_column
        """),
        params,
    )
    rels = [dict(r) for r in rel_result.mappings().all()]

    # WIDENED from `not tdesc and not cols` to also cover the case where column
    # ROWS exist but not one of them carries any annotation text.
    #
    # That is exactly the shape reconcile_deviations produces: a stub
    # TableAnnotation with description=NULL plus one ColumnAnnotation per live
    # column, each with annotation=NULL but a real data_type. The old condition
    # saw a non-empty `cols` and indexed the table, whose document then rendered
    # as a bare keyword list — the strongest possible false match for a
    # keyword-shaped question, and measurably displacing real business tables
    # out of the fixed top-12. See index_schema's content-filter comment for the
    # full measurement.
    #
    # Both paths must agree on what "indexable" means, or a single-table save
    # would silently re-introduce a row that a full reindex had just evicted.
    has_annotated_column = any((c.get("annotation") or "").strip() for c in cols)
    if not is_indexable_table(tdesc, has_annotated_column):
        # US 116892 — also reached when this table is now stale (the is_stale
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

    doc_text  = _build_table_document(schema_name, table_name, tdesc, cols, rels)
    head_text = table_heading(schema_name, table_name, tdesc)

    # M9 — factory picks the tenant's chosen embed model + base_url.
    embedder = await get_embeddings(tenant_id=tenant_id, db=db)
    try:
        # BOTH vectors, in ONE call — mirrors index_schema()'s batched
        # `[documents] + [headings]` embed. Two separate awaits would be two
        # HTTP round trips to a shared Ollama host for no benefit.
        #
        # The heading vector is not optional here. This function is the path
        # fired by every annotation save (the BackgroundTask in
        # annotations/router.py), and it previously wrote embedded_text/
        # embedding only — so a table first indexed through a save carried a
        # NULL heading_embedding permanently. The heading channel in
        # select_relevant_tables() EXCLUDES NULL-heading rows rather than
        # ranking them last (correct — a NULL must not be scored), so such a
        # table silently competed on fewer channels than its neighbours until
        # somebody ran a full index_schema by hand.
        both    = await embedder.aembed_documents([doc_text, head_text])
        vec_str = "[" + ",".join(str(v) for v in both[0]) + "]"
        hvec_str = "[" + ",".join(str(v) for v in both[1]) + "]"
        # Recorded so needs_reembed() can see a model change — see migration 027.
        embed_fingerprint = await get_embed_fingerprint(tenant_id=tenant_id, db=db)
    except Exception as exc:
        logger.warning("Embedding failed for %s.%s: %s", schema_name, table_name, exc)
        return False

    await db.execute(
        text("""
            INSERT INTO m3_table_embeddings
                (datasource_id, tenant_id, schema_name, table_name,
                 embedded_text, embedding, heading_text, heading_embedding,
                 embed_model, table_annotation_id)
            VALUES
                (:ds_id, :tid, :schema, :tname, :etext, CAST(:vec AS vector),
                 :htext, CAST(:hvec AS vector), :emodel,
                 (SELECT id FROM table_annotations
                  WHERE datasource_id = :ds_id2 AND schema_name = :schema2
                    AND table_name = :tname2))
            ON CONFLICT (datasource_id, tenant_id, schema_name, table_name)
            DO UPDATE SET
                embedded_text        = EXCLUDED.embedded_text,
                embedding            = EXCLUDED.embedding,
                heading_text         = EXCLUDED.heading_text,
                heading_embedding    = EXCLUDED.heading_embedding,
                embed_model          = EXCLUDED.embed_model,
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
            "htext":  head_text,
            "hvec":   hvec_str,
            "emodel": embed_fingerprint,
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


# ── What gets embedded, and what gets embedded SEPARATELY ────────────────────
#
# Runtime instructions written into annotations ("SPARSELY POPULATED: only 8.6%
# of rows have a value — use X instead") are for the SQL model reading the DDL.
# In an embedding document they are noise AND they are IDENTICAL across tables,
# so they pull every table's vector toward a common centroid. Measured on
# PYEMPMAS: 10.4% of its document was this boilerplate, costing it 3 ranks.
# Ends at the first period that actually ENDS A SENTENCE — one followed by
# whitespace and a capital, or by end of text. Stopping at the first period
# would cut inside "8.6%" or inside ORBHRM."PYEMPMAS"."PYJOINDT", leaving the
# tail of the warning in the document (measured while writing this).
_RUNTIME_INSTRUCTION_RE = re.compile(
    r"SPARSELY POPULATED:.*?\.(?=\s+[A-Z]|\s*$)\s*", re.DOTALL,
)


def strip_runtime_instructions(text_: str) -> str:
    """Annotation text with DDL-only instructions removed, for embedding."""
    return _RUNTIME_INSTRUCTION_RE.sub("", text_ or "").strip()


def table_heading(schema_name: str, table_name: str, table_desc: str) -> str:
    """
    The "what is this table" slice — identity plus description, nothing else.

    Embedded on its own because a single vector over the full document (up to
    17.5k chars of column prose) averages this away: asking for "the employee
    master" ranked PYEMPMAS 24th of 29 on the full document and 1st on this.
    """
    lines = [f"TABLE: {table_name}", f"SCHEMA: {schema_name}"]
    if table_desc:
        lines.append(f"DESCRIPTION: {strip_runtime_instructions(table_desc)}")
    return "\n".join(lines)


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
            # Runtime instructions belong in the DDL, not in the vector —
            # see strip_runtime_instructions().
            annot = strip_runtime_instructions(col.get("annotation") or "")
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

        loop = asyncio.get_event_loop()
        sync_url = settings.database_url.replace("+asyncpg", "")

        # PURGE BEFORE REBUILD — do not remove this, and do not "optimise" it
        # away because build_schema_graph_sync uses MERGE.
        #
        # AGE's MERGE does NOT reliably upsert. Measured on the live shared
        # database: 154 Table vertices for 77 distinct tables (every one
        # duplicated), and 50 JOINS_ON edges that were exact duplicates —
        # identical endpoints AND identical properties. Each reindex had been
        # appending another copy rather than matching the existing one.
        #
        # That is not merely untidy. It BREAKS find_join_paths_sync outright:
        # AGE's variable-length traversal keeps a local vertex cache keyed by
        # id, and a duplicated logical vertex makes it abort the whole query
        # with 'insert_vertex_entry: failed due to duplicate'. The per-pair
        # exception handler there logs at DEBUG and moves on, so the symptom
        # was silent — every join-path lookup for the affected datasource fell
        # back to flat SQL, exactly as if no graph existed. This is the same
        # family of AGE defect as the shortestPath() and path-variable bugs
        # already documented in schema_graph.py, and it is why that module
        # avoids anything cleverer than a plain MATCH.
        #
        # Purging first makes the rebuild idempotent BY CONSTRUCTION instead of
        # relying on MERGE semantics AGE does not honour. Nothing is lost: this
        # function rebuilds every relationship for the (datasource, tenant,
        # schema) it just purged, from table_relationships, which is the single
        # source of truth for that graph. It is the same purge-then-write shape
        # `_purge_stale_graphs` already uses on a connection repoint, and that
        # the knowledge-graph AGE projection uses on every discovery run.
        #
        # FAILURE MODE, deliberately chosen: if the purge succeeds and the
        # rebuild below then fails, this datasource+schema is left with an
        # EMPTY graph slice rather than the previous one. That is the better of
        # the two outcomes. An empty slice makes find_join_paths_sync find
        # nothing and fall through to the flat `table_relationships` query,
        # which is the documented graceful fallback and returns CORRECT data; a
        # surviving stale slice feeds the SQL generator join hints for foreign
        # keys that may no longer exist. The next successful index run restores
        # it either way.
        await loop.run_in_executor(
            None,
            purge_schema_graph_sync,
            sync_url,
            str(ds_uuid),
            tenant_id,
            schema_name,
        )

        result = await loop.run_in_executor(
            None,
            build_schema_graph_sync,
            sync_url,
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

# How deep each retrieval channel looks before fusion. Deeper than top_k on
# purpose: a table that one channel ranks 20th can still win overall if the
# other two rank it highly — which is exactly the PYEMPMAS case (document rank
# 24, heading rank 1).
_CHANNEL_DEPTH = 30

# Reciprocal Rank Fusion constant. 60 is the value from the original RRF paper
# (Cormack et al.) and the usual default: large enough that the difference
# between rank 1 and rank 2 does not dominate, small enough that deep ranks
# contribute little.
_RRF_K = 60

# Lexical channel depth — deliberately SMALLER than _CHANNEL_DEPTH.
#
# A channel that returns almost every table conveys no ordering information:
# every table earns a lexical vote and the fusion's corroboration signal — the
# thing that makes RRF work — flattens out. With 29 indexed tables in ORBHRM,
# depth 30 IS "everything". Measured across a 5..30 sweep on the 34
# required-table observations, 8/10/12 all reach 34/34 while 5 and >=15 give
# 33/34.
#
# The value is MAX_TABLES_IN_CONTEXT rather than the best-scoring 10, and that
# choice is deliberate: it is a constant this module already carries for an
# independent reason and it sits inside the measured plateau, so the depth is
# not a number fitted against the evaluation set. Revisit it as a RATIO of the
# schema's table count when a much larger schema is onboarded — a constant 12
# against 250 tables is a different regime from 12 against 29.
_LEXICAL_DEPTH = MAX_TABLES_IN_CONTEXT

# The two lexical query forms. Module constants rather than inline SQL so the
# safety property below is assertable in a unit test without a database.
#
# AND (the original): plainto_tsquery combines every term with '&', so a
# table's document had to contain ALL of them.
_TSQUERY_AND = "plainto_tsquery('english', :q_text)"

# OR: the same lexemes, combined with '|'.
#
# quote_literal per lexeme is NOT cosmetic. to_tsvector legitimately emits
# url/email tokens containing ':' , and unquoted that is parsed as a WEIGHT
# LABEL — measured, 'http://evil.com/a:b' silently became "'/a':B". No
# exception raised, just a different query than intended.
#
# The lexemes are still produced by to_tsvector, so raw user text is never
# parsed as tsquery syntax and the injection property of the AND form is
# preserved. A question of pure stopwords yields NULL, and '@@ NULL' matches
# nothing — the same empty result the AND form gave, without a NOTICE.
_TSQUERY_OR = (
    "(SELECT string_agg(quote_literal(lex), ' | ') "
    "FROM unnest(tsvector_to_array(to_tsvector('english', :q_text))) AS lex)"
    "::tsquery"
)


def rank_fusion(channels: dict[str, list[str]], *, top_k: int) -> list[str]:
    """
    Reciprocal Rank Fusion over several ranked candidate lists.

    score(table) = SUM over channels of 1 / (_RRF_K + rank_in_that_channel)

    WHY FUSION RATHER THAN PICKING ONE CHANNEL. Measured on ORBHRM, asking
    "How many employees are there in the employee master?":

        whole-document vector   PYEMPMAS rank 24 of 29   (never selected)
        title+description       PYEMPMAS rank  1
        lexical overlap         PYEMPMAS rank  6

    but for "late arrivals by division name", where the match lives in column
    detail rather than the description:

        whole-document vector   PYCODMAS rank  5
        title+description       PYCODMAS rank  9

    Neither channel dominates, so the choice between them cannot be made
    globally. RRF needs no score calibration — cosine similarity and ts_rank_cd
    are not comparable numbers, but their RANKS are — and a table strong in two
    channels beats one that is first in a single channel and absent elsewhere.
    """
    scores: dict[str, float] = {}
    for ranked in channels.values():
        for position, table in enumerate(ranked, start=1):
            scores[table] = scores.get(table, 0.0) + 1.0 / (_RRF_K + position)
    # Ties broken by the document channel's own order, so the result is
    # deterministic rather than dict-insertion dependent.
    document_order = {t: i for i, t in enumerate(channels.get("document") or [])}
    return sorted(
        scores, key=lambda t: (-scores[t], document_order.get(t, len(scores)))
    )[:top_k]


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

    # ── Three channels, fused ────────────────────────────────────────────────
    # Each answers a different question about the same table, and none is right
    # alone — see rank_fusion() and migration 026 for the measurements.
    scope = " AND table_name = ANY(:allowed)" if allowed_tables is not None else ""
    shared: dict[str, Any] = {
        "q_vec": q_vec_str, "ds_id": str(ds_uuid), "tid": tenant_id,
        "schema": schema_name, "k": _CHANNEL_DEPTH,
    }
    if allowed_tables is not None:
        shared["allowed"] = list(allowed_tables)

    async def _channel(name: str, sql: str, extra: Optional[dict] = None) -> list[str]:
        """
        One ranked candidate list. A channel that fails contributes NOTHING
        rather than failing the turn: two channels still fuse into a usable
        ranking, and a missing GIN index or a pre-026 row must not cost the
        user an answer.
        """
        try:
            rows = (await db.execute(text(sql), {**shared, **(extra or {})})).mappings().all()
            return [r["table_name"] for r in rows]
        except Exception as exc:
            logger.warning("Retrieval channel %s unavailable (%s).", name, type(exc).__name__)
            return []

    document = await _channel("document", f"""
        SELECT table_name
        FROM m3_table_embeddings
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{scope}
        ORDER BY embedding <=> CAST(:q_vec AS vector)
        LIMIT :k
    """)

    heading: list[str] = []
    lexical: list[str] = []
    if settings.retrieval_hybrid_enabled:
        # A NULL heading_embedding means the row predates migration 026; those
        # are excluded rather than sorted to one end, where they would pollute
        # the ranking with rows that never competed.
        heading = await _channel("heading", f"""
            SELECT table_name
            FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{scope}
              AND heading_embedding IS NOT NULL
            ORDER BY heading_embedding <=> CAST(:q_vec AS vector)
            LIMIT :k
        """)
        # THE QUESTION'S TERMS ARE OR-ED, NOT AND-ED, AND THAT IS THE CHANNEL.
        #
        # The AND form (plainto_tsquery, still used when the flag is off)
        # required a table's document to contain EVERY term of the question.
        # Measured over the 20 ORBHRM golden questions it returned NOTHING for
        # 11 of them and 0.6 rows on average — the channel was inert on every
        # question longer than a few words, so "three channels fused" was
        # really two channels plus an occasional thumb on the scale. It matters
        # more than it looks: by RRF's arithmetic, merely APPEARING in a third
        # channel at its worst rank (1/90) is worth more than twice the best
        # possible rank improvement inside a channel (1/61 - 1/90), so the few
        # tables that did match got a decisive boost whether or not they were
        # relevant.
        #
        # websearch_to_tsquery was measured as the obvious fix and is NOT one:
        # identical, 11/20, because it ANDs unquoted terms too.
        #
        # MEASURED, recall@12 over the 34 required-table observations:
        #     AND (previous)      32/34    94.1%
        #     OR, depth 30        33/34    97.1%
        #     OR, depth 8/10/12   34/34   100.0%
        # Every OR depth beats AND, which is the robust finding; the 100% rests
        # on the contiguous 8-12 plateau documented at _LEXICAL_DEPTH.
        #
        # Neither form parses the user's text as query syntax — see _TSQUERY_OR
        # for why quote_literal is load-bearing rather than tidy.
        lex_query = (
            _TSQUERY_OR if settings.retrieval_lexical_or_enabled else _TSQUERY_AND
        )
        lexical = await _channel("lexical", f"""
            SELECT table_name
            FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{scope}
              AND to_tsvector('english', coalesce(embedded_text, ''))
                  @@ {lex_query}
            ORDER BY ts_rank_cd(
                to_tsvector('english', coalesce(embedded_text, '')),
                {lex_query}
            ) DESC
            LIMIT :lex_k
        """, {"q_text": question, "lex_k": _LEXICAL_DEPTH})

    selected = rank_fusion(
        {"document": document, "heading": heading, "lexical": lexical}, top_k=top_k,
    )
    logger.info(
        "Table selection: %d tables via fusion (document=%d, heading=%d, lexical=%d) "
        "for: %.80s", len(selected), len(document), len(heading), len(lexical), question,
    )
    # Fusion can only be empty if every channel was, in which case the dense
    # list is empty too — the `or` is belt and braces, not a real path.
    return selected or document[:top_k]


async def get_known_columns(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    table_names:   list[str],
    db:            AsyncSession,
    clearance:     Optional[Clearance] = None,
    question:      Optional[str] = None,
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
              --
              -- This comment described a filter that WAS NEVER HERE. Verified
              -- against git history: the commit that added the clause to the
              -- three sibling queries never added it to this one, so the claim
              -- was aspirational from the first day. The clause below is what
              -- finally makes it true.
              --
              -- MUST receive the same clearance as build_schema_context for
              -- the same request. If they disagree, a cleared user's perfectly
              -- legitimate reference to a restricted column is reported as a
              -- hallucination and the turn fails for a reason nobody can see.
              AND (NOT :hide_restricted OR sensitivity_tag IS DISTINCT FROM 'restricted')
              -- Binary columns: hidden from the DDL, so hidden here too (see
              -- BINARY_COLUMN_TYPE_PATTERN). Same matched-pair rule.
              AND NOT (lower(coalesce(data_type, '')) ~ :binary_type_re)
        """),
        {
            "ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name,
            "tables": table_names,
            "hide_restricted": hide_restricted_columns(clearance),
            "binary_type_re": BINARY_COLUMN_TYPE_PATTERN,
        },
    )
    known: dict[str, set[str]] = {}
    for r in result.mappings().all():
        known.setdefault(r["table_name"], set()).add(r["column_name"])

    # PARITY, and it is load-bearing. This set defines what
    # find_hallucinated_columns treats as legitimate; build_schema_context
    # defines what the model was SHOWN. If pruning applied to one and not the
    # other, a perfectly valid column reference would be reported as a
    # hallucination. Both call the SAME selector with the SAME arguments, so
    # they cannot drift.
    keep = await column_pruner.select_ddl_columns(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, table_names=table_names,
        question=question, db=db,
    )
    if keep is not None:
        known = {
            t: {c for c in cs if c.upper() in keep.get(t.upper(), set())}
            for t, cs in known.items()
        }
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
    clearance:     Optional[Clearance] = None,
    question:      Optional[str] = None,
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
              --
              -- PER-REQUEST clearance, unlike the two index queries: this
              -- output goes to one caller, so a cleared one may see it.
              -- get_known_columns must be called with the same clearance.
              AND (NOT :hide_restricted OR sensitivity_tag IS DISTINCT FROM 'restricted')
              -- Photos / documents / files are never offered to the model —
              -- see BINARY_COLUMN_TYPE_PATTERN. get_known_columns filters the
              -- same way.
              AND NOT (lower(coalesce(data_type, '')) ~ :binary_type_re)
            ORDER BY table_name, column_name
        """),
        {
            "ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name,
            "tables": table_names,
            "hide_restricted": hide_restricted_columns(clearance),
            "binary_type_re": BINARY_COLUMN_TYPE_PATTERN,
        },
    )
    col_annots: dict[str, list[dict]] = {}
    for r in ca_result.mappings().all():
        col_annots.setdefault(r["table_name"], []).append(dict(r))

    # Phase 3. The same selector get_known_columns calls — see the parity note
    # there. None means "show everything", which is the pre-Phase-3 DDL byte
    # for byte.
    keep = await column_pruner.select_ddl_columns(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, table_names=table_names,
        question=question, db=db,
    )
    if keep is not None:
        col_annots = {
            t: [c for c in cs if str(c.get("column_name", "")).upper()
                in keep.get(t.upper(), set())]
            for t, cs in col_annots.items()
        }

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
            -- join_condition carries composite/derived joins verbatim
            -- (migration 025); NULL means the column pair joins with '='.
            SELECT from_table, from_column, to_table, to_column, relationship_type,
                   join_condition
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

    # Initialised here so the union at the bottom is reachable on EVERY path,
    # including the one where AGE raises.
    age_edges: list[dict] = []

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
        age_edges = in_scope
        if in_scope:
            logger.warning(
                "Join paths resolved via Apache AGE: %d edge(s) for tables %s.",
                len(in_scope), table_names,
            )
        else:
            # AGE ran without raising but found no usable edges — the graph is
            # empty for this datasource, or none of the selected tables have a
            # JOINS_ON path between them yet.
            logger.warning(
                "Apache AGE returned no join paths for tables %s — using "
                "table_relationships only.",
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

    # UNION, not fallback. This used to `return in_scope` the moment AGE
    # produced anything, so the flat table_relationships result was consulted
    # only when AGE came back empty or raised.
    #
    # The two sources are not substitutes, they are complementary:
    #   - AGE walks JOINS_ON up to max_hops and returns the SHORTEST path per
    #     pair, then dedup_edges collapses it further — roughly a spanning
    #     tree. Its unique value is MULTI-HOP bridges, which a one-hop SQL
    #     query cannot see at all.
    #   - The flat query returns EVERY direct FK among the selected tables.
    #     Its unique value is completeness at one hop.
    #
    # Preferring AGE therefore threw away real join hints. Measured on a live
    # 12-table selection: AGE 4 edges vs the flat query's 12, for the same
    # tables — and the model only ever saw the 4. That deficit was invisible
    # while AGE was broken (it returned nothing, so the flat result was always
    # used); repairing AGE is what exposed it.
    #
    # The union is a strict superset of either source, so this can only ADD
    # correct hints. dedup_edges collapses the overlap on a
    # direction-agnostic (table, column) key, which is what keeps this from
    # reintroducing the duplicate spam that made pre-dedup logs report 54
    # edges for what was really a handful.
    # An AGE edge knows only its (table, column) pair — the graph carries no
    # join_condition (migration 025) — so a composite join arriving from AGE
    # would render as the equality it explicitly is NOT. Overlay the condition
    # from the relationship rows, which are the source of truth for it, before
    # dedup picks whichever copy it sees first.
    conditions = {
        edge_key(r): r["join_condition"]
        for r in fallback_edges
        if r.get("join_condition")
    }
    if conditions:
        age_edges = [
            {**e, "join_condition": e.get("join_condition") or conditions.get(edge_key(e))}
            for e in age_edges
        ]

    edges = dedup_edges(age_edges + fallback_edges)
    logger.warning(
        "Join paths for tables %s: %d edge(s) — %d from Apache AGE (multi-hop), "
        "%d from table_relationships (direct FKs), %d after dedup.",
        table_names, len(edges), len(age_edges), len(fallback_edges),
        len(edges),
    )
    return edges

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
        # An explicit condition WINS over the column pair. A relationship that
        # carries one is precisely a relationship whose columns do NOT join
        # with '=' (a composite or derived key — migration 025), so rendering
        # the pair instead would hand the model a join that matches nothing.
        if path.get("join_condition"):
            join_lines.append(f"    {path['join_condition']}")
        elif from_col and to_col:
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
        # Measured: "details of <name>" sometimes produced an exact `=` match
        # and found 0 rows for an employee who exists — the stored name carried
        # an extra part (a prefix/title) the user never typed. Word-by-word
        # LIKE matching found them. Scoped to NAMES / free text only: codes,
        # statuses and other fixed values keep exact matching above.
        f"   EXCEPTION — searching by a PERSON'S or ENTITY'S NAME, or any other "
        f"free text the user typed: names are often stored with prefixes, titles, "
        f"middle names or extra parts (e.g. 'MD. KARIM HOSSAIN'), so an exact '=' "
        f"silently finds nothing. Match EACH word of the name separately with LIKE, "
        f"joined by AND: WHERE UPPER(name_col) LIKE '%KARIM%' AND UPPER(name_col) "
        f"LIKE '%HOSSAIN%'. Keep exact '=' for codes, statuses and other fixed values.\n"
        # Measured: "Who had the most absences in 2023?" produced a ranking over
        # EVERY year in the table — the year filter was simply left out — and
        # returned a lifetime total (1,153) as if it were the 2023 figure.
        # A wrong number that looks plausible is worse than an error.
        f"   EVERY FILTER THE QUESTION STATES MUST APPEAR IN THE SQL — especially "
        f"the time period. If the question names a year, month, quarter or date "
        f"range, the WHERE clause must restrict to it, even for a \"top N\" or "
        f"\"who had the most\" ranking.\n"
        # Measured: two employees are named "Mahamudul Hasan" (000352 and
        # 000445). A name filter with a bare aggregate silently adds different
        # people together and reports the sum as one person's figure.
        f"   When an aggregate filters a PERSON by name, GROUP BY that person's "
        f"identifier and name as well, so two people with similar names appear as "
        f"separate rows instead of being added together.\n"
        # Measured twice in one run: "how many days was X present in April" and
        # "how many employees were present on 15 May" both dropped the present
        # flag and counted every row for that person/day (30 instead of 18,
        # 160 instead of 154). The status word IS the question.
        f"   A STATE OR STATUS WORD IN THE QUESTION IS A FILTER — present, absent, "
        f"late, on leave, approved, active, cancelled. Find the column that records "
        f"that state (usually a 0/1 flag or a status code, described in the schema "
        f"above) and put it in the WHERE clause. Counting every row for the person "
        f"or day instead answers a different question.\n"
        # Measured: "who had the most absences in 2023" chose an
        # approval-application table over the daily attendance table whose own
        # description says it is authoritative for counting absent days.
        f"   If a table's description says it is AUTHORITATIVE for this kind of "
        f"question, or says to PREFER it (or to avoid another table), follow that "
        f"instruction — it was written by someone who knows the data.\n"
        # Measured repeatedly: "late arrivals BY DIVISION NAME" grouped by the
        # raw code and answered "DV0310 — 52". The counts were right and the
        # answer was unusable; nobody knows which division DV0310 is. The join
        # it needs is listed under 'Join Relationships' every time.
        f"   NAMES, NOT CODES — if the question asks for a NAME, TITLE or "
        f"DESCRIPTION of something the table stores as a CODE (division, "
        f"designation, grade, branch, status), JOIN the lookup table from "
        f"'Join Relationships' and select the description column. Select the code "
        f"as well if it helps, but never return the code alone when a name was "
        f"asked for.\n"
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
        # RECORD DETAILS — measured: "give me all details on him" against a
        # 116-column employee table produced either SELECT * (which fetched
        # photo BLOBs) or a hand-written list of every column that fell into a
        # repetition loop and was cut off mid-identifier. Neither is a useful
        # answer; a readable profile of the key fields is.
        f"   RECORD DETAILS — for \"all details\", \"everything about\" or \"full "
        f"profile\" of a specific record, select the 15-20 most informative columns: "
        f"identifiers, names, key dates, status, amounts, and the readable "
        f"description of coded columns via their lookup joins. Never SELECT *, never "
        f"list every column of a wide table, never repeat a column.\n"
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