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
import json
import math
import re
import logging
import uuid
from functools import partial
from typing import Any, Mapping, Optional

from langchain_core.messages import BaseMessage, HumanMessage
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.core.config import settings
from app.core.llm_factory import embed_documents_batched, get_embed_fingerprint, get_embeddings
from app.modules.nl_query import column_pruner
# Section registry for the SQL prompt. Imported lazily-safe: prompt_layout
# has no imports of its own beyond typing, so this cannot cycle back here.
from app.modules.nl_query.agent import prompt_layout
from app.modules.nl_query.column_governance import hide_restricted_columns
from app.modules.nl_query.retrieval_errors import metadata_savepoint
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
           t.business_description, t.synonyms, t.grain, t.semantic_role, t.business_domains,
           EXISTS (
               SELECT 1 FROM column_annotations c
                WHERE c.datasource_id = t.datasource_id
                  AND c.tenant_id     = t.tenant_id
                  AND c.schema_name   = t.schema_name
                  AND c.table_name    = t.table_name
                  -- Legacy text OR a structured business description: a
                  -- column documented only through structured metadata is
                  -- documentation too (2026-10-27). column_has_description()
                  -- is the Python twin — keep the two in step.
                  AND (COALESCE(TRIM(c.annotation), '') <> ''
                       OR COALESCE(TRIM(c.business_description), '') <> '')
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
# Structured-only documentation reaches the table document (2026-10-27)
#
# A table or column can be documented ONLY through structured metadata
# (business_description / synonyms) — the Structured metadata editor, the
# curation script and AI generation all write those fields. Before this, the
# table document read the legacy `description` / `annotation` text alone, so
# such a column rendered as a bare name and such a table never became
# indexable at all.
#
# The rule is FALLBACK ONLY: whenever the legacy text exists it is used exactly
# as before, so every existing document stays byte-identical and nothing is
# re-embedded for nothing. Only items that had no legacy text change.
# column_identity() (column_retrieval.py) applies the same precedence in the
# other direction for its own card.
# ─────────────────────────────────────────────────────────────────────────────

def effective_table_description(row: Optional[Mapping]) -> str:
    """A table's description for the document: legacy text, else the
    structured business description. Accepts any mapping (SQL row or dict)
    carrying `description`/`table_description` and `business_description`."""
    if not row:
        return ""
    legacy = row.get("table_description") if "table_description" in row else row.get("description")
    legacy = (legacy or "").strip()
    if legacy:
        return legacy
    return (row.get("business_description") or "").strip()


def column_document_text(col: Mapping) -> str:
    """
    One column's description for the table document and the knowledge-graph
    embedder: the legacy annotation when it has text; otherwise the structured
    business description, plus its synonyms ("Also called: …") so a column
    documented only structurally is still findable by its business names.
    Runtime-instruction markers are stripped either way.
    """
    legacy = strip_runtime_instructions(col.get("annotation") or "")
    if legacy:
        return legacy
    business = strip_runtime_instructions(col.get("business_description") or "")
    if not business:
        return ""
    synonyms = sorted(
        {s.strip() for s in (col.get("synonyms") or []) if isinstance(s, str) and s.strip()},
        key=lambda x: (x.casefold(), x),
    )
    return f"{business} Also called: {', '.join(synonyms)}." if synonyms else business


def column_has_description(col: Mapping) -> bool:
    """Python twin of _ANNOTATION_ROWS_SQL's column test: legacy annotation or
    structured business description, either non-blank."""
    return bool((col.get("annotation") or "").strip()
                or (col.get("business_description") or "").strip())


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
    "delta_lakehouse": "Apache Spark SQL (Delta Lake tables)",
}

# Static notes for non-Oracle engines.
# Oracle notes are built dynamically in build_sql_prompt so the actual
# schema name appears in the example (EKYC."account") rather than a placeholder.
_DB_SQL_NOTES_STATIC: dict[str, str] = {
    "postgresql": (
        "Use PostgreSQL syntax:\n"
        "  - STRING COMPARISONS — for FREE TEXT and LABELS (names, descriptions,\n"
        "    words the user typed) wrap BOTH column and value in UPPER() for\n"
        "    case-insensitive matching.  PostgreSQL string comparisons are\n"
        "    case-sensitive by default.\n"
        "    CORRECT:   WHERE UPPER(productType) = UPPER('conventional')\n"
        "    WRONG:     WHERE productType = 'conventional'\n"
        "               ↑ only matches exact case — 'Conventional' won't match\n"
        "    CODES, STATUSES, FLAGS and IDENTIFIERS (any value the schema documents\n"
        "    as a code or lists in a code domain) are compared EXACTLY, without\n"
        "    UPPER: WHERE status_code = 'A'.\n"
        "  - Row limits: LIMIT N at end of query\n"
        "  - Current datetime: NOW() or CURRENT_TIMESTAMP\n"
        "  - String concat: col1 || col2 or CONCAT(col1, col2)"
    ),
    "mssql": (
        "Use T-SQL (SQL Server) syntax:\n"
        "  - STRING COMPARISONS — for FREE TEXT and LABELS (names, descriptions,\n"
        "    words the user typed) wrap BOTH column and value in UPPER() for\n"
        "    guaranteed case-insensitive matching (default collation may vary).\n"
        "    CORRECT:   WHERE UPPER(productType) = UPPER('conventional')\n"
        "    WRONG:     WHERE productType = 'conventional'\n"
        "               ↑ may match differently depending on collation\n"
        "    CODES, STATUSES, FLAGS and IDENTIFIERS (any value the schema documents\n"
        "    as a code or lists in a code domain) are compared EXACTLY, without\n"
        "    UPPER: WHERE status_code = 'A'.\n"
        "  - Row limits: SELECT TOP N ...  (not LIMIT)\n"
        "  - Current datetime: GETDATE()  (not NOW())\n"
        "  - String concat: CONCAT(col1, col2) or col1 + col2"
    ),
    "mysql": (
        "Use MySQL syntax:\n"
        "  - STRING COMPARISONS — for FREE TEXT and LABELS (names, descriptions,\n"
        "    words the user typed) wrap BOTH column and value in UPPER() for\n"
        "    guaranteed case-insensitive matching (default collation may vary).\n"
        "    CORRECT:   WHERE UPPER(productType) = UPPER('conventional')\n"
        "    WRONG:     WHERE productType = 'conventional'\n"
        "               ↑ may match differently depending on collation\n"
        "    CODES, STATUSES, FLAGS and IDENTIFIERS (any value the schema documents\n"
        "    as a code or lists in a code domain) are compared EXACTLY, without\n"
        "    UPPER: WHERE status_code = 'A'.\n"
        "  - Row limits: LIMIT N at end of query\n"
        "  - Backtick identifiers if column names conflict with MySQL keywords"
    ),
    "delta_lakehouse": (
        "Use Apache Spark SQL syntax:\n"
        "  - STRING COMPARISONS — for FREE TEXT and LABELS (names, descriptions,\n"
        "    words the user typed) wrap BOTH column and value in UPPER() for\n"
        "    case-insensitive matching. Spark string comparisons are case-sensitive.\n"
        "    CODES, STATUSES, FLAGS and IDENTIFIERS are compared EXACTLY, without\n"
        "    UPPER: WHERE status_code = 'A'.\n"
        "  - Row limits: LIMIT N at end of query (never FETCH FIRST)\n"
        "  - Current datetime: current_timestamp(); current date: current_date()\n"
        "  - Date arithmetic: date_add(d, n), date_sub(d, n), datediff(end, start),\n"
        "    add_months(d, n); calendar truncation: date_trunc('MONTH', ts)\n"
        "  - Date formatting: date_format(d, 'yyyy-MM')  (not TO_CHAR)\n"
        "  - String concat: concat(col1, col2) or col1 || col2\n"
        "  - Casts: CAST(x AS DOUBLE); do not use ::type\n"
        "  - Quote identifiers with backticks, never double quotes: a double-quoted\n"
        "    word is a STRING in Spark"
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


async def _refresh_column_index(datasource_id, schema_name, tenant_id, db, *, table_name=None, force=False):
    """An independent savepoint keeps column failures out of table indexing."""
    if not settings.m3_column_index_enabled:
        return {"enabled": False}
    from app.modules.nl_query.column_retrieval import index_columns
    try:
        async with db.begin_nested():
            return await index_columns(datasource_id, schema_name, tenant_id, db,
                                       table_name=table_name, force=force)
    except Exception as exc:
        logger.warning("M3 column index refresh failed: %s", type(exc).__name__)
        return {"enabled": True, "error": type(exc).__name__}


async def index_schema(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
    force:         bool = False,
    include_columns: bool = True,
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

    column_stats = await _refresh_column_index(datasource_id, schema_name, tenant_id, db, force=force) if include_columns else {"enabled": False}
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
        if is_indexable_table(effective_table_description(r), r["has_annotated_column"])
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
            "column_index": column_stats,
            "evicted_tables": evicted,
            "age_graph": f"skipped ({reason})",
        }

    # ── 2. Fetch ALL column annotations for the schema in one query ───────────
    col_result = await db.execute(
        text("""
            SELECT table_name, column_name, annotation,
                   business_description, synonyms,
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
    identity_metadata = {r["table_name"]: dict(r) for r in tables}

    for tbl in tables:
        tname = tbl["table_name"]
        tdesc = effective_table_description(tbl)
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
    existing_headings = {}
    existing_vectors = {}
    if not force:
        try:
            for r in (await db.execute(
                text("""
                    SELECT table_name, embedded_text, embed_model, heading_text,
                           embedding::text AS document_vector, heading_embedding::text AS identity_vector
                    FROM m3_table_embeddings
                    WHERE datasource_id = :ds_id
                      AND tenant_id     = :tid
                      AND schema_name   = :schema
                """),
                params,
            )).mappings().all():
                existing_docs[r["table_name"]]   = r["embedded_text"]
                existing_models[r["table_name"]] = r["embed_model"]
                existing_headings[r["table_name"]] = r["heading_text"]
                existing_vectors[r["table_name"]] = (r["document_vector"], r["identity_vector"])
        except Exception as exc:
            # Fall back to re-embedding everything: correct, just slower. A
            # failure to read the CACHE must never fail the index itself.
            logger.warning(
                "Could not read existing embedding documents for %s (%s) — "
                "re-embedding the whole schema.", schema_name, exc,
            )
            existing_docs   = {}
            existing_models = {}

    desired_headings = {
        name: table_heading(schema_name, name, descriptions[name],
            identity_metadata[name] if settings.retrieval_normalized_table_identity_enabled else None)
        for name in table_names
    }
    document_dirty = {name for name, doc in zip(table_names, doc_texts)
        if force or needs_reembed(doc, existing_docs.get(name), embed_fingerprint, existing_models.get(name))
        or not existing_vectors.get(name, (None, None))[0]}
    identity_dirty = {name for name in table_names
        if force or needs_reembed(desired_headings[name], existing_headings.get(name),
                                  embed_fingerprint, existing_models.get(name))
        or not existing_vectors.get(name, (None, None))[1]}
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

    # ── 5. Embed the changed documents in bounded batches ────────────────────
    # M9 — factory picks the tenant's chosen embed model + base_url.
    vectors: list[list[float]] = []
    heading_vectors: list[list[float]] = []
    headings: list[str] = []
    if pending:
        embedder = await get_embeddings(tenant_id=tenant_id, db=db)
        # The heading is embedded SEPARATELY, in the same job list — see
        # rank_fusion(). Documents first, then headings; `refreshed` below is
        # keyed by (table, channel), so the split across batches is invisible
        # to the caller as long as order is preserved (it is).
        headings = [desired_headings[name] for name, _ in pending]
        jobs = [(name, "document", doc) for name, doc in pending if name in document_dirty]
        jobs += [(name, "identity", desired_headings[name]) for name, _ in pending if name in identity_dirty]
        try:
            # Batched — see llm_factory.embed_documents_batched(). This is up
            # to TWO documents per table (document + heading) for the whole
            # schema, so one request had to embed the lot inside
            # settings.embed_timeout_seconds; past a few hundred tables that
            # aborted the entire index.
            embedded = await embed_documents_batched(embedder, [item[2] for item in jobs])
            if len(embedded) != len(jobs) or any(len(v) != 1024 for v in embedded):
                raise ValueError("embedding provider returned invalid dimensions/count")
            refreshed = {(name, channel): vector for (name, channel, _), vector in zip(jobs, embedded)}
            vectors = [refreshed.get((name, "document")) or json.loads(existing_vectors[name][0])
                       for name, _ in pending]
            heading_vectors = [refreshed.get((name, "identity")) or json.loads(existing_vectors[name][1])
                               for name, _ in pending]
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
    if force or document_dirty or evicted:
        age_status = await _build_age_graph(ds_uuid, tenant_id, schema_name, db)
    else:
        age_status = "skipped (nothing changed)"

    # ── The datasource's business profile ────────────────────────────────────
    # Generated HERE rather than on the chat path, for the same reason embedding
    # is: it is a model call keyed on content that only changes when annotations
    # do, and indexing is already the operation where paying for one is expected.
    # ensure_profile() no-ops when the inventory fingerprint is unchanged, so a
    # repeat index costs nothing, and it swallows its own failures — a profile is
    # wording, and must never fail an index that embedded successfully.
    profiled = False
    try:
        from app.modules.nl_query.datasource_profile import ensure_profile

        profile = await ensure_profile(
            datasource_id=datasource_id, tenant_id=tenant_id,
            schema_name=schema_name, db=db,
        )
        profiled = profile is not None and profile.is_usable()
    except Exception as exc:                       # pragma: no cover - defensive
        logger.info("Datasource profiling skipped (%s: %s).",
                    type(exc).__name__, str(exc)[:120])

    return {
        # Tables present in the index after this run — NOT the number embedded.
        # Callers and the UI use this as "how much of the schema is queryable",
        # which must not drop to 0 just because a run had nothing to do.
        "indexed_tables":    indexed + skipped_unchanged,
        "reembedded_tables": indexed,
        "skipped_unchanged": skipped_unchanged,
        "evicted_tables":    evicted,
        "age_graph":         age_status,
        "profiled":          profiled,
        "column_index":      column_stats,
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
        if is_indexable_table(effective_table_description(r), r["has_annotated_column"])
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
    # Savepoints because this swallows failures: on PostgreSQL a failed statement
    # otherwise leaves the transaction aborted, and every read after this fails.
    try:
        async with metadata_savepoint(db):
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
            async with metadata_savepoint(db):
                result = await index_schema(datasource_id, schema_name, tenant_id, db, include_columns=False)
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

    column_stats = await _refresh_column_index(datasource_id, schema_name, tenant_id, db, table_name=table_name)
    columns_changed = bool(column_stats.get("reembedded_columns") or column_stats.get("evicted_columns"))
    # Table description
    # is_stale filter (US 116892) — see index_schema()'s equivalent comment
    # above: a soft-deleted table/column must stop appearing in the M3
    # embedding context.
    ta_result = await db.execute(
        text("""
            SELECT description, business_description, synonyms, grain, semantic_role, business_domains FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND table_name = :tname
              AND (is_stale = false OR is_stale IS NULL)
            LIMIT 1
        """),
        params,
    )
    row = ta_result.mappings().first()
    tdesc = effective_table_description(row)

    # Column annotations (ALL non-stale columns, not just annotated)
    col_result = await db.execute(
        text("""
            SELECT column_name, annotation, business_description, synonyms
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
    has_annotated_column = any(column_has_description(c) for c in cols)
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
        return columns_changed

    doc_text  = _build_table_document(schema_name, table_name, tdesc, cols, rels)
    head_text = table_heading(schema_name, table_name, tdesc,
        dict(row) if row and settings.retrieval_normalized_table_identity_enabled else None)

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
        embed_fingerprint = await get_embed_fingerprint(tenant_id=tenant_id, db=db)
        stored = (await db.execute(text("""
            SELECT embedded_text, heading_text, embed_model,
                   embedding::text AS document_vector, heading_embedding::text AS identity_vector
            FROM m3_table_embeddings WHERE datasource_id=:ds_id AND tenant_id=:tid
                AND schema_name=:schema AND table_name=:tname
        """), params)).mappings().first()
        doc_dirty = not stored or not stored["document_vector"] or needs_reembed(
            doc_text, stored["embedded_text"], embed_fingerprint, stored["embed_model"])
        head_dirty = not stored or not stored["identity_vector"] or needs_reembed(
            head_text, stored["heading_text"], embed_fingerprint, stored["embed_model"])
        if not doc_dirty and not head_dirty:
            return True
        texts = ([doc_text] if doc_dirty else []) + ([head_text] if head_dirty else [])
        both = await embedder.aembed_documents(texts)
        if len(both) != len(texts) or any(len(v) != 1024 for v in both):
            raise ValueError("embedding provider returned invalid dimensions/count")
        vec_str = json.dumps(both[0]) if doc_dirty else stored["document_vector"]
        hvec_str = json.dumps(both[-1]) if head_dirty else stored["identity_vector"]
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


def table_heading(schema_name: str, table_name: str, table_desc: str,
                  metadata: Optional[dict] = None) -> str:
    """
    The "what is this table" slice — identity plus description, nothing else.

    Embedded on its own because a single vector over the full document (up to
    17.5k chars of column prose) averages this away: asking for "the employee
    master" ranked PYEMPMAS 24th of 29 on the full document and 1st on this.
    """
    lines = [f"TABLE: {table_name}", f"SCHEMA: {schema_name}"]
    # Legacy calls remain byte-identical. Normalized cards contain identity
    # fields only; extended prose/quality/join metadata never enters here.
    if metadata and any((metadata.get(k) or "").strip() if isinstance(metadata.get(k), str) else metadata.get(k) for k in (
        "business_description", "synonyms", "grain", "semantic_role", "business_domains"
    )):
        desc = (metadata.get("business_description") or "").strip() or table_desc
        if desc:
            lines.append(f"BUSINESS DESCRIPTION: {strip_runtime_instructions(desc)}")
        for key, title in (("synonyms", "SYNONYMS"), ("grain", "GRAIN"),
                           ("semantic_role", "ROLE"), ("business_domains", "DOMAINS")):
            value = metadata.get(key)
            if isinstance(value, list):
                value = "\n".join(sorted({x.strip() for x in value if x.strip()}, key=lambda x: (x.casefold(), x)))
            elif isinstance(value, str):
                value = strip_runtime_instructions(value)
            if value:
                lines.append(f"{title}: {value}")
        return "\n".join(lines)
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
            # see strip_runtime_instructions(). Legacy text first, else the
            # structured business description (column_document_text).
            annot = column_document_text(col)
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
        skipped = result.get("skipped_relationships", 0)
        detail = f"; {skipped} invalid relationship(s) skipped" if skipped else ""
        return f"ok ({result['edges']} edges{detail})"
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
    diagnostics: list[dict] | None = None,
    *,
    q_vec_str: str | None = None,
    q_embed_model: str | None = None,
    channel_depth: int | None = None,
    suppress_query_telemetry: bool = False,
    channel_diagnostics: dict | None = None,
) -> tuple[list[str], Optional[str]]:
    """
    Return (top_k table names most semantically relevant to the question,
    the question's embedding vector as a pgvector literal string).

    The vector is returned — not just the table list — so a caller that ALSO
    needs to search a second pgvector-indexed table for the same question
    (B1 code-domain grounding, in table_selector_node) can reuse it instead
    of calling the embedder a second time. It is None on either fallback path
    below (no embeddings indexed yet, or the embed call itself failed) —
    callers must treat that as "skip the second search", not an error.

    allowed_tables: from guards.get_allowed_tables(current_user) — table:{name}:read
    client roles. None means unrestricted. Filtering happens IN the SQL so
    ranking/limiting to top_k happens within the permitted set, not after —
    see table_selector_node (the live-pipeline twin of this function) for
    the same pattern with more detail.
    """
    # New hierarchical callers can reuse one query embedding across table,
    # column, code-domain and retry retrieval. Legacy callers deliberately keep
    # the previous depths and fallback behavior while the experiment is off.
    explicit_options = any(v is not None for v in (q_vec_str, q_embed_model, channel_depth))
    if channel_depth is not None and not 1 <= channel_depth <= 100:
        raise ValueError("channel_depth must be between 1 and 100")
    query_model: str | None = None
    degraded: list[str] = []
    # This additive hook also records failures when no candidate row exists.
    # Per-table traces alone cannot distinguish an empty lexical match from an
    # unavailable index/channel. The existing return tuple stays unchanged.
    if channel_diagnostics is not None:
        channel_diagnostics.clear()
        channel_diagnostics.update(index_available=None, channels={}, degraded=degraded)
    ds_uuid = uuid.UUID(datasource_id)

    count_result = await db.execute(
        text("""
            SELECT COUNT(*) FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name},
    )
    emb_count = count_result.scalar() or 0
    if channel_diagnostics is not None:
        channel_diagnostics["index_available"] = bool(emb_count)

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
        if explicit_options:
            query = """
                SELECT DISTINCT table_name FROM (
                    SELECT table_name FROM table_annotations
                    WHERE datasource_id=:ds_id AND tenant_id=:tid AND schema_name=:schema
                      AND NOT coalesce(is_stale,false)
                    UNION
                    SELECT c.table_name FROM column_annotations c
                    WHERE c.datasource_id=:ds_id AND c.tenant_id=:tid AND c.schema_name=:schema
                      AND NOT coalesce(c.is_stale,false)
                      AND NOT EXISTS (SELECT 1 FROM table_annotations a
                        WHERE a.datasource_id=c.datasource_id AND a.tenant_id=c.tenant_id
                          AND a.schema_name=c.schema_name AND a.table_name=c.table_name AND a.is_stale)
                ) t
            """
        if allowed_tables is not None:
            query += " WHERE table_name = ANY(:allowed)"
            params["allowed"] = list(allowed_tables)
        query += " ORDER BY table_name LIMIT :k"
        result = await db.execute(text(query), params)
        if channel_diagnostics is not None:
            channel_diagnostics["fallback"] = "unindexed_metadata"
        return [row[0] for row in result.all()], None

    try:
        if explicit_options:
            from app.modules.nl_query.retrieval_errors import metadata_savepoint
            async with metadata_savepoint(db):
                query_model = await get_embed_fingerprint(tenant_id=tenant_id, db=db)
            if q_vec_str is not None:
                if q_embed_model != query_model:
                    raise ValueError("reused query embedding has different model provenance")
                vector = json.loads(q_vec_str)
                if not isinstance(vector, list) or len(vector) != 1024 or any(
                    isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                    for v in vector
                ):
                    raise ValueError("reused query embedding must contain 1024 finite numbers")
        if q_vec_str is None:
            # M9 — factory picks the tenant's chosen embed model + base_url.
            if explicit_options:
                async with metadata_savepoint(db):
                    embedder = await get_embeddings(tenant_id=tenant_id, db=db)
            else:
                embedder = await get_embeddings(tenant_id=tenant_id, db=db)
            q_vector  = await embedder.aembed_query(question)
            if explicit_options and (len(q_vector) != 1024 or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                for v in q_vector
            )):
                raise ValueError("query embedding must contain 1024 finite numbers")
            q_vec_str = "[" + ",".join(str(v) for v in q_vector) + "]"
    except Exception as e:
        if explicit_options:
            from app.modules.nl_query.retrieval_errors import RetrievalIndexUnavailable
            if isinstance(e, RetrievalIndexUnavailable):
                raise
        if explicit_options:
            degraded.append("dense_unavailable:" + type(e).__name__)
            q_vec_str = None
            logger.warning("Question embedding unavailable (%s) — lexical retrieval remains active.", type(e).__name__)
        else:
            logger.warning("Question embedding failed (%s) — alphabetical fallback.", e)
            params = {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "k": top_k}
            query = "SELECT table_name FROM m3_table_embeddings WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema"
            if allowed_tables is not None:
                query += " AND table_name = ANY(:allowed)"
                params["allowed"] = list(allowed_tables)
            query += " ORDER BY table_name LIMIT :k"
            result = await db.execute(text(query), params)
            if channel_diagnostics is not None:
                channel_diagnostics["fallback"] = "embedding_failure"
                degraded.append("dense_unavailable:" + type(e).__name__)
            return [row[0] for row in result.all()], None

    # ── Three channels, fused ────────────────────────────────────────────────
    # Each answers a different question about the same table, and none is right
    # alone — see rank_fusion() and migration 026 for the measurements.
    scope = " AND table_name = ANY(:allowed)" if allowed_tables is not None else ""
    shared: dict[str, Any] = {
        "q_vec": q_vec_str, "ds_id": str(ds_uuid), "tid": tenant_id,
        "schema": schema_name, "k": channel_depth or _CHANNEL_DEPTH,
    }
    if allowed_tables is not None:
        shared["allowed"] = list(allowed_tables)
    # Provenance is checked before dense candidate ranking, never after LIMIT.
    dense_scope = " AND embed_model = :query_model" if explicit_options else ""
    if explicit_options:
        shared["query_model"] = query_model
        scope += """
          AND NOT EXISTS (SELECT 1 FROM table_annotations t
              WHERE t.datasource_id=m3_table_embeddings.datasource_id
                AND t.tenant_id=m3_table_embeddings.tenant_id
                AND t.schema_name=m3_table_embeddings.schema_name
                AND t.table_name=m3_table_embeddings.table_name AND coalesce(t.is_stale,false))
          AND (EXISTS (SELECT 1 FROM table_annotations t
              WHERE t.datasource_id=m3_table_embeddings.datasource_id
                AND t.tenant_id=m3_table_embeddings.tenant_id
                AND t.schema_name=m3_table_embeddings.schema_name
                AND t.table_name=m3_table_embeddings.table_name AND NOT coalesce(t.is_stale,false))
            OR EXISTS (SELECT 1 FROM column_annotations c
              WHERE c.datasource_id=m3_table_embeddings.datasource_id
                AND c.tenant_id=m3_table_embeddings.tenant_id
                AND c.schema_name=m3_table_embeddings.schema_name
                AND c.table_name=m3_table_embeddings.table_name AND NOT coalesce(c.is_stale,false)))
        """

    async def _channel(name: str, sql: str, extra: Optional[dict] = None) -> list[str]:
        """
        One ranked candidate list. A channel that fails contributes NOTHING
        rather than failing the turn: two channels still fuse into a usable
        ranking, and a missing GIN index or a pre-026 row must not cost the
        user an answer.
        """
        try:
            if explicit_options:
                # A channel failure must not poison the session for the
                # remaining lexical/exact/graph channels.
                async with db.begin_nested():
                    rows = (await db.execute(text(sql), {**shared, **(extra or {})})).mappings().all()
            else:
                rows = (await db.execute(text(sql), {**shared, **(extra or {})})).mappings().all()
            if channel_diagnostics is not None:
                channel_diagnostics["channels"][name] = {"status": "ok", "count": len(rows)}
            return [r["table_name"] for r in rows]
        except Exception as exc:
            logger.warning("Retrieval channel %s unavailable (%s).", name, type(exc).__name__)
            degraded.append(name + "_unavailable:" + type(exc).__name__)
            if channel_diagnostics is not None:
                channel_diagnostics["channels"][name] = {"status": "unavailable", "error": type(exc).__name__}
            return []

    document = await _channel("document", f"""
        SELECT table_name
        FROM m3_table_embeddings
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{scope}{dense_scope}
        ORDER BY embedding <=> CAST(:q_vec AS vector)
        LIMIT :k
    """) if q_vec_str is not None else []

    heading: list[str] = []
    lexical: list[str] = []
    if settings.retrieval_hybrid_enabled or (explicit_options and q_vec_str is None):
        # A NULL heading_embedding means the row predates migration 026; those
        # are excluded rather than sorted to one end, where they would pollute
        # the ranking with rows that never competed.
        heading = await _channel("heading", f"""
            SELECT table_name
            FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{scope}{dense_scope}
              AND heading_embedding IS NOT NULL
            ORDER BY heading_embedding <=> CAST(:q_vec AS vector)
            LIMIT :k
        """) if q_vec_str is not None else []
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
        """, {"q_text": question, "lex_k": channel_depth or _LEXICAL_DEPTH})

    selected = rank_fusion(
        {"document": document, "heading": heading, "lexical": lexical}, top_k=top_k,
    )
    if diagnostics is not None:
        diagnostics.clear()
        all_fused = rank_fusion({"document":document,"heading":heading,"lexical":lexical},
                                top_k=len(set(document + heading + lexical)))
        ranks = [{name:i for i,name in enumerate(channel,1)} for channel in (document,heading,lexical,all_fused)]
        for name in dict.fromkeys(document + heading + lexical):
            diagnostics.append({"table":name, "dense_rank":None,
                "document_dense_rank":ranks[0].get(name), "identity_dense_rank":ranks[1].get(name),
                "lexical_rank":ranks[2].get(name), "fused_rank":ranks[3].get(name),
                "final_rank":None, "included":False, "reason":"hybrid_candidate",
                **({"query_embed_model":query_model, "degraded":list(degraded)} if explicit_options else {})})
    logger.info(
        "Table selection: %d tables via fusion (document=%d, heading=%d, lexical=%d) "
        "for: %.80s", len(selected), len(document), len(heading), len(lexical),
        "supplemental representation" if suppress_query_telemetry else question,
    )
    # Fusion can only be empty if every channel was, in which case the dense
    # list is empty too — the `or` is belt and braces, not a real path.
    return selected or document[:top_k], q_vec_str


async def get_known_columns(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    table_names:   list[str],
    db:            AsyncSession,
    clearance:     Optional[Clearance] = None,
    question:      Optional[str] = None,
    *,
    context_mode: str | None = None,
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
    mode = _schema_context_mode(context_mode)
    current_scope = "" if mode == "legacy" else """
              AND NOT coalesce(is_stale, false)
              AND NOT EXISTS (SELECT 1 FROM table_annotations t
                  WHERE t.datasource_id=column_annotations.datasource_id
                    AND t.tenant_id=column_annotations.tenant_id
                    AND t.schema_name=column_annotations.schema_name
                    AND t.table_name=column_annotations.table_name AND coalesce(t.is_stale,false))
    """
    ds_uuid = uuid.UUID(datasource_id)
    result = await db.execute(
        text(f"""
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
              {current_scope}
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
    # Applies in EVERY mode since 2026-10-23. It used to be gated on
    # `mode == "legacy"`, which meant the shipped path (selective) never pruned
    # a single column: selective bounds how much ANNOTATION each column gets
    # while deliberately "retaining every visible column's existence", so all
    # ~1,055 column names still rendered and the DDL stayed at 69% of the
    # prompt — measured at 144,029 chars on one case with the flag ON.
    #
    # Reducing prose and dropping a column are different levers, and only the
    # second one shrinks the column COUNT the model has to attend over. Both
    # call sites changed together, which is what preserves the parity invariant
    # described above: what the model is shown and what the hallucination
    # checker accepts still come from one selector with one set of arguments.
    keep = None if mode == "full" or (mode == "selective" and not question) else await column_pruner.select_ddl_columns(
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


# ─────────────────────────────────────────────────────────────────────────────
# ORBHRM accuracy plan — pure helpers for Phases B1/B2 (grounding blocks),
# C1 (data-quality warnings) and C2 (join rules). Unit-tested directly.
# ─────────────────────────────────────────────────────────────────────────────

# Rendering of each data_quality_flag (vocabulary: app/db/models/annotation.py
# DATA_QUALITY_FLAGS). Phrased as an instruction, not a fact, because the
# model's reaction is what matters: do not report these values as real.
_DQ_LABELS: dict[str, str] = {
    "masked_constant": "⚠ MASKED — values are a constant placeholder, NOT real data; do not report or aggregate as fact",
    "stale":           "⚠ STALE — this data stopped being maintained",
    "deprecated":      "⚠ DEPRECATED — superseded; prefer the replacement",
}


def data_quality_warning(flag: Optional[str], note: Optional[str]) -> str:
    """
    Inline DDL warning for a flagged table/column, or "" when unflagged. An
    unknown flag value still yields a generic warning rather than silently
    rendering nothing — the DB CHECK constraint makes that unreachable, but a
    guard rail should not depend on it.
    """
    if not flag:
        return ""
    label = _DQ_LABELS.get(flag, f"⚠ DATA QUALITY ({flag})")
    note = (note or "").strip()
    return f"{label}: {note}" if note else label


def append_grounding_blocks(schema_context: str, code_domain_context: str, resolved_terms_context: str) -> str:
    """
    Append the value-grounding blocks after the DDL. Returns `schema_context`
    UNCHANGED (same object, no added whitespace) when both blocks are empty —
    that identity is what keeps every non-grounded prompt byte-identical.
    """
    blocks = [b.strip("\n") for b in (code_domain_context, resolved_terms_context) if b and b.strip()]
    if not blocks:
        return schema_context
    return schema_context.rstrip("\n") + "\n\n" + "\n\n".join(blocks) + "\n"


def attach_join_rules(edges: list[dict], relationships: list[dict]) -> list[dict]:
    """
    Phase C2 — copy each relationship's `join_condition` onto the matching
    edge, which build_sql_prompt renders in place of the naive
    column-equality line.

    Matching uses the same direction-agnostic (table, column) identity as
    dedup_edges, case-insensitively, because edges have been canonicalised to
    the DDL's casing while relationship rows carry whatever casing
    table_relationships stores. Edges with no condition are returned
    unchanged, so a datasource without any gets exactly the edges it got
    before.

    Overlaps in effect with the AGE-edge overlay inside _get_join_paths
    (which already backfills join_condition from `fallback_edges` onto AGE
    edges missing one, reading the same column) — this function additionally
    covers flat-sourced edges and re-asserts the authoritative value from
    `relationships` unconditionally, which is a no-op whenever the two
    sources already agree. Kept as the single call both AGE- and
    flat-sourced edges pass through, rather than two separate code paths that
    could silently drift.
    """
    def _key(e: dict) -> tuple:
        a = ((e.get("from_table") or "").upper(), (e.get("from_column") or "").upper())
        b = ((e.get("to_table") or "").upper(), (e.get("to_column") or "").upper())
        return tuple(sorted([a, b]))

    rules = {
        _key(r): r["join_condition"].strip()
        for r in relationships
        if (r.get("join_condition") or "").strip()
    }
    if not rules:
        return edges
    out: list[dict] = []
    for edge in edges:
        rule = rules.get(_key(edge))
        out.append({**edge, "join_condition": rule} if rule else edge)
    return out


def _cap_prose(text: str, limit: int) -> str:
    """
    Trim semantic prose to `limit` characters on a word boundary.

    Applied to column annotations and table-level description/semantics blocks,
    which a census showed to be ~98% of the rendered DDL — mean 198 characters
    per column line, with outliers at 1,140 (a column) and 4,015 (one table's
    extended semantics). `limit <= 0` disables the cap, which is what makes the
    change revertible from configuration alone.

    The ellipsis is deliberate: a silently truncated sentence reads as a
    complete one, and the model would treat a half-stated rule as the whole
    rule. A visible marker tells it the text was shortened.
    """
    if limit <= 0 or not text or len(text) <= limit:
        return text
    cut = text[:limit]
    sp = cut.rfind(" ")
    if sp > limit * 0.6:
        cut = cut[:sp]
    return cut.rstrip(" ,;:-") + " …"


def render_join_rule_lines(from_table: str, to_table: str, rule: str) -> list[str]:
    """Indented prompt lines for one join rule (multi-line rules keep their shape)."""
    lines = [f"    -- JOIN RULE {from_table} <-> {to_table} (use exactly; do not simplify to a plain column equality):"]
    lines.extend(f"    {ln.rstrip()}" for ln in rule.strip().splitlines() if ln.strip())
    return lines


def _schema_context_mode(context_mode: str | None) -> str:
    """Resolve one request's experiment override without mutating global flags."""
    # Orchestration owns the immutable flag snapshot for this request. Reading
    # a runtime flag here would let evaluation overrides drift between table
    # selection, generation and validation. Unmodified callers stay legacy.
    mode = context_mode or "legacy"
    if mode not in {"legacy", "selective", "full"}:
        raise ValueError("context_mode must be legacy, selective or full")
    return mode


def _column_detail_targets(
    evidence: dict | list | None,
    columns: dict[str, list[dict]],
    join_paths: list[dict],
    lookup_sources: list[dict],
) -> set[tuple[str, str]]:
    """Bound semantic detail while retaining every visible column's existence.

    Global hits contribute their top 20 and each table its strongest three.
    Structural metadata is additive: keys, temporal fields, trusted join
    endpoints and explicitly declared lookup/display columns always receive
    detail regardless of a question's similarity scores.
    """
    visible = {(t.upper(), str(c["column_name"]).upper()): c
               for t, rows in columns.items() for c in rows}
    by_id = {str(c[k]): pair for pair, c in visible.items()
             for k in ("id", "retrieval_id") if c.get(k) is not None}
    targets: set[tuple[str, str]] = set()

    def pair_for(hit: Any) -> tuple[str, str] | None:
        if isinstance(hit, str):
            if hit in by_id:
                return by_id[hit]
            parts = hit.replace('"', "").split(".")
            return tuple(p.upper() for p in parts[-2:]) if len(parts) >= 2 else None
        if not isinstance(hit, dict):
            return None
        table, column = hit.get("table_name") or hit.get("table"), hit.get("column_name") or hit.get("column")
        if table and column:
            return str(table).upper(), str(column).upper()
        for key in ("column_annotation_id", "column_id", "id", "qualified_name"):
            if hit.get(key) is not None:
                pair = pair_for(str(hit[key]))
                if pair:
                    return pair
        return None

    if isinstance(evidence, list):
        hits, support = evidence, {}
    elif isinstance(evidence, dict):
        hits = next((evidence.get(k) for k in ("columns", "global_hits", "hits", "matched_columns")
                     if isinstance(evidence.get(k), list)), [])
        support = next((evidence.get(k) for k in ("table_columns", "table_support", "supported_columns")
                        if isinstance(evidence.get(k), dict)), {})
    else:
        hits, support = [], {}
    hits = sorted(enumerate(hits), key=lambda item: (
        item[1].get("fused_rank", item[0] + 1) or item[0] + 1 if isinstance(item[1], dict) else item[0] + 1,
        item[0],
    ))
    per_table: dict[str, int] = {}
    for index, (_, hit) in enumerate(hits):
        pair = pair_for(hit)
        if pair not in visible:
            continue
        count = per_table.get(pair[0], 0)
        if index < 20 or count < 3:
            targets.add(pair)
        per_table[pair[0]] = count + 1
    for table, supported in support.items():
        if not isinstance(supported, list):
            continue
        for hit in supported[:3]:
            if isinstance(hit, str) and "." not in hit and hit not in by_id:
                hit = {"table_name": table, "column_name": hit}
            pair = pair_for(hit)
            if pair in visible:
                targets.add(pair)
    for pair, col in visible.items():
        dtype = str(col.get("data_type") or "")
        if col.get("is_primary_key") or col.get("is_foreign_key") or col.get("temporal_role") or (
            str(col.get("semantic_role") or "").casefold() in {"date", "timestamp"}
        ) or re.match(
            r"(?i)^\s*(?:date|timestamp|datetime|smalldatetime)\b", dtype
        ):
            targets.add(pair)
    for edge in join_paths:
        for end in ("from", "to"):
            pair = str(edge.get(end + "_table") or "").upper(), str(edge.get(end + "_column") or "").upper()
            if pair in visible:
                targets.add(pair)
    for source in lookup_sources:
        for key in ("discriminator_column", "code_column", "label_column", "filter_column"):
            pair = str(source.get("table_name") or "").upper(), str(source.get(key) or "").upper()
            if pair in visible:
                targets.add(pair)
    return targets


def _deep_column_annotation(col: dict, *, full: bool) -> str:
    """Render curated semantics without inventing facts or truncating warnings."""
    compact = lambda value: " ".join(str(value).split()) if value is not None else ""
    legacy = compact(col.get("annotation"))
    description = compact(col.get("business_description")) or (legacy if full else _compact_annotation(legacy))
    bits = [description] if description else []
    synonyms = sorted({compact(s) for s in col.get("synonyms") or [] if compact(s)},
                      key=lambda s: (s.casefold(), s))
    if synonyms:
        bits.append("Synonyms: " + ", ".join(synonyms))
    for field, label in (("semantic_role", "Role"), ("unit", "Unit"), ("temporal_role", "Temporal role")):
        if compact(col.get(field)):
            bits.append(label + ": " + compact(col[field]))
    if col.get("value_semantics"):
        bits.append("Value semantics: " + json.dumps(col["value_semantics"], ensure_ascii=False, sort_keys=True))
    extended = compact(col.get("extended_annotation")) or legacy
    if extended and extended != description:
        bits.append("Extended: " + extended)
    return " | ".join(bits)


async def build_schema_context(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    table_names:   list[str],
    db:            AsyncSession,
    engine:        str = "postgresql",   # NEW — controls Oracle identifier quoting
    clearance:     Optional[Clearance] = None,
    question:      Optional[str] = None,
    *,
    column_evidence: dict | list | None = None,
    trusted_join_paths: list[dict] | None = None,
    context_mode: str | None = None,
    diagnostics: dict | None = None,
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
    mode = _schema_context_mode(context_mode)
    hierarchical = mode != "legacy"
    table_metadata: dict[str, dict] = {}
    table_fields = ", business_description, synonyms, grain, semantic_role, business_domains, extended_annotation" if hierarchical else ""
    current_tables = " AND NOT coalesce(is_stale,false)" if hierarchical else ""

    # Convenience: quote an identifier when targeting Oracle.
    def q(name: str) -> str:
        return _oracle_quote(name) if is_oracle else name

    # Fetch table descriptions.
    ta_result = await db.execute(
        text(f"""
            SELECT table_name, description, data_quality_flag, coverage_note{table_fields}
            FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema AND table_name = ANY(:tables)
              {current_tables}
            ORDER BY table_name
        """),
        {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name, "tables": table_names},
    )
    table_descs: dict[str, Optional[str]] = {}
    # Phase C1 — table-level data-quality warnings (stale / deprecated tables).
    table_dq: dict[str, str] = {}
    for r in ta_result.mappings().all():
        table_descs[r["table_name"]] = r["description"]
        if hierarchical:
            table_metadata[r["table_name"]] = dict(r)
        warning = data_quality_warning(r["data_quality_flag"], r["coverage_note"])
        if warning:
            table_dq[r["table_name"]] = warning

    # Fetch column annotations.
    # Only identity/structure and safety annotations are fetched for all
    # columns. Rich normalized metadata is fetched below for permitted targets.
    column_fields = ", c.id, c.temporal_role, c.semantic_role, e.id AS retrieval_id" if hierarchical else ""
    identity_join = """LEFT JOIN m3_column_embeddings e ON e.column_annotation_id=c.id
            AND e.datasource_id=c.datasource_id AND e.tenant_id=c.tenant_id AND e.schema_name=c.schema_name""" if hierarchical else ""
    current_columns = """AND NOT coalesce(c.is_stale,false)
              AND NOT EXISTS (SELECT 1 FROM table_annotations t
                  WHERE t.datasource_id=c.datasource_id AND t.tenant_id=c.tenant_id
                    AND t.schema_name=c.schema_name AND t.table_name=c.table_name AND coalesce(t.is_stale,false))""" if hierarchical else ""
    ca_result = await db.execute(
        text(f"""
            SELECT c.table_name, c.column_name, c.annotation,
                   c.data_type, c.is_nullable, c.is_primary_key, c.is_foreign_key,
                   c.data_quality_flag, c.coverage_note{column_fields}
            FROM column_annotations c
            {identity_join}
            WHERE c.datasource_id = :ds_id AND c.tenant_id = :tid
              AND c.schema_name = :schema AND c.table_name = ANY(:tables)
              -- Governance: restricted columns are omitted from the DDL, so
              -- the model is never told they exist. This is the live-path
              -- twin of the index-time filter above — both are needed,
              -- because an index built before a column was classified would
              -- otherwise keep leaking it until someone reindexed.
              --
              -- PER-REQUEST clearance, unlike the two index queries: this
              -- output goes to one caller, so a cleared one may see it.
              -- get_known_columns must be called with the same clearance.
              AND (NOT :hide_restricted OR c.sensitivity_tag IS DISTINCT FROM 'restricted')
              -- Photos / documents / files are never offered to the model —
              -- see BINARY_COLUMN_TYPE_PATTERN. get_known_columns filters the
              -- same way.
              AND NOT (lower(coalesce(c.data_type, '')) ~ :binary_type_re)
              {current_columns}
            ORDER BY c.table_name, c.column_name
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
    # Applies in EVERY mode since 2026-10-23. It used to be gated on
    # `mode == "legacy"`, which meant the shipped path (selective) never pruned
    # a single column: selective bounds how much ANNOTATION each column gets
    # while deliberately "retaining every visible column's existence", so all
    # ~1,055 column names still rendered and the DDL stayed at 69% of the
    # prompt — measured at 144,029 chars on one case with the flag ON.
    #
    # Reducing prose and dropping a column are different levers, and only the
    # second one shrinks the column COUNT the model has to attend over. Both
    # call sites changed together, which is what preserves the parity invariant
    # described above: what the model is shown and what the hallucination
    # checker accepts still come from one selector with one set of arguments.
    keep = None if mode == "full" or (mode == "selective" and not question) else await column_pruner.select_ddl_columns(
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
    if hierarchical or trusted_join_paths is not None:
        # Upstream graph paths are evidence, never authority. Recheck current
        # relational provenance, column governance and transformed predicates
        # against exactly the tables that receive DDL in this prompt.
        from app.modules.nl_query.trusted_graph import load_trusted_relationships, relationship_key
        authoritative = await load_trusted_relationships(
            datasource_id, schema_name, tenant_id, db,
            allowed_tables=set(table_names), clearance=clearance,
        )
        by_key = {relationship_key(edge): edge for edge in authoritative}
        visible_pairs = {(t.casefold(), str(c["column_name"]).casefold())
                         for t, cols in col_annots.items() for c in cols}
        canon = {t.casefold(): t for t in table_names}
        source_edges = (trusted_join_paths + authoritative) if trusted_join_paths is not None else authoritative
        for edge in source_edges:
            trusted = by_key.get(relationship_key(edge))
            if trusted is None or any(
                (trusted[end + "_table"].casefold(), trusted[end + "_column"].casefold()) not in visible_pairs
                for end in ("from", "to")
            ):
                continue
            join_paths.append({**edge, **trusted,
                "from_table":canon[trusted["from_table"].casefold()],
                "to_table":canon[trusted["to_table"].casefold()],
                "source":edge.get("source", "table_relationships")})
        # Include current direct joins in addition to supplied bridge paths.
        # They are required for the same completeness as the legacy AGE union.
        join_paths = dedup_edges(join_paths)
    elif len(table_names) > 1:
        join_paths = await _get_join_paths(
            table_names, str(ds_uuid), all_relationships,
            tenant_id=tenant_id, schema_name=schema_name,
        )

    lookup_sources: list[dict] = []
    detail_targets: set[tuple[str, str]] = set()
    if hierarchical:
        lookup_sources = [dict(r) for r in (await db.execute(text("""
            SELECT table_name,discriminator_column,code_column,label_column,filter_column
            FROM m3_code_lookup_sources
            WHERE datasource_id=:ds_id AND tenant_id=:tid AND schema_name=:schema
              AND table_name=ANY(:tables)
            ORDER BY table_name,discriminator_column
        """), {"ds_id":str(ds_uuid), "tid":tenant_id, "schema":schema_name, "tables":table_names})).mappings().all()]
        detail_targets = (
            {(t.upper(), str(c["column_name"]).upper()) for t, rows in col_annots.items() for c in rows}
            if mode == "full" else _column_detail_targets(column_evidence, col_annots, join_paths, lookup_sources)
        )
        # Transformed/composite join predicates can refer to additional columns
        # beyond the stored pair. Trusted-rule validation above has checked all
        # references; those extra structural identifiers also need rich detail.
        from app.modules.nl_query.trusted_graph import join_rule_column_pairs
        for edge in join_paths:
            for table, column in join_rule_column_pairs(edge.get("join_condition") or ""):
                detail_targets.add((table.upper(), column.upper()))
        detail_ids = [str(c["id"]) for t, rows in col_annots.items() for c in rows
                      if (t.upper(), str(c["column_name"]).upper()) in detail_targets and c.get("id") is not None]
        if detail_ids:
            detail_rows = (await db.execute(text(f"""
                SELECT c.id,c.business_description,c.synonyms,c.semantic_role,c.unit,
                       c.temporal_role,c.value_semantics,c.extended_annotation
                FROM column_annotations c
                WHERE c.datasource_id=:ds_id AND c.tenant_id=:tid AND c.schema_name=:schema
                  AND c.table_name=ANY(:tables) AND c.id=ANY(CAST(:detail_ids AS uuid[]))
                  AND (NOT :hide_restricted OR c.sensitivity_tag IS DISTINCT FROM 'restricted')
                  AND NOT (lower(coalesce(c.data_type,'')) ~ :binary_type_re)
                  {current_columns}
            """), {"ds_id":str(ds_uuid), "tid":tenant_id, "schema":schema_name, "tables":table_names,
                   "detail_ids":detail_ids, "hide_restricted":hide_restricted_columns(clearance),
                   "binary_type_re":BINARY_COLUMN_TYPE_PATTERN})).mappings().all()
            details = {str(r["id"]):dict(r) for r in detail_rows}
            for rows in col_annots.values():
                for col in rows:
                    col.update(details.get(str(col.get("id")), {}))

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
            lines.append("-- Description: "
                         + _cap_prose(str(tdesc), settings.ddl_table_prose_max_chars))
        if hierarchical:
            metadata = table_metadata.get(tname, {})
            for field, label in (("business_description", "Business description"),
                                 ("grain", "Grain"), ("semantic_role", "Role"),
                                 ("extended_annotation", "Extended table semantics")):
                if metadata.get(field):
                    lines.append("-- " + label + ": " + _cap_prose(
                        " ".join(str(metadata[field]).split()),
                        settings.ddl_table_prose_max_chars))
            for field, label in (("synonyms", "Synonyms"), ("business_domains", "Domains")):
                values = sorted({s.strip() for s in metadata.get(field) or [] if s.strip()}, key=lambda s:(s.casefold(),s))
                if values:
                    lines.append("-- " + label + ": " + ", ".join(values))
        # Phase C1 — a stale/deprecated/masked table is announced right under
        # its description, before any column, so the model reads the warning
        # before it decides to aggregate over the table. Absent for every
        # unflagged table, which therefore renders exactly as before.
        if tname in table_dq:
            lines.append(f"-- {table_dq[tname]}")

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

                if hierarchical:
                    pair = tname.upper(), str(col["column_name"]).upper()
                    annot = _deep_column_annotation(col, full=mode == "full") if pair in detail_targets else ""
                    # Cap the SEMANTIC text only. Runtime instructions and the
                    # data-quality warning are prefixed below, after this, so
                    # neither can be truncated away by the budget.
                    annot = _cap_prose(annot, settings.ddl_column_annotation_max_chars)
                    # Sparse-population guardrails are runtime instructions,
                    # independent of semantic relevance. Keep them even for a
                    # compact-only column rather than losing a safety warning.
                    runtime_warnings = " ".join(m.group(0).strip() for m in _RUNTIME_INSTRUCTION_RE.finditer(col.get("annotation") or ""))
                    if runtime_warnings and runtime_warnings not in annot:
                        annot = f"{runtime_warnings} | {annot}" if annot else runtime_warnings
                else:
                    annot = _cap_prose(_compact_annotation(col.get("annotation", "")),
                                       settings.ddl_column_annotation_max_chars)
                # Phase C1 — prefix a data-quality warning (e.g. "⚠ MASKED:
                # constant 1 for every row") to the annotation. It is placed
                # BEFORE the compacted annotation so the 240-char annotation
                # cap can never truncate it away, and folded into `comment`
                # so the column line's layout is unchanged for unflagged
                # columns.
                dq_warn  = data_quality_warning(col.get("data_quality_flag"), col.get("coverage_note"))
                if dq_warn:
                    annot = f"{dq_warn} | {annot}" if annot else dq_warn
                comment  = f"  -- {annot}" if annot else ""
                col_lines.append(f"    {col_name} {type_str}{flag_str}{comment}")
            lines.append(",\n".join(col_lines))
        else:
            lines.append("    -- (no column annotations — add via M2 Data Dictionary)")
        lines.append(");\n")

    rendered = "\n".join(lines)
    if diagnostics is not None:
        visible_count = sum(len(rows) for rows in col_annots.values())
        deep_count = sum((t.upper(), str(c["column_name"]).upper()) in detail_targets
                         for t, rows in col_annots.items() for c in rows) if hierarchical else visible_count
        diagnostics.update({"mode":mode, "characters":len(rendered),
            "estimated_tokens":(len(rendered) + 3) // 4,
            "visible_column_count":visible_count, "deep_column_count":deep_count,
            "compact_only_column_count":visible_count-deep_count,
            "join_edge_count":len(join_paths), "complete_visible_columns":keep is None})
    return rendered, join_paths


async def _get_join_paths(
    table_names:   list[str],
    datasource_id: str,
    sql_fallback:  list[dict],
    *,
    tenant_id: str | None = None,
    schema_name: str | None = None,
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
            None, partial(find_join_paths_sync,
            settings.database_url.replace("+asyncpg", ""),
            datasource_id, table_names, tenant_id=tenant_id, schema_name=schema_name),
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
        # A4 — tag provenance for the retrieval trace (pure metadata; the
        # prompt renderer ignores this key).
        age_edges = [{**edge, "source": "age"} for edge in in_scope]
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
    fallback_edges = [
        {**c, "source": "flat"}
        for c in (_canonicalize(r) for r in sql_fallback) if c is not None
    ]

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
    # Phase C2 — attach human-authored join rules. Done AFTER the union so an
    # AGE edge for a relationship that carries a rule gets the rule too (AGE
    # never stores free text — see attach_join_rules).
    edges = attach_join_rules(edges, sql_fallback)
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

_DDL_TABLE_HEADER_RE = re.compile(r"^-- Table: (?P<name>.+?)\s*$")
_DDL_COLUMN_RE = re.compile(r'^    (?P<q>"?)(?P<col>[^"\s,]+)(?P=q)\s+(?P<rest>.*)$')


def primary_keys_from_schema_context(schema_context: str) -> dict[str, set[str]]:
    """
    {table casefold: {primary-key column casefold}} read back from the DDL
    that build_schema_context RENDERED (its `PRIMARY KEY` column flags).

    Lives beside the renderer because it reads that exact format:
    `-- Table: <schema>.<table>` headers and `    <col> <type>[ PRIMARY KEY]…
    [  -- comment]` column lines. The comment is split off first, so a
    description that happens to say "primary key" never counts. Pure.

    Used by the semantic critic for the Cartesian single-row exemption and the
    trimmed-section key columns — the same metadata the model was shown, so
    nothing is inferred that the prompt did not state. A table without
    rendered PK flags is simply absent (callers then fail safe).
    """
    keys: dict[str, set[str]] = {}
    table: str | None = None
    for line in (schema_context or "").splitlines():
        header = _DDL_TABLE_HEADER_RE.match(line)
        if header:
            table = header.group("name").rsplit(".", 1)[-1].strip().strip('"').casefold()
            continue
        if table is None:
            continue
        parsed = parse_ddl_column_line(line)
        if parsed and parsed[1]:
            keys.setdefault(table, set()).add(parsed[0].casefold())
    return keys


def parse_ddl_column_line(line: str) -> tuple[str, bool] | None:
    """
    (column name, is primary key) for one rendered DDL column line, else None.
    The inline `  -- comment` is split off first so its text never counts as
    a flag. Shared by primary_keys_from_schema_context and the critic's
    trimmed sections, so both read the renderer's format the same way.
    """
    col = _DDL_COLUMN_RE.match(line or "")
    if not col:
        return None
    head = col.group("rest").split("  -- ", 1)[0]
    return col.group("col"), "PRIMARY KEY" in head


def render_join_block(join_paths: list[dict], schema_name: str, engine: str = "postgresql") -> str:
    """
    The "Join Relationships" block of the SQL prompt, exactly as
    build_sql_prompt renders it. Extracted (2026-10-18) so the generator's
    prompt-composition log can measure the block's size without re-parsing
    the prompt; build_sql_prompt calls this same function, so the two can
    never disagree. Pure.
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
        if path.get("join_condition") and from_col and to_col:
            # Phase C2 — a human-authored join condition REPLACES the naive
            # `from.col = to.col` line: for a transformed join (composite code
            # concatenation, company-code trap) that line is actively wrong.
            # Multi-line via render_join_rule_lines (keeps the rule's own
            # line breaks and a leading comment identifying which relationship
            # it belongs to) rather than main's single f-string append — a
            # composite ORBHRM rule is itself multi-line.
            join_lines.extend(render_join_rule_lines(from_tbl, to_tbl, path["join_condition"]))
        elif path.get("join_condition"):
            # No from/to column names to label the comment with (shouldn't
            # happen in practice — every relationship row has both — but keep
            # the plain rendering as a fallback rather than silently dropping
            # a condition that has no columns to pair it with).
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
    return join_block


def build_sql_prompt(
    question:            str,
    schema_name:         str,
    schema_context:      str,
    join_paths:          list[dict],
    sql_model:           str,
    engine:              str = "postgresql",
    conversation_history: str = "",
    dialect_syntax:      str = "",
    dialect_rules:       str = "",
    # ── v2-layout inputs ─────────────────────────────────────────────────────
    # Under `legacy` these blocks are prepended/appended by sql_generator and
    # this function never sees them, so they default to "". A v2 layout needs
    # them HERE because only the registry knows where each section belongs.
    layout:          str = "legacy",
    grounding:       str = "",
    glossary:        str = "",
    few_shot:        str = "",
    known_mistakes:  str = "",
    retry_blocks:    str = "",
    code_domain_context:  str = "",
    resolved_terms_context: str = "",
    query_rules_context:  str = "",
) -> str:
    """
    Assemble the final LLM prompt for SQL generation.

    query_rules_context (datasource query rules, app/modules/query_rules/):
    the pre-rendered "### DATA SOURCE RULES" block from table_selector_node.
    Rendered AFTER the schema DDL, the join relationships and the dialect
    notes/rules, and immediately BEFORE the conversation history and the
    question — as close to the question as each template allows, where a
    multi-clause business convention is least likely to be lost in a long
    schema. Deliberately NOT in the prepended few-shot / known-mistakes /
    glossary area: those are generic guidance, a rule is a definition the
    question depends on. Empty (every datasource without rules) inserts
    nothing, so the prompt is byte-identical to before.

    code_domain_context / resolved_terms_context (Phase B1/B2, value
    grounding): pre-rendered "### CODE DOMAINS" and "### RESOLVED BUSINESS
    TERMS" blocks from table_selector_node. They are appended directly after
    the DDL — i.e. before the join relationships — in EVERY model template,
    by extending the one `schema_context` value all five templates already
    interpolate. When both are empty (any datasource without grounding
    metadata) `schema_context` is not touched, so the prompt is byte-identical
    to the pre-grounding prompt.

    conversation_history: pre-formatted output of format_conversation_history()
    (empty string if this is the first turn) — inserted right before the
    current question so a follow-up like "give me the count of all" is
    generated as a refinement of the previous turn's SQL, not a fresh,
    context-free query.

    Oracle joins and identifiers preserve the selected schema's DDL spelling.
    Engine syntax notes must not assert datasource-specific casing or business
    rules: uppercase and quoted mixed/lowercase schemas are both supported.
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
    # Value grounding goes right after the DDL. See the docstring.
    schema_context = append_grounding_blocks(schema_context, code_domain_context, resolved_terms_context)

    join_block = render_join_block(join_paths, schema_name, engine)

    # ── Database display name + SQL dialect notes ─────────────────────────────
    db_flavor = _DB_DISPLAY_NAMES.get(engine, engine.upper())

    if is_oracle:
        # Identifier case comes from the selected datasource DDL. Oracle
        # schemas can contain uppercase or quoted mixed/lowercase names; an
        # engine-wide prompt cannot truthfully assert one creation convention.
        sql_notes = (
            "Use Oracle SQL syntax. Engine syntax rules:\n"
            "  - Copy schema, table and column names exactly as shown in the DDL.\n"
            "    Double-quoted identifiers preserve case; unquoted identifiers\n"
            "    are folded to uppercase. Do not change case inside quotes.\n"
            "  - Use the schema-qualified table names shown in the DDL.\n"
            "  - Row limits: FETCH FIRST N ROWS ONLY (not LIMIT).\n"
            "  - Current date/time: SYSDATE or CURRENT_TIMESTAMP (not NOW()).\n"
            "  - Date truncation: TRUNC(date_column) (not DATE_TRUNC).\n"
            "  - String concatenation: a || b; CONCAT accepts exactly two arguments.\n"
            "  - Use the documented flag values and data types; do not assume\n"
            "    that numeric flags are BOOLEAN columns.\n"
            "  - Use ANSI JOIN syntax. Join keys, lookup discriminators and\n"
            "    business filters come from this datasource's schema annotations\n"
            "    and documented relationships, not from generic Oracle syntax.\n"
            "Oracle patterns (use only when equivalent):\n"
            "- Enumerate days only when required: SELECT DATE 'yyyy-mm-dd' + LEVEL - 1 AS d FROM DUAL CONNECT BY LEVEL <= n. Never CONNECT BY over table rows.\n"
            "- Filter large event tables by half-open ranges on raw dates; pre-aggregate at the required grain before joining.\n"
            "- Use EXISTS / NOT EXISTS for existence; avoid applying date functions inside large correlated scans. Never remove a condition to make a query faster.\n"
        )
    else:
        sql_notes = _DB_SQL_NOTES_STATIC.get(engine, "")

    # ── Per-datasource dialect (Alembic 0025) ─────────────────────────────────
    # Two fields, two destinations, deliberately not merged:
    #
    #   dialect_syntax  APPENDS to the engine block above. An engine has one
    #                   syntax; a deployment can still have a local convention
    #                   the engine does not imply (identifier casing is the
    #                   motivating case). It appends rather than replaces so a
    #                   datasource cannot silently lose the engine rules.
    #
    #   dialect_rules   gets its OWN section. Business vocabulary — what
    #                   "approved" means, which column actually holds the leave
    #                   type, which table must not be answered from — is not
    #                   SQL syntax, and filing it under a heading that says
    #                   "Dialect Notes" buries it where neither a reader nor
    #                   the model expects to find it.
    #
    # Both are empty for every datasource with no curated row, which is why
    # this costs nothing until somebody writes one.
    if dialect_syntax:
        sql_notes = f"{sql_notes}\n{dialect_syntax}" if sql_notes else dialect_syntax

    notes_block = f"\n### SQL Dialect Notes\n{sql_notes}\n" if sql_notes else ""

    # Placed AFTER the join block and BEFORE the numbered RULES: these are
    # facts about the data, so they belong next to the schema they describe,
    # and ahead of the instructions that tell the model what to do with it.
    dialect_block = (
        f"\n### Datasource Rules — {schema_name}\n"
        f"These are curated facts about THIS database. They override any\n"
        f"assumption a column or table name would otherwise suggest.\n"
        f"{dialect_rules}\n"
    ) if dialect_rules else ""

    # ── Rules ─────────────────────────────────────────────────────────────────
    if is_oracle:
        rule2 = (
            f"2. Only use the tables listed in the manifest above.  "
            f"Write ALL identifiers in double quotes as shown in the DDL: "
            f"{schema_name}.\"tablename\".\"columnname\".  "
            f"Preserve the exact identifier spelling and case shown in the DDL."
        )
    else:
        rule2 = (
            f"2. Only use tables and columns listed in the schema above.  "
            f"Use the EXACT schema-qualified names as shown in the DDL "
            f"(e.g. {schema_name}.tablename).  NEVER invent table names."
        )

    # Query rules (DATA SOURCE RULES block). Rule 3's wording depends on them:
    # a rule may express a condition against a listed table with EXISTS / NOT
    # EXISTS, which needs no declared relationship — and the plain "ONLY the
    # relationships under 'Join Relationships'" wording forbade exactly that
    # (measured 2026-10-18: rule clauses were dropped). Without rules the old
    # wording is kept byte for byte.
    rules_text = (query_rules_context or "").strip()
    if rules_text:
        rule3 = ("3. Join tables ONLY using the relationships under 'Join Relationships', "
                 "an explicit JOIN PATTERN documented on a schema column, "
                 "or with a condition an applicable datasource query rule gives (for example EXISTS / "
                 "NOT EXISTS against a listed table, which needs no declared relationship).")
    else:
        rule3 = ("3. Join tables ONLY using the relationships under 'Join Relationships' "
                 "or an explicit JOIN PATTERN documented on a schema column.")

    rules = (
        f"RULES — follow these exactly:\n"
        f"1. Generate ONLY a SELECT statement.  "
        f"No INSERT, UPDATE, DELETE, DROP, CREATE, or any write operation.\n"
        f"{rule2}\n"
        f"{rule3}\n"
        # 4a (2026-10-18): this rule said to wrap ALL string comparisons in
        # UPPER() while the exception below said to keep exact '=' for codes —
        # a contradiction. Observed in generated SQL: UPPER('200'),
        # UPPER('ST004'), UPPER(TO_CHAR(...)). UPPER() is now scoped to free
        # text and labels; codes / statuses / flags / identifiers are exact.
        # (Checked first: no EKYC golden SQL wraps a documented code in UPPER.)
        f"4. STRING FILTERS — for FREE TEXT and LABELS (names, descriptions, words the "
        f"user typed), wrap BOTH the column and the literal value in UPPER() so "
        f"'conventional', 'Conventional' and 'CONVENTIONAL' all match: "
        f"WHERE UPPER(productType) = UPPER('conventional'). CODES, STATUSES, FLAGS and "
        f"IDENTIFIERS — and any value the schema documents as a code or lists in a code "
        f"domain — are compared EXACTLY, without UPPER: WHERE status_code = 'A'.\n"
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
        # Executable guessed codes caused 336 resigned employees to become 0.
        f"   LOOKUP CODES — never guess the code for a natural-language label "
        f"such as resigned or annual leave. Resolve the label using its documented "
        f"lookup join/subquery, including any discriminator/composite-key rule. "
        f"Only compare directly to a code when the user explicitly supplied it.\n"
        # COUNT(applications) ranks frequency, not time taken. Explicitly state
        # the default measure rather than making a complete question ambiguous.
        f"   MOST LEAVE — 'who took most leave in a year' means greatest total "
        f"leave duration, not most applications. Use approved/effective dates when "
        f"the schema distinguishes approved leave from requested leave. Without "
        f"an authoritative days field, sum inclusive calendar days overlapping "
        f"the requested period (clip each interval to that period's boundaries). "
        f"All leave types are included unless the user specifies one. "
        f"COUNT records only when the user asks for the number of applications.\n"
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
        # Measured 2026-11-29 on public benchmarks (eval/benchmark/2026-11-29):
        # the model wrapped percentages and ratios in ROUND(..., 2) that no
        # question asked for in 7 of 69 cases; 5 of them were otherwise
        # correct and failed only on the rounding. Rounding is presentation —
        # the result table and chart format numbers for display — while a
        # rounded value is a different number to anything that consumes it.
        f"9. NUMERIC PRECISION — return computed values (percentages, ratios, "
        f"averages, differences) at full precision. Do NOT wrap them in ROUND, TRUNC "
        f"or a cast to fewer decimal places unless the question explicitly asks for "
        f"rounding or a number of decimal places.\n"
        f"10. Output ONLY the complete SQL query — no explanation, no markdown "
        f"fences, no preamble."
    )

    history_block = (
        f"\n### Conversation So Far\n{conversation_history}\n" if conversation_history else ""
    )
    # Datasource query rules: placed directly BEFORE history_block in every
    # template below — after schema, joins and dialect notes, closest to the
    # question (see the docstring). "" when no rule applies -> byte-identical.
    # rules_text is computed above, beside rule 3 (whose wording depends on it).
    # The sentence after the block (2026-10-18) tells the model the rule
    # tables are present and that a rule's conditions are all required:
    # measured, the model applied 1-2 clauses of a multi-clause rule and
    # dropped the rest — a different one each time. Only with rules.
    rules_block = (
        f"\n{rules_text}\n"
        "Every table a rule needs is listed in the schema above. When a rule bears on "
        "the question, all of its conditions are required, not optional.\n"
        if rules_text else ""
    )

    # ── Model-specific prompt formats ─────────────────────────────────────────

    # Keep the measured leave-duration contract next to the final request, not
    # buried among a large DDL and examples of COUNT(application) queries.
    task_focus = ""
    if (re.search(r"\b(?:took|taken|used|availed)\b.*\bmost\b.*\bleave\b", question, re.I)
            and not re.search(r"\b(?:applications|requests|records|times|balance)\b", question, re.I)):
        duration_hint = ("Use SUM(GREATEST(0, LEAST(end_date, period_end) - "
                         "GREATEST(start_date, period_start) + 1)), with real schema column names. "
                         if is_oracle else "Use this engine's date-duration functions to sum nonnegative "
                         "inclusive calendar days clipped to the requested boundaries. ")
        task_focus = ("REQUEST MEASURE: Rank by SUM of approved/effective leave days, not COUNT of "
                      "applications. If dates define duration, clip each interval to the requested "
                      "period before summing inclusive calendar days. " + duration_hint +
                      "Use the request's actual boundaries (a whole year only when a whole year was requested). "
                      "The zero clamp is necessary: "
                      "non-overlapping intervals must contribute zero, never negative days. "
                      "A leave type is optional; filter it only if the request specifies one.\n")

    # ── v2 layouts: render named sections, let the registry order them ──────
    #
    # `legacy` falls through to the model-specific templates below UNCHANGED.
    # Those interleave blocks with varying separators, so a uniform join could
    # not reproduce them; keeping the old path makes byte-identity true by
    # construction rather than by a hand-rewritten template that might be
    # subtly wrong. The v2 sections reuse the exact strings computed above, so
    # an A/B between layouts varies ORDER ONLY.
    if layout != prompt_layout.LEGACY:
        sections = {
            prompt_layout.ROLE_TASK: (
                f"You are a {db_flavor} SQL expert.\n"
                "Generate ONE SQL SELECT statement that answers the question below."
            ),
            prompt_layout.DIALECT:          notes_block,
            prompt_layout.CORE_RULES:       rules,
            prompt_layout.SCHEMA:           f"### Database Schema (schema: {schema_name})\n{schema_context}",
            prompt_layout.JOINS:            f"### Join Relationships\n{join_block}",
            prompt_layout.GROUNDING:        grounding,
            prompt_layout.GLOSSARY:         glossary,
            prompt_layout.EXAMPLES:         few_shot,
            prompt_layout.MISTAKES:         known_mistakes,
            prompt_layout.DATASOURCE_RULES: dialect_block + rules_block,
            prompt_layout.HISTORY:          history_block,
            prompt_layout.TASK_FOCUS:       task_focus,
            prompt_layout.QUESTION:         f"### Question\n{question}\n\n### Answer\nSQL QUERY:",
            prompt_layout.RETRY:            retry_blocks,
        }
        if layout == "context_v3":
            from app.modules.nl_query.agent.sql_prompt_contract import datasource_guidance
            sections[prompt_layout.ROLE_TASK] = "### Generation Task\nUse the authorized evidence below to answer the resolved question."
            sections[prompt_layout.DATASOURCE_RULES] = datasource_guidance(schema_name, dialect_rules, rules_text)
        if layout == "v2b":
            sections[prompt_layout.REMINDER] = prompt_layout.build_reminder(db_flavor)
        return prompt_layout.assemble(sections, layout)

    if "sqlcoder" in sql_model.lower():
        return (
            f"### Task\n"
            f"{task_focus}"
            f"Generate a SQL query to answer [QUESTION]: {question}\n\n"
            f"### Database Schema\n"
            f"The query will run on a {db_flavor} database "
            f"(schema: {schema_name}) with the following tables:\n\n"
            f"{schema_context}\n"
            f"### Join Relationships\n"
            f"{join_block}\n"
            f"{notes_block}"
            f"{dialect_block}"
            f"### {rules}\n"
            f"{rules_block}"
            f"{history_block}\n"
            f"### Answer\n"
            f"{task_focus}"
            f"Given the database schema, here is the complete SQL query that "
            f"answers [QUESTION]: {question}\n"
        )

    if "codellama" in sql_model.lower():
        return (
            f"[INST] You are a {db_flavor} SQL expert.\n"
            f"Generate a complete, valid SELECT query for the following question.\n\n"
            f"{task_focus}"
            f"Question: {question}\n\n"
            f"Database schema ({db_flavor}, schema: {schema_name}):\n"
            f"{schema_context}\n"
            f"Join relationships:\n{join_block}\n"
            f"{notes_block}"
            f"{dialect_block}"
            f"{rules}\n"
            f"{rules_block}"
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
            f"{dialect_block}"
            f"{rules_block}"
            f"{history_block}"
            f"{task_focus}Question: {question}\n"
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
            f"{dialect_block}"
            f"{rules_block}"
            f"{history_block}"
            f"{task_focus}Question: {question}\n"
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
        f"{dialect_block}"
        f"{rules}\n"
        f"{rules_block}"
        f"{history_block}\n"
        f"{task_focus}QUESTION: {question}\n\n"
        f"SQL QUERY:\n"
    )
