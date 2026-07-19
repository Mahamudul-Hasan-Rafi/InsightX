"""
app/db/models/insight.py

M4 — Create Insight / US 111863: Insight Data Model, Persistence & Save
from Chat Query.

An Insight is a named, persisted snapshot of one successful chat query: the
question that was asked, the SQL that answered it, which datasource/schema
it ran against, how to chart it, and a snapshot of the result so it can be
viewed again immediately without waiting on a re-run (see
app/modules/insights/service.py's `get_insight` for how `result_schema` is
used, and `POST /api/v1/insights/{id}/rerun` for how a fresh copy is fetched
on demand).
"""
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Index,
    String,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class Insight(Base):
    __tablename__ = "insights"

    __table_args__ = (
        # Every list/browse query is scoped to one tenant, usually further
        # filtered to "my insights" — mirrors the indexing pattern used by
        # chat_conversations (idx_conv_tenant_user) and nl_query_history
        # (idx_nlq_user) elsewhere in this schema.
        Index("idx_insights_tenant_user", "tenant_id", "user_id", "created_at"),
        Index("idx_insights_datasource",  "datasource_id", "tenant_id"),
    )

    id:        Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str]       = mapped_column(String(100), nullable=False)
    user_id:   Mapped[str]       = mapped_column(String(100), nullable=False,
                                                  comment="Owner — the user who clicked 'Save as Insight'.")

    title:     Mapped[str]       = mapped_column(String(255), nullable=False)
    nl_query:  Mapped[str]       = mapped_column(Text, nullable=False,
                                                  comment="The original natural-language question.")
    sql:       Mapped[str]       = mapped_column(Text, nullable=False,
                                                  comment="The generated (and possibly user-edited) SQL that was executed.")

    datasource_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    schema_name:   Mapped[Optional[str]] = mapped_column(String(255), nullable=True,
                                                  comment="Needed to re-run the SQL later via the same executor path chat uses.")

    chart_type: Mapped[str] = mapped_column(String(50), nullable=False, default="data_table",
                                             comment="A visualization.interface.ts VizType, e.g. 'bar_chart', 'kpi_card', 'data_table'.")

    # A point-in-time snapshot so the insight can be opened and viewed
    # instantly, without re-running the SQL first. Shape:
    #   {
    #     "columns": [...], "rows": [...], "row_count": int,
    #     "visualization": {...} | null   # the full Visualization envelope, if any
    #   }
    # "rows" is capped (see app/modules/insights/service.py's
    # MAX_SNAPSHOT_ROWS) — this is a preview snapshot, not a data warehouse;
    # the "Re-run" action (US 111864) re-executes `sql` for the current,
    # complete result set.
    result_schema: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    # Optional back-reference to the chat turn this was saved from, for
    # traceability. Nullable because an insight's originating conversation
    # may later be deleted (chat_conversations cascades message deletes,
    # but an insight should survive that — it's now its own artifact).
    source_conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    source_message_id:      Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
