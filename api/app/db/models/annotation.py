import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func
from sqlalchemy.dialects.postgresql import JSONB

from app.db.base import Base


# ── Data-quality vocabulary (Phase C1, migration 0015) ─────────────────────
# Shared by TableAnnotation and ColumnAnnotation, and mirrored by the CHECK
# constraints in alembic/versions/0015_orbhrm_value_grounding.py — keep the
# two in sync. Each value means "an answer computed over this object would be
# misleading", and each drives an inline DDL warning plus a narrative caveat:
#   masked_constant — values were masked to one constant for every row
#                     (e.g. ORBHRM PYEMPMAS.PYBASPAY = 1); aggregates are fake.
#   stale           — the object stopped receiving data (see coverage_note).
#   deprecated      — superseded by another object (coverage_note names it).
DATA_QUALITY_FLAGS: tuple[str, ...] = ("masked_constant", "stale", "deprecated")
_DQ_CHECK_SQL = "data_quality_flag IN ('masked_constant', 'stale', 'deprecated')"


class TableAnnotation(Base):
    __tablename__ = "table_annotations"

    __table_args__ = (
        UniqueConstraint(
            "datasource_id", "schema_name", "table_name",
            name="uq_table_annotation",
        ),
        Index("idx_tannot_tenant",     "tenant_id"),
        Index("idx_tannot_datasource", "datasource_id"),
        # Lets the deviation-detection review UI cheaply fetch "every stale
        # table for this datasource" without a full scan (US 116892).
        Index("idx_tannot_stale", "datasource_id", "is_stale"),
        # Phase C1 — nullable, but constrained to the shared vocabulary.
        CheckConstraint(_DQ_CHECK_SQL, name="chk_table_data_quality_flag"),
    )

    id:            Mapped[uuid.UUID]      = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id: Mapped[uuid.UUID]      = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasources.id", ondelete="CASCADE"),
        nullable=False,
    )
    tenant_id:     Mapped[str]            = mapped_column(String(100), nullable=False)
    schema_name:   Mapped[str]            = mapped_column(String(255), nullable=False)
    table_name:    Mapped[str]            = mapped_column(String(255), nullable=False)
    description:   Mapped[Optional[str]]  = mapped_column(Text, nullable=True)

    # D1: optional human-curated identity/deep metadata, never auto-split.
    business_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    synonyms: Mapped[Optional[list[str]]] = mapped_column(JSONB, nullable=True)
    grain: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    semantic_role: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    business_domains: Mapped[Optional[list[str]]] = mapped_column(JSONB, nullable=True)
    extended_annotation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # ── Schema deviation tracking (US 116892) ─────────────────────────────
    # needs_review: true after reconciliation created/revived this table (or
    # flagged a live change) and an admin hasn't saved over it yet.
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="True after reconciliation created/revived this table and an admin hasn't saved over it yet.",
    )
    # is_stale: true if this table no longer exists in the live schema.
    # Soft-deleted, not hard-deleted, by reconciliation — preserves history.
    is_stale: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="True if this table no longer exists in the live schema. Soft-deleted by reconciliation.",
    )

    # ── Data-quality guard rails (Phase C1, migration 0014) ────────────────
    # Human-authored (set in the annotation editor or by
    # scripts/seed_orbhrm_quality_flags.py). NULL = no known problem, which is
    # the state every existing row is in, so unflagged objects render exactly
    # as before. `coverage_note` is free text shown next to the warning, e.g.
    # "no data after 2023-11 — use PYATNYER" or "superseded by PYLEVBAL".
    data_quality_flag: Mapped[Optional[str]] = mapped_column(
        String(30), nullable=True,
        comment="One of: masked_constant, stale, deprecated. NULL = no known data-quality problem.",
    )
    coverage_note: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True,
        comment="Human note explaining the data-quality flag (coverage gap, masking, replacement object).",
    )

    created_at:    Mapped[datetime]       = mapped_column(nullable=False, server_default=func.now())
    updated_at:    Mapped[datetime]       = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())


class ColumnAnnotation(Base):
    __tablename__ = "column_annotations"

    __table_args__ = (
        UniqueConstraint(
            "datasource_id", "schema_name", "table_name", "column_name",
            name="uq_column_annotation",
        ),
        # sensitivity_tag is nullable (an un-classified column has no tag
        # yet), but if it IS set, it must be one of these two governance
        # levels — enforced at the DB layer, not just the API, the same way
        # TableRelationship.relationship_type is above. 'public' and
        # 'internal' were dropped by migration 0033 (they behaved like unset).
        CheckConstraint(
            "sensitivity_tag IN ('confidential', 'restricted')",
            name="chk_column_sensitivity_tag",
        ),
        Index("idx_cannot_tenant",     "tenant_id"),
        Index("idx_cannot_datasource", "datasource_id"),
        Index("idx_cannot_table",      "datasource_id", "schema_name", "table_name"),
        # Lets the M3 prompt-context builder cheaply fetch "every PII column
        # for this datasource" (to instruct the LLM to exclude them from
        # SELECT — see US 111858's acceptance criteria) without a full scan.
        Index("idx_cannot_pii", "datasource_id", "pii_flag"),
        # Deviation-detection review UI / M3 indexing filters (US 116892).
        Index("idx_cannot_stale",  "datasource_id", "is_stale"),
        Index("idx_cannot_review", "datasource_id", "needs_review"),
        Index("idx_cannot_table_annotation", "table_annotation_id"),
        # Phase C1 — nullable, but constrained to the shared vocabulary.
        CheckConstraint(_DQ_CHECK_SQL, name="chk_column_data_quality_flag"),
    )

    id:            Mapped[uuid.UUID]      = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id: Mapped[uuid.UUID]      = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasources.id", ondelete="CASCADE"),
        nullable=False,
    )
    tenant_id:     Mapped[str]            = mapped_column(String(100), nullable=False)
    schema_name:   Mapped[str]            = mapped_column(String(255), nullable=False)
    table_name:    Mapped[str]            = mapped_column(String(255), nullable=False)
    column_name:   Mapped[str]            = mapped_column(String(255), nullable=False)
    annotation:    Mapped[Optional[str]]  = mapped_column(Text, nullable=True)

    business_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    synonyms: Mapped[Optional[list[str]]] = mapped_column(JSONB, nullable=True)
    semantic_role: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    unit: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    temporal_role: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    value_semantics: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    extended_annotation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Soft link to the parent TableAnnotation, populated opportunistically
    # (put_table_annotations, reconcile_deviations) whenever one exists at
    # write time. Deliberately nullable and non-enforced — a column
    # annotation can legitimately exist with no parent row (see
    # put_table_annotations()'s "only create TableAnnotation when a
    # description is supplied" rule), so this is a convenience pointer for
    # ORM/query navigation, not a structural requirement. ON DELETE SET
    # NULL, never CASCADE — losing the parent must never take this row
    # (and its PII/sensitivity tagging) down with it.
    table_annotation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("table_annotations.id", ondelete="SET NULL"),
        nullable=True,
    )

    # ── B3 — physical column metadata, introspected from the source DB ───────
    # NOT user-authored. Feeds build_schema_context() so the model sees real
    # types and key roles instead of bare column names. `data_type` itself now
    # lives with the deviation-tracking fields below — same column, kept
    # current by the deviation detector and by scripts/backfill_column_types.py
    # for pre-existing annotations, and it's what build_schema_context() reads
    # for DDL rendering. is_nullable/is_primary_key/is_foreign_key are the
    # remaining B3-only fields.
    is_nullable:    Mapped[Optional[bool]] = mapped_column(nullable=True)
    is_primary_key: Mapped[bool]           = mapped_column(nullable=False, default=False, server_default="false")
    is_foreign_key: Mapped[bool]           = mapped_column(nullable=False, default=False, server_default="false")

    # ── PII / sensitivity governance ──────────────────────────────────────
    # pii_flag: fast boolean toggle — "does this column contain personally
    # identifiable information?". Defaults False; a human opts a column IN
    # explicitly rather than the system guessing wrong and hiding real data.
    pii_flag: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="True if this column contains personally identifiable information.",
    )
    # sensitivity_tag: a coarse data-classification level, independent of
    # pii_flag (a column can be 'confidential' business data without being
    # PII — e.g. AC_BAL). NULL means "not yet classified".
    sensitivity_tag: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True,
        comment="One of: public, internal, confidential, restricted. NULL = not yet classified.",
    )

    # ── Schema deviation tracking (US 116892) ─────────────────────────────
    # data_type: last known live column type string (e.g. "VARCHAR(50)",
    # "NUMBER(18)"), captured by the deviation detector. type_changed is
    # detected by comparing this against the current live type. NULL means
    # this column has never been through a deviation scan (e.g. it predates
    # this feature) — treated the same as "no row" for new_column purposes.
    data_type: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True,
        comment="Last known live column type string, captured by the deviation detector.",
    )
    # last_verified_at: when a scan last confirmed this column's live type.
    #
    # DateTime(timezone=True) is mandatory here, not decorative. This is the
    # only Python-supplied datetime on these tables (created_at/updated_at are
    # server_default=func.now()), and reconcile_deviations writes a tz-AWARE
    # datetime.now(timezone.utc) into it. Without the explicit type,
    # Base.metadata.create_all emits TIMESTAMP WITHOUT TIME ZONE while
    # migration 019 and main.py's shim both create TIMESTAMPTZ — so a
    # create_all-provisioned dev database would silently disagree with a
    # migrated one. Same reasoning documented on glossary.py,
    # insight_share.py and token_usage.py.
    last_verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Timestamp of the last deviation-detector scan that confirmed this column's live type.",
    )
    # needs_review: true after reconciliation created/revived/retyped this
    # column and an admin hasn't saved over it yet.
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="True after reconciliation created/revived/retyped this column and an admin hasn't saved over it yet.",
    )
    # is_stale: true if this column no longer exists on the live table.
    # Soft-deleted, not hard-deleted, by reconciliation — preserves history.
    is_stale: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="True if this column no longer exists on the live table. Soft-deleted by reconciliation.",
    )

    # ── Data-quality guard rails (Phase C1, migration 0014) ────────────────
    # Human-authored (set in the annotation editor or by
    # scripts/seed_orbhrm_quality_flags.py). NULL = no known problem, which is
    # the state every existing row is in, so unflagged objects render exactly
    # as before. `coverage_note` is free text shown next to the warning, e.g.
    # "no data after 2023-11 — use PYATNYER" or "superseded by PYLEVBAL".
    data_quality_flag: Mapped[Optional[str]] = mapped_column(
        String(30), nullable=True,
        comment="One of: masked_constant, stale, deprecated. NULL = no known data-quality problem.",
    )
    coverage_note: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True,
        comment="Human note explaining the data-quality flag (coverage gap, masking, replacement object).",
    )

    created_at:    Mapped[datetime]       = mapped_column(nullable=False, server_default=func.now())
    updated_at:    Mapped[datetime]       = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())


class TableRelationship(Base):
    __tablename__ = "table_relationships"

    __table_args__ = (
        CheckConstraint(
            "relationship_type IN ('many-to-one','one-to-one','many-to-many')",
            name="chk_relationship_type",
        ),
        Index("idx_trel_tenant",     "tenant_id"),
        Index("idx_trel_datasource", "datasource_id"),
        Index("idx_trel_schema",     "datasource_id", "schema_name"),
        Index("idx_trel_from_table_annotation", "from_table_annotation_id"),
        Index("idx_trel_to_table_annotation",   "to_table_annotation_id"),
    )

    id:                Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id:     Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasources.id", ondelete="CASCADE"),
        nullable=False,
    )
    tenant_id:         Mapped[str]       = mapped_column(String(100), nullable=False)
    schema_name:       Mapped[str]       = mapped_column(String(255), nullable=False)
    from_table:        Mapped[str]       = mapped_column(String(255), nullable=False)
    from_column:       Mapped[str]       = mapped_column(String(255), nullable=False)
    to_table:          Mapped[str]       = mapped_column(String(255), nullable=False)
    to_column:         Mapped[str]       = mapped_column(String(255), nullable=False)
    relationship_type: Mapped[str]       = mapped_column(String(20),  nullable=False)
    # Optional verbatim JOIN condition, for relationships that are NOT a plain
    # column equality (migration 025, later renamed from a parallel column
    # `join_rule` built independently on another branch for the identical
    # need — see that migration's docstring). Legacy schemas join on derived
    # or composite keys: ORBHRM's lookup table stores '310' while the fact
    # table stores 'DV0310', so the real condition is
    #     PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYATNYER.PYDIVCDE
    #     AND PYCODMAS.PYHDRCDE = 'DV'
    # or the "PYCODMAS uses PYCOMCDE '999', PYEMPMAS uses '200' — never equate
    # them" trap. When set, context_builder renders this text IN PLACE OF the
    # naive `from.col = to.col` line in the prompt — METADATA ONLY, shown to
    # the model, never executed. NULL (the normal case, every FK) keeps the
    # from/to columns joined with '='. Note that sync_discovered_relationships
    # DELETE-and-reinserts `fk_constraint` rows, so a condition written on an
    # FK-synced row does not survive the next Sync — put it on a manual
    # relationship instead. See context_builder's join block.
    join_condition:    Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_discovered:     Mapped[bool]      = mapped_column(Boolean,     nullable=False, default=False)
    # Provenance: 'fk_constraint' | 'manual' | 'value_overlap_verified'
    # (migration 014_add_discovery_method.sql).
    #
    # Previously UNMAPPED, which had two consequences worth knowing. Every row
    # written through the ORM silently took the column DEFAULT 'fk_constraint',
    # so 'manual' was never written by anything despite being in the documented
    # vocabulary — a manually created relationship claimed to come from a
    # foreign key. And because the value was invisible to the ORM,
    # sync_discovered_relationships could not scope its DELETE by it, so it
    # deleted every is_discovered row including the human-approved
    # 'value_overlap_verified' ones. Mapping it is what makes that DELETE
    # scopable.
    discovery_method:  Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True, default="fk_constraint",
    )

    # Soft links to the from/to sides' TableAnnotation, populated
    # opportunistically (create_relationship, sync_discovered_relationships,
    # knowledge_graph's approve_candidate) whenever a match exists at write
    # time. Nullable and non-enforced — sync_discovered_relationships in
    # particular writes relationships straight from live-DB FK introspection
    # with no dependency on either table ever having been annotated, so NULL
    # here is an expected, valid state, not an error. ON DELETE SET NULL,
    # never CASCADE — losing a table's annotation must never delete the
    # relationship row itself.
    from_table_annotation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("table_annotations.id", ondelete="SET NULL"),
        nullable=True,
    )
    to_table_annotation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("table_annotations.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at:        Mapped[datetime]  = mapped_column(nullable=False, server_default=func.now())
    updated_at:        Mapped[datetime]  = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
