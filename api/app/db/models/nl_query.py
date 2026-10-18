"""
api/app/db/models/nl_query.py
─────────────────────────────
SQLAlchemy ORM models for M3 — NL-to-SQL.

Three tables:
  M3TableEmbedding      — pgvector embeddings of table descriptions (one per table).
  NLQueryHistory        — append-only audit log of every processed NL query.
  NLQueryExamples  — curated, hand-picked few-shot examples per datasource+schema.

Note: vector columns use raw text representation ("[0.1,0.2,...]") because
we execute all pgvector operations via text() SQL to avoid requiring the
pgvector SQLAlchemy extension at ORM definition time.  The column is mapped
as Text here; actual vector math happens in context_builder.py via text().
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TIMESTAMP,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class M3TableEmbedding(Base):
    """
    One row per indexed table for a datasource + schema.

    The `embedding` column stores the pgvector as a Python string
    ("[0.1,0.2,...]").  We never read it back through the ORM — all
    similarity queries go through raw SQL (text()) to use the <=> operator.
    """

    __tablename__ = "m3_table_embeddings"

    __table_args__ = (
        UniqueConstraint(
            "datasource_id", "tenant_id", "schema_name", "table_name",
            name="uq_m3_table_embeddings",
        ),
        Index("idx_m3_emb_datasource", "datasource_id", "tenant_id", "schema_name"),
        Index("idx_m3_emb_table_annotation", "table_annotation_id"),
        # NOTE: the HNSW index is created in the migration (DDL-only, not in ORM).
    )

    id:             Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id:  Mapped[uuid.UUID]     = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("datasources.id", ondelete="CASCADE"),
        nullable=False,
    )
    tenant_id:      Mapped[str]           = mapped_column(String(100), nullable=False)
    schema_name:    Mapped[str]           = mapped_column(String(255), nullable=False)
    table_name:     Mapped[str]           = mapped_column(String(255), nullable=False)
    embedded_text:  Mapped[str]           = mapped_column(Text, nullable=False)       # the text that was embedded
    # Stored as text but holds a pgvector literal e.g. "[0.1,0.2,...]"
    # We never read this column back through SQLAlchemy — only via raw SQL.
    embedding:      Mapped[str]           = mapped_column(Text, nullable=False)
    indexed_at:     Mapped[datetime]      = mapped_column(TIMESTAMP, nullable=False, server_default=func.now())
    heading_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    heading_embedding: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    embed_model: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Soft link to the table's TableAnnotation, populated opportunistically
    # by context_builder.py's embedding upserts whenever one exists at index
    # time. Nullable and non-enforced — a table can be indexed before it has
    # ever been annotated, so NULL here is a valid, expected state. ON
    # DELETE SET NULL, never CASCADE — losing the annotation must never
    # delete the embedding.
    table_annotation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("table_annotations.id", ondelete="SET NULL"),
        nullable=True,
    )


class M3ColumnEmbedding(Base):
    """M3 identity retrieval only; no dependency on KG indexing or discovery."""
    __tablename__ = "m3_column_embeddings"
    __table_args__ = (
        UniqueConstraint("datasource_id", "tenant_id", "schema_name", "table_name", "column_name",
                         name="uq_m3_column_embeddings"),
        Index("idx_m3_column_scope", "datasource_id", "tenant_id", "schema_name", "table_name"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    datasource_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("datasources.id", ondelete="CASCADE"), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)
    schema_name: Mapped[str] = mapped_column(String(255), nullable=False)
    table_name: Mapped[str] = mapped_column(String(255), nullable=False)
    column_name: Mapped[str] = mapped_column(String(255), nullable=False)
    column_annotation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("column_annotations.id", ondelete="CASCADE"), nullable=False)
    identity_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[str] = mapped_column(Text, nullable=False)
    embed_model: Mapped[str] = mapped_column(String(255), nullable=False)
    indexed_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False, server_default=func.now())


class NLQueryHistory(Base):
    """
    Append-only audit log of every NL query processed by M3.

    Each row records:
      - The original question from the user
      - The SQL generated by the LLM
      - The SQL that was actually executed (may differ after user edit)
      - Which tables were selected by the context builder
      - Execution outcome (row_count, exec_ms, error)
      - Optional human feedback (is_correct)

    This table is the source for few-shot training examples — rows where
    is_correct=True are candidates for the few-shot index.
    """

    __tablename__ = "nl_query_history"

    __table_args__ = (
        Index("idx_nlq_datasource", "datasource_id", "tenant_id", "created_at"),
        Index("idx_nlq_user",       "user_id",       "tenant_id", "created_at"),
    )

    id:             Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Nullable + ON DELETE SET NULL: this is an append-only audit log that
    # should survive its datasource being deleted — never serialized to any
    # response schema (checked before relaxing this), so a NULL here has no
    # blast radius beyond the per-datasource history/suggestions filters
    # simply no longer matching an orphaned row.
    datasource_id:  Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("datasources.id", ondelete="SET NULL"),
        nullable=True,
    )
    tenant_id:      Mapped[str]           = mapped_column(String(100), nullable=False)
    user_id:        Mapped[str]           = mapped_column(String(100), nullable=False)
    schema_name:    Mapped[str]           = mapped_column(String(255), nullable=False)

    # What the user asked.
    question:       Mapped[str]           = mapped_column(Text, nullable=False)

    # SQL as produced by the LLM (before any user modification).
    generated_sql:  Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # SQL that was actually executed (the user may have edited generated_sql).
    executed_sql:   Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Tables that the context builder chose to include in the prompt.
    tables_selected: Mapped[Optional[list]] = mapped_column(ARRAY(Text), nullable=True, default=list)

    # Which Ollama model was called for SQL generation.
    model_used:     Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Execution metrics (null if execution never reached due to earlier error).
    row_count:      Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    exec_ms:        Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Human feedback: True = confirmed correct, False = flagged as wrong, None = not rated.
    is_correct:     Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)

    # Null on success.  Populated when the pipeline or execution raises an error.
    error_message:  Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # WHY the turn failed, as one word from ERROR_KINDS below (migration 0023).
    # error_message holds the friendly text the user saw ("I wasn't able to
    # get a working query..."), which cannot tell a timeout or a cancellation
    # apart from a genuine logic mistake — so known_mistakes.py used to teach
    # future prompts to "avoid" queries that were merely slow. NULL on success
    # and on every row written before 0023.
    error_kind:     Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at:     Mapped[datetime]      = mapped_column(TIMESTAMP, nullable=False, server_default=func.now())


# ── nl_query_history.error_kind vocabulary (migration 0023) ──────────────────
#
# Defined ONCE, here beside the column — the same pattern as ACCESS_ACTIONS in
# activity_log.py — and imported by every writer (chat/service.py,
# nl_query/service.py, agent/nodes/sql_executor.py, semantic_critic.py) and by
# the one reader that filters on it (knowledge_base/known_mistakes.py).
#
# There is deliberately NO database CHECK constraint: a new kind would then
# need a migration, and an unknown value is harmless (turn_error_kind() in
# execution_errors.py maps anything unrecognised to "other" before writing).
ERROR_KIND_TIMEOUT          = "timeout"           # the statement exceeded nl_query_statement_timeout_seconds
ERROR_KIND_OBJECT_NOT_FOUND = "object_not_found"  # ORA-00942 / PostgreSQL undefined table / MSSQL invalid object
ERROR_KIND_PERMISSION       = "permission"        # ORA-01031 / PostgreSQL insufficient privilege / MSSQL denied
ERROR_KIND_DB_ERROR         = "db_error"          # any other rejection by the target database
ERROR_KIND_CANCELLED        = "cancelled"         # the user pressed Stop (chat cancel_message)
ERROR_KIND_CRITIC_BLOCKED   = "critic_blocked"    # critic_fail_final_action="block" refused to run the SQL
# Kept in the vocabulary although NOTHING writes it today: a provider failure
# surfaces as an exception, and both exception paths (chat's generic handler,
# every REST failure via get_db) roll the turn's history row back, so there is
# no surviving row to tag. By decision no new failure-path rows are added.
ERROR_KIND_PROVIDER_ERROR   = "provider_error"
ERROR_KIND_OTHER            = "other"             # syntax/safety/governance/no-tables and anything unclassified

ERROR_KINDS: frozenset[str] = frozenset({
    ERROR_KIND_TIMEOUT, ERROR_KIND_OBJECT_NOT_FOUND, ERROR_KIND_PERMISSION,
    ERROR_KIND_DB_ERROR, ERROR_KIND_CANCELLED, ERROR_KIND_CRITIC_BLOCKED,
    ERROR_KIND_PROVIDER_ERROR, ERROR_KIND_OTHER,
})

# Failures that say nothing about whether the SQL's LOGIC was wrong, so they
# must never be shown to the model as a "Known Mistake — do NOT repeat":
#   timeout         the query may be exactly right and merely slow;
#   cancelled       the user stopped it;
#   critic_blocked  an advisory reviewer's opinion, not evidence;
#   provider_error  the LLM host failed, not the SQL;
#   permission      a grant problem — a different query cannot fix it.
KNOWN_MISTAKE_EXCLUDED_KINDS: frozenset[str] = frozenset({
    ERROR_KIND_TIMEOUT, ERROR_KIND_CANCELLED, ERROR_KIND_CRITIC_BLOCKED,
    ERROR_KIND_PROVIDER_ERROR, ERROR_KIND_PERMISSION,
})

# The literal the chat cancellation branch has always written to
# error_message. Rows written before 0023 have error_kind NULL, so this text is
# the only way known_mistakes.py can recognise a legacy cancellation.
CANCELLED_BY_USER_MESSAGE = "Cancelled by user"


class NLQueryExamples(Base):
    """
    Curated NL→SQL example, hand-picked (or imported from domain-expert
    training data) rather than learned from user feedback.

    Scoped to one datasource + schema, exactly like NLQueryHistory, so
    fetch_few_shot_examples() can pull both sources for the same schema
    without cross-tenant or cross-schema leakage.
    """

    __tablename__ = "nl_query_examples"

    __table_args__ = (
        Index("idx_nlq_examples_datasource", "datasource_id", "tenant_id", "schema_name"),
    )

    id:             Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Nullable + ON DELETE SET NULL: curated examples are meant to be
    # reusable/survive their source datasource being deleted — never
    # serialized to any response schema, only read via raw-SQL WHERE
    # filters, so a NULL here just stops matching a specific datasource.
    datasource_id:  Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("datasources.id", ondelete="SET NULL"),
        nullable=True,
    )
    tenant_id:      Mapped[str]           = mapped_column(String(100), nullable=False)
    schema_name:    Mapped[str]           = mapped_column(String(255), nullable=False)

    question:       Mapped[str]           = mapped_column(Text, nullable=False)
    example_sql:    Mapped[str]           = mapped_column(Text, nullable=False)

    created_at:     Mapped[datetime]      = mapped_column(TIMESTAMP, nullable=False, server_default=func.now())
