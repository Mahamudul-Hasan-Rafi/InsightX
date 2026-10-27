"""
app/db/models/code_domain.py
────────────────────────────
ORM models for NL-to-SQL VALUE GROUNDING (Phase B1/B3, migration
`0015_orbhrm_value_grounding.py`).

THE PROBLEM THESE SOLVE
───────────────────────
Schema retrieval grounds a question to TABLES and COLUMNS. Legacy schemas such
as ORBHRM also need grounding to VALUES: `PYCODMAS` is one discriminated
lookup table holding 76 code domains (`PYHDRCDE = 'LV'` is leave types,
`'CT'` employee categories, `'DG'` designations, ...). Before this, no part of
the pipeline ever read those rows, so a question naming a leave type or an
employee category had no route to the right code at all — case 18 of the
ORBHRM suite joined the absence-reason domain instead of the category domain
and produced six plausible wrong rows.

  * `CodeLookupSource` — what an admin DECLARED as a lookup table. Declared,
    never auto-detected: a declared config is deterministic and reviewable.
  * `CodeDomain`       — one embedded row per discriminator value, carrying
    its full (code, label) list. Retrieved by cosine similarity against the
    question and injected into the SQL prompt after the DDL block.
  * `KnownMistake`     — a semantic-critic finding that was CONFIRMED by the
    critic's re-verification pass (the regenerated SQL no longer had the
    problem). Surfaced into future prompts touching the same tables.

`embedding` is mapped as `Text`, exactly like `M3TableEmbedding.embedding` and
`KgColumnEmbedding.embedding`: all vector maths runs through raw `text()` SQL.
`alembic/env.py::_PGVECTOR_TEXT_COLUMNS` tells autogenerate to leave it alone.

Timestamps, server defaults and comments are declared to match the migration's
DDL so autogenerate reports zero drift for these tables (the convention
`knowledge_graph.py` established).
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TIMESTAMP,
    UniqueConstraint,
    func,
    text as sa_text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


# Review lifecycle of a domain's human-readable label. Mirrors
# chk_m3_code_domain_label_status in the migration.
#   unlabelled — nobody has proposed a label yet
#   proposed   — the LLM suggested one; NOT used anywhere until approved
#   approved   — a reviewer accepted (and possibly edited) it; used in the
#                embedding document and the prompt
#   rejected   — a reviewer rejected the suggestion; treated as unlabelled
LABEL_STATUSES: tuple[str, ...] = ("unlabelled", "proposed", "approved", "rejected")

# How a referencing column stores a code from a lookup source.
#   concatenated — discriminator value || code, e.g. PYEMPMAS.PYCATCDE = 'CT002'
#                  (ORBHRM's convention, verified in the PYGRWHDR trigger source)
#   code_only    — just the code, e.g. '002'
# Determines the join idiom rendered into the prompt; getting it wrong would
# teach the model a join that matches nothing.
#   parts        — (0026) a COMPOSITE key whose parts other tables store in
#                  separate columns; the join is one equality per key column.
REFERENCE_FORMATS: tuple[str, ...] = ("concatenated", "code_only", "parts")

# What a CodeDomain row groups (0026). Mirrors chk_m3_code_domain_kind.
#   category  — one discriminator value of a category-structured table (0019)
#   hierarchy — one parent node of a parent/child table, with its direct children
DOMAIN_KINDS: tuple[str, ...] = ("category", "hierarchy")

# How a CodeRowAnnotation identifies its source row (0026). Mirrors
# chk_m3_code_row_key_kind.
#   pk          — the table's primary key
#   declared    — key columns chosen when the table was declared
#   fingerprint — neither exists: the whole (ungoverned) row is the key, so a
#                 row whose values change no longer matches and its annotation
#                 is flagged stale instead of being silently re-attached
ROW_KEY_KINDS: tuple[str, ...] = ("pk", "declared", "fingerprint")


class CodeLookupSource(Base):
    """
    An admin-declared lookup table (0026: structure is OPTIONAL).

    With no structure hint the table is FLAT: it is browsed and annotated row
    by row and contributes annotated rows to retrieval. Optional hints:
      * category  — discriminator + code + label columns (ORBHRM `PYCODMAS`)
      * hierarchy — code + parent columns (+ root markers such as '***')
      * key       — key_columns, for composite or PK-less tables
      * filters   — row_filters, AND-ed column = value conditions
    """

    __tablename__ = "m3_code_lookup_sources"

    __table_args__ = (
        # One declaration per table (0026 — the old key included the now
        # nullable discriminator_column, and NULLs are distinct in a UNIQUE).
        UniqueConstraint(
            "datasource_id", "tenant_id", "schema_name", "table_name",
            name="uq_m3_code_lookup_sources",
        ),
        CheckConstraint(
            "reference_format IN ('concatenated', 'code_only', 'parts')",
            name="chk_m3_code_src_reference_format",
        ),
        CheckConstraint(
            "discriminator_column IS NULL OR (code_column IS NOT NULL AND label_column IS NOT NULL)",
            name="chk_m3_code_src_category",
        ),
        CheckConstraint(
            "parent_column IS NULL OR code_column IS NOT NULL",
            name="chk_m3_code_src_hierarchy",
        ),
        CheckConstraint(
            "discriminator_column IS NULL OR parent_column IS NULL",
            name="chk_m3_code_src_one_structure",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True,
        default=uuid.uuid4, server_default=sa_text("gen_random_uuid()"),
    )
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("datasources.id", ondelete="CASCADE"), nullable=False,
    )
    tenant_id:   Mapped[str] = mapped_column(String(100), nullable=False)
    schema_name: Mapped[str] = mapped_column(String(255), nullable=False)
    table_name:  Mapped[str] = mapped_column(String(255), nullable=False)

    # Category hint, e.g. PYHDRCDE — the column whose distinct values split the
    # table into domains. NULL = no category structure.
    discriminator_column: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # e.g. PYSOFCDE — the code. Required by the category and hierarchy hints,
    # optional otherwise (it then only improves the row document).
    code_column:  Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # e.g. PYCODDES — the human-readable label for a code. Optional.
    label_column: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Row-key hint: ["COL_A", "COL_B"]. NULL = primary key, else fingerprint.
    key_columns: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    # Hierarchy hint: the column holding a row's PARENT code, and the values
    # that mark a top-level row (JSON list; JSON null means "parent IS NULL").
    parent_column: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    root_markers:  Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    # Row filters: [{"column": "PYCOMCDE", "value": "999"}, ...], AND-ed.
    # Applied as quoted identifiers plus validated literals — never raw SQL.
    row_filters: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    # LEGACY single row filter (0019). 0026 copies it into row_filters; it is
    # only READ as a fallback (a hand-run DDL may have skipped that UPDATE)
    # and is cleared on every write. Remove one release after 0026.
    filter_column: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    filter_value:  Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # How OTHER tables reference a code in this lookup — see REFERENCE_FORMATS.
    reference_format: Mapped[str] = mapped_column(
        String(20), nullable=False, default="concatenated", server_default="concatenated",
    )

    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(),
    )


class CodeDomain(Base):
    """
    One structured group of codes with its full value list.

    domain_kind='category'  — one discriminator value (0019 semantics).
    domain_kind='hierarchy' — one PARENT node: `discriminator_column` holds the
        parent column, `discriminator_value` the parent's code, `values_json`
        its direct children. Reusing the columns keeps the unique key, the
        label review and the retrieval query identical for both kinds.
    """

    __tablename__ = "m3_code_domains"

    __table_args__ = (
        UniqueConstraint(
            "datasource_id", "tenant_id", "schema_name", "table_name",
            "discriminator_column", "discriminator_value",
            name="uq_m3_code_domains",
        ),
        CheckConstraint(
            "label_status IN ('unlabelled', 'proposed', 'approved', 'rejected')",
            name="chk_m3_code_domain_label_status",
        ),
        CheckConstraint(
            "domain_kind IN ('category', 'hierarchy')",
            name="chk_m3_code_domain_kind",
        ),
        Index("idx_m3_code_domains_scope", "datasource_id", "tenant_id", "schema_name"),
        # NOTE: idx_m3_code_domains_hnsw lives in the migration only (DDL-only,
        # same as the other two HNSW indexes).
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True,
        default=uuid.uuid4, server_default=sa_text("gen_random_uuid()"),
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("m3_code_lookup_sources.id", ondelete="CASCADE"), nullable=False,
    )
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("datasources.id", ondelete="CASCADE"), nullable=False,
    )
    tenant_id:            Mapped[str] = mapped_column(String(100), nullable=False)
    schema_name:          Mapped[str] = mapped_column(String(255), nullable=False)
    table_name:           Mapped[str] = mapped_column(String(255), nullable=False)
    discriminator_column: Mapped[str] = mapped_column(String(255), nullable=False)
    discriminator_value:  Mapped[str] = mapped_column(String(255), nullable=False)
    code_column:          Mapped[str] = mapped_column(String(255), nullable=False)
    # Nullable since 0026 — a hierarchy may have no label column.
    label_column:         Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # See DOMAIN_KINDS.
    domain_kind:          Mapped[str] = mapped_column(
        String(20), nullable=False, default="category", server_default="category",
    )

    # Label review — see LABEL_STATUSES. Only `domain_label` (approved) is
    # ever shown to the SQL model.
    proposed_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    label_status:   Mapped[str] = mapped_column(
        String(20), nullable=False, default="unlabelled", server_default="unlabelled",
    )
    domain_label:   Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # The rendered join idiom shown in the prompt, e.g.
    # "PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = <code_column> AND PYHDRCDE = 'LV'".
    join_idiom:  Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    value_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # [{"code": "003", "label": "MEDICAL LEAVE"}, ...] — ordered by code. Since
    # 0026 a value may carry "note": the annotation of its source row.
    values_json: Mapped[list] = mapped_column(JSONB, nullable=False)

    # Exact document that was embedded — the incremental indexer compares
    # against it to skip unchanged domains.
    embedded_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding:     Mapped[str] = mapped_column(Text, nullable=False)

    indexed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(),
    )


class CodeRowAnnotation(Base):
    """
    A human annotation on ONE row of a declared lookup table (0026).

    This is the generic, structure-free grounding unit: whatever the table
    looks like, an annotator can say what a specific row MEANS ("LV003 is what
    HR calls sick leave"). Annotated rows are embedded and retrieved alongside
    code domains; in a structured table the annotation also becomes the
    `note` of the matching value inside its domain.

    `row_snapshot` never holds restricted, confidential or PII column values —
    see code_domains/data_browser.py::ungoverned_snapshot.
    """

    __tablename__ = "m3_code_row_annotations"

    __table_args__ = (
        UniqueConstraint("source_id", "row_key_hash", name="uq_m3_code_row_annotations"),
        CheckConstraint(
            "key_kind IN ('pk', 'declared', 'fingerprint')",
            name="chk_m3_code_row_key_kind",
        ),
        Index("idx_m3_code_rows_scope", "datasource_id", "tenant_id", "schema_name"),
        # NOTE: idx_m3_code_rows_hnsw and idx_m3_code_rows_fts live in the
        # migration only (DDL-only, like the other vector/FTS indexes).
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True,
        default=uuid.uuid4, server_default=sa_text("gen_random_uuid()"),
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("m3_code_lookup_sources.id", ondelete="CASCADE"), nullable=False,
    )
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("datasources.id", ondelete="CASCADE"), nullable=False,
    )
    tenant_id:   Mapped[str] = mapped_column(String(100), nullable=False)
    schema_name: Mapped[str] = mapped_column(String(255), nullable=False)
    table_name:  Mapped[str] = mapped_column(String(255), nullable=False)

    # {"PYHDRCDE": "LV", "PYSOFCDE": "003"} — the row's identity (see ROW_KEY_KINDS).
    row_key:      Mapped[dict] = mapped_column(JSONB, nullable=False)
    # md5 of the canonical JSON of row_key (data_browser.row_key_hash).
    row_key_hash: Mapped[str] = mapped_column(String(32), nullable=False)
    key_kind:     Mapped[str] = mapped_column(String(20), nullable=False)
    # Ungoverned column values of the row at the time it was last seen.
    row_snapshot: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb"),
    )

    annotation: Mapped[str] = mapped_column(Text, nullable=False)
    # Alternative names users say for this row, e.g. ["sick leave", "medical"].
    synonyms:   Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    # The row was not found on the last index — kept for the annotator to
    # review, never retrieved.
    is_stale:   Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa_text("false"),
    )

    # Exact embedded document + its vector + the provider:model that made it
    # (same provenance rule as m3_table_embeddings.embed_model).
    embedded_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    embedding:     Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    embed_model:   Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(),
    )


class KnownMistake(Base):
    """A semantic-critic finding confirmed by re-verification (Phase B3)."""

    __tablename__ = "m3_known_mistakes"

    __table_args__ = (
        UniqueConstraint(
            "datasource_id", "tenant_id", "schema_name", "issue_category", "issue_hash",
            name="uq_m3_known_mistakes",
        ),
        Index("idx_m3_known_mistakes_scope", "datasource_id", "tenant_id", "schema_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True,
        default=uuid.uuid4, server_default=sa_text("gen_random_uuid()"),
    )
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("datasources.id", ondelete="CASCADE"), nullable=False,
    )
    tenant_id:      Mapped[str] = mapped_column(String(100), nullable=False)
    schema_name:    Mapped[str] = mapped_column(String(255), nullable=False)
    question:       Mapped[str] = mapped_column(Text, nullable=False)
    bad_sql:        Mapped[str] = mapped_column(Text, nullable=False)
    issue:          Mapped[str] = mapped_column(Text, nullable=False)
    # e.g. "UNREQUESTED FILTER" — the critic's category prefix.
    issue_category: Mapped[str] = mapped_column(String(100), nullable=False)
    # md5 of the normalised issue text; part of the dedup key.
    issue_hash:     Mapped[str] = mapped_column(String(32), nullable=False)
    tables:         Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=sa_text("'{}'"),
    )
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    first_seen:  Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(),
    )
    last_seen:   Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(),
    )
