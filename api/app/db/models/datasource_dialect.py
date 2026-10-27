# api/app/db/models/datasource_dialect.py
#
# PURPOSE:
#   SQLAlchemy 2.0 ORM model for `datasource_dialects` (Alembic 0025).
#   One curated row per (datasource, schema) holding the SQL-generation
#   instructions that belong to THAT database rather than to its engine.
#
# WHY A SEPARATE TABLE FROM `datasource_profiles` (0024):
#   Both are "something we know about a datasource", and that is where the
#   similarity ends. A PROFILE is auto-generated from the annotated inventory
#   and consumed by the conversational gate to decide whether a question is in
#   scope; it is rebuilt whenever the inventory changes. A DIALECT is written
#   by a human, reviewed, and consumed by SQL generation. Sharing one table
#   would let a routine profile regeneration silently destroy reviewed
#   business rules.
#
# WHY THE CONTENT IS PROSE, NOT STRUCTURE:
#   `code_domain_map` exists for a future structured form, but the authority
#   today is the TEXT, because the text is what the model actually reads. A
#   structured map that disagrees with the prose would be a second source of
#   truth with no reader to arbitrate it. Structure arrives when something
#   other than the prompt consumes it — most likely the join validator and
#   code-domain grounding.
#
# SENSITIVE CONTENT:
#   A dialect names tables, columns and business vocabulary, and can quote
#   code values. It is no more sensitive than the annotations it summarises,
#   but it is NOT public: treat it as a governed artefact, same as the
#   annotation export (see Module 2's portability section).

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,              # SQLAlchemy 2.0 native Uuid — portable PG/SQLite
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func
from sqlalchemy.types import JSON

from app.db.base import Base

# JSONB on PostgreSQL, plain JSON on SQLite — the dev/test fallback creates
# these tables with Base.metadata.create_all() and has no JSONB type.
_JSON_TYPE = JSONB().with_variant(JSON(), "sqlite")


class DatasourceDialect(Base):
    __tablename__ = "datasource_dialects"
    __table_args__ = (
        UniqueConstraint("datasource_id", "schema_name", name="uq_datasource_dialect"),
        # Deliberately NOT keyed on tenant_id as well: a datasource already
        # belongs to exactly one tenant, so adding it would permit two
        # dialects for the same schema.
        CheckConstraint(
            "syntax_notes IS NOT NULL OR business_rules IS NOT NULL",
            name="ck_datasource_dialects_has_content",
        ),
        Index("idx_dsdialect_lookup", "datasource_id", "schema_name", "is_active"),
        Index("idx_dsdialect_tenant", "tenant_id"),
    )

    id:            Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4,
    )
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasources.id", ondelete="CASCADE"),
        nullable=False,
    )
    tenant_id:     Mapped[str] = mapped_column(String(100), nullable=False)
    schema_name:   Mapped[str] = mapped_column(String(255), nullable=False)

    # Appended to the ENGINE's syntax notes, never replacing them. Use only
    # for facts true of this database and not of the engine generally — the
    # motivating case is identifier casing, where the generic Oracle block
    # used to assert lowercase quoted names and ORBHRM has none.
    syntax_notes:   Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # The semantic layer, and the field that carries the accuracy: lookup-join
    # rules, status vocabularies, column-meaning corrections, and the columns
    # or tables that must not be answered from at all.
    business_rules: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Reserved. Nothing reads it yet — see the module docstring.
    code_domain_map: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_TYPE, nullable=True,
    )

    # Bumped by hand on a reviewed edit. Rendered nowhere; it exists so a
    # captured prompt can be tied back to the exact text that produced it.
    version:    Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Off switch that does not require deleting reviewed content.
    is_active:  Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False,
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<DatasourceDialect {self.datasource_id}/{self.schema_name} "
            f"v{self.version} active={self.is_active}>"
        )
