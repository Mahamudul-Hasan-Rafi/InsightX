import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class TableAnnotation(Base):
    __tablename__ = "table_annotations"

    __table_args__ = (
        UniqueConstraint(
            "datasource_id", "schema_name", "table_name",
            name="uq_table_annotation",
        ),
        Index("idx_tannot_tenant",     "tenant_id"),
        Index("idx_tannot_datasource", "datasource_id"),
    )

    id:            Mapped[uuid.UUID]      = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id: Mapped[uuid.UUID]      = mapped_column(Uuid(as_uuid=True), nullable=False)
    tenant_id:     Mapped[str]            = mapped_column(String(100), nullable=False)
    schema_name:   Mapped[str]            = mapped_column(String(255), nullable=False)
    table_name:    Mapped[str]            = mapped_column(String(255), nullable=False)
    description:   Mapped[Optional[str]]  = mapped_column(Text, nullable=True)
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
        # yet), but if it IS set, it must be one of these four governance
        # levels — enforced at the DB layer, not just the API, the same way
        # TableRelationship.relationship_type is above.
        CheckConstraint(
            "sensitivity_tag IN ('public', 'internal', 'confidential', 'restricted')",
            name="chk_column_sensitivity_tag",
        ),
        Index("idx_cannot_tenant",     "tenant_id"),
        Index("idx_cannot_datasource", "datasource_id"),
        Index("idx_cannot_table",      "datasource_id", "schema_name", "table_name"),
        # Lets the M3 prompt-context builder cheaply fetch "every PII column
        # for this datasource" (to instruct the LLM to exclude them from
        # SELECT — see US 111858's acceptance criteria) without a full scan.
        Index("idx_cannot_pii", "datasource_id", "pii_flag"),
    )

    id:            Mapped[uuid.UUID]      = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id: Mapped[uuid.UUID]      = mapped_column(Uuid(as_uuid=True), nullable=False)
    tenant_id:     Mapped[str]            = mapped_column(String(100), nullable=False)
    schema_name:   Mapped[str]            = mapped_column(String(255), nullable=False)
    table_name:    Mapped[str]            = mapped_column(String(255), nullable=False)
    column_name:   Mapped[str]            = mapped_column(String(255), nullable=False)
    annotation:    Mapped[Optional[str]]  = mapped_column(Text, nullable=True)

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
    )

    id:                Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id:     Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    tenant_id:         Mapped[str]       = mapped_column(String(100), nullable=False)
    schema_name:       Mapped[str]       = mapped_column(String(255), nullable=False)
    from_table:        Mapped[str]       = mapped_column(String(255), nullable=False)
    from_column:       Mapped[str]       = mapped_column(String(255), nullable=False)
    to_table:          Mapped[str]       = mapped_column(String(255), nullable=False)
    to_column:         Mapped[str]       = mapped_column(String(255), nullable=False)
    relationship_type: Mapped[str]       = mapped_column(String(20),  nullable=False)
    is_discovered:     Mapped[bool]      = mapped_column(Boolean,     nullable=False, default=False)
    created_at:        Mapped[datetime]  = mapped_column(nullable=False, server_default=func.now())
    updated_at:        Mapped[datetime]  = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
