"""
app/db/models/async_job.py

Status rows for long-running operations that no longer run inside their own
HTTP request (Schema Discovery, code-domain indexing).

WHY THIS TABLE EXISTS
---------------------
Both operations used to run synchronously: the browser held one request open
while the server embedded an entire schema, and the frontend capped the wait
client-side (15 minutes for discovery, 10 for the code-domain index). Batching
the embed calls removed the per-request Ollama timeout but not the total
wall-clock, so a large enough schema could still exceed the browser's ceiling
on a run the server went on to finish successfully -- the failure mode the
comment in web/app/component/datasource/SchemaDiscoveryTab.tsx warned about.

Those endpoints now return 202 with a job id and the work moves to a
BackgroundTask, so no request is held open and there is no duration ceiling at
all. That only works if the outcome outlives the request that started it,
which is what this table is for.

WHY A TABLE AND NOT AN IN-MEMORY DICT
-------------------------------------
A dict in the app process would work today -- entrypoint.sh runs a single
uvicorn worker with no --workers -- but the CI deploy does
`docker compose down && up`, so a restart part-way through a run is routine. A
dict then leaves the UI polling a job id that no longer exists, unable to tell
"failed" from "never existed". A row also stays correct if a second worker is
ever added. reap_orphans() in app/core/async_jobs.py closes out rows whose
process died; see that module.

NOT a generic job queue: no worker pool, no retries, no scheduling. One row
records one operation a user triggered so the UI can poll it. Anything needing
real queueing semantics wants a broker, not this.
"""
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import CheckConstraint, DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base

# Single source of truth for the allowed values, so app/core/async_jobs.py can
# validate against the same tuples the CHECK constraints enforce instead of
# repeating literals and drifting (same pattern as NOTIFICATION_TYPES).
JOB_TYPES = (
    "schema_discovery",    # POST /api/v1/knowledge-graph/{ds}/discover
    "code_domain_index",   # POST /api/v1/code-domains/{ds}/index
)

# queued     row committed, BackgroundTask not started yet
# running    the task began
# succeeded  `result` holds the summary the synchronous endpoint used to return
# failed     `error` holds a short "ExceptionName: message"
#
# queued and running are the UNFINISHED states: the reaper closes those out at
# startup, and a new run for the same target is refused while one exists.
JOB_STATUSES = ("queued", "running", "succeeded", "failed")
UNFINISHED_STATUSES = ("queued", "running")


class AsyncJob(Base):
    __tablename__ = "async_jobs"

    __table_args__ = (
        CheckConstraint(
            "job_type IN ('schema_discovery', 'code_domain_index')",
            name="chk_async_job_type",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="chk_async_job_status",
        ),
        # Serves the only two queries that exist: "is there already an
        # unfinished job for this exact target" (the duplicate-run guard) and
        # "the most recent job for this target" (what a tab shows on mount).
        Index(
            "idx_async_jobs_target",
            "tenant_id", "datasource_id", "job_type", "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Same String(100) tenant shape every other module uses -- the Keycloak
    # claim / realm fallback string, never a FK.
    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)

    job_type: Mapped[str] = mapped_column(String(40), nullable=False)

    # Deliberately NOT a FK to datasources. A job row records that something
    # was run; deleting the datasource should not erase the record that an
    # index ran against it, and ON DELETE CASCADE here would make a datasource
    # delete silently drop that history.
    datasource_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    schema_name: Mapped[str] = mapped_column(String(255), nullable=False)

    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")

    # Short human-readable line the UI shows while polling, e.g.
    # "Embedding columns (192 of 870)". Free text on purpose: only ever
    # displayed, never parsed or filtered on.
    progress: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # The exact summary dict the synchronous endpoint used to return, so the
    # frontend's existing success handling works unchanged once polling
    # resolves. JSONB because the shape differs per job_type and is only read
    # back for display.
    result: Mapped[Optional[Any]] = mapped_column(JSONB, nullable=True)

    # "ExceptionName: first 500 chars". Never a traceback -- those stay in the
    # server log; this string reaches the browser.
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Keycloak `sub` of whoever pressed the button. For "who ran this", not for
    # access control: the poll endpoint authorises on tenant_id plus the
    # caller's datasource scope, so a colleague can watch a run in progress.
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
