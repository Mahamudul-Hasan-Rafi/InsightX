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
REFERENCE_FORMATS: tuple[str, ...] = ("concatenated", "code_only")


class CodeLookupSource(Base):
    """An admin-declared discriminated lookup table (e.g. ORBHRM `PYCODMAS`)."""

    __tablename__ = "m3_code_lookup_sources"

    __table_args__ = (
        UniqueConstraint(
            "datasource_id", "tenant_id", "schema_name", "table_name", "discriminator_column",
            name="uq_m3_code_lookup_sources",
        ),
        CheckConstraint(
            "reference_format IN ('concatenated', 'code_only')",
            name="chk_m3_code_src_reference_format",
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

    # e.g. PYHDRCDE — the column whose distinct values split the table into domains.
    discriminator_column: Mapped[str] = mapped_column(String(255), nullable=False)
    # e.g. PYSOFCDE — the code within a domain.
    code_column:  Mapped[str] = mapped_column(String(255), nullable=False)
    # e.g. PYCODDES — the human-readable label for a code.
    label_column: Mapped[str] = mapped_column(String(255), nullable=False)

    # Optional structured row filter, e.g. (PYCOMCDE, '999'). Applied as a
    # quoted identifier plus a validated literal — never raw SQL.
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
    """One code domain (one discriminator value) with its full value list."""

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
    label_column:         Mapped[str] = mapped_column(String(255), nullable=False)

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
    # [{"code": "003", "label": "MEDICAL LEAVE"}, ...] — ordered by code.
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
