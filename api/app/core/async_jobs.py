"""
app/core/async_jobs.py

The 202-plus-polling mechanism for operations too long to hold an HTTP request
open: Schema Discovery and code-domain indexing.

    router:      job_id = await create_job(...);  await db.commit()
                 background_tasks.add_task(run_in_background, job_id, work)
                 -> 202 {"job_id": ...}
    background:  run_in_background() flips the row to running, calls `work`
                 with a FRESH session, then records the summary or the error
    router:      GET .../jobs/{job_id} returns the row until it is terminal

WHY NOT JUST A LONGER TIMEOUT
-----------------------------
Because no single timeout is both long enough for a wide schema and short
enough to spot a genuinely wedged run. Chunking the embed calls
(llm_factory.embed_documents_batched) bounded each individual provider request,
but the sum across batches still scaled with the schema, and the browser's own
ceiling -- 15 minutes for discovery, 10 for the code-domain index -- would then
abort a run the server went on to finish. Returning 202 takes duration out of
the picture instead of moving the wall.

SESSION DISCIPLINE (the part that is easy to get wrong)
-------------------------------------------------------
Three sessions are in play and they must stay separate:

  * the REQUEST session creates the row. The router commits it explicitly --
    get_db()'s own commit runs during teardown, and the client can poll before
    that lands, which would 404 on a job it was just handed.
  * `work` gets a FRESH session opened here, because BackgroundTasks run after
    the request session is closed (the same reason
    annotations.service.run_sync_in_background opens its own).
  * every status write (_set, set_progress) opens its OWN short session and
    commits at once. Not tidiness: progress written inside the `work`
    transaction would stay invisible to the poller until that transaction
    committed, i.e. until the run finished -- exactly when progress stops
    being useful.

MULTI-WORKER CAVEAT
-------------------
reap_orphans() assumes the starting process is the only one that could have
owned an unfinished row, which holds for entrypoint.sh and its single uvicorn
worker. Add --workers and each worker startup would fail the other workers'
in-flight jobs. Fixing that needs an owner/heartbeat column rather than a
bigger WHERE clause -- deliberately not built, as nothing runs multi-worker
today.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Awaitable, Callable, Optional

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.async_job import (  # re-exported so callers need one import
    JOB_TYPES,
    UNFINISHED_STATUSES,
)

logger = logging.getLogger(__name__)

JOB_SCHEMA_DISCOVERY = "schema_discovery"
JOB_CODE_DOMAIN_INDEX = "code_domain_index"

# How the UI phrases an orphaned run. Set by reap_orphans(), never by a task.
ORPHAN_ERROR = (
    "The server restarted while this run was in progress. "
    "No partial result was recorded; start it again."
)

_SELECT_COLS = (
    "id, tenant_id, job_type, datasource_id, schema_name, status, "
    "progress, result, error, created_by, created_at, started_at, finished_at"
)


# ---------------------------------------------------------------------------
# Wire contract -- shared by both routers so the endpoints poll identically
# ---------------------------------------------------------------------------

class JobAccepted(BaseModel):
    """202 body. `reused` is true when an identical run was already in flight."""
    job_id: str
    status: str
    reused: bool = False


class JobStatus(BaseModel):
    job_id: str
    job_type: str
    datasource_id: str
    schema_name: str
    status: str
    progress: Optional[str] = None
    # The summary the synchronous endpoint used to return, verbatim, so the
    # existing frontend success path works unchanged once polling resolves.
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    # Saves the poller from duplicating the status list.
    terminal: bool = False


def _row_to_status(row: Any) -> JobStatus:
    return JobStatus(
        job_id=str(row["id"]),
        job_type=row["job_type"],
        datasource_id=str(row["datasource_id"]),
        schema_name=row["schema_name"],
        status=row["status"],
        progress=row["progress"],
        result=row["result"],
        error=row["error"],
        created_at=row["created_at"].isoformat() if row["created_at"] else None,
        started_at=row["started_at"].isoformat() if row["started_at"] else None,
        finished_at=row["finished_at"].isoformat() if row["finished_at"] else None,
        terminal=row["status"] in ("succeeded", "failed"),
    )


def _jsonable(value: Any) -> Any:
    """
    Force a summary through JSON so it can land in a JSONB column. Summaries
    hold plain scalars and lists today, but `default=str` stops a stray UUID or
    datetime turning a finished run into a failed one at the very last step.
    """
    return json.loads(json.dumps(value, default=str))


# ---------------------------------------------------------------------------
# Request-scoped (caller session)
# ---------------------------------------------------------------------------

async def find_unfinished(
    *, tenant_id: str, job_type: str, datasource_id: str, schema_name: str, db: AsyncSession,
) -> Optional[JobStatus]:
    """
    The newest queued/running job for this exact target, if any.

    Makes the button idempotent: a double-click, or two admins pressing it at
    once, must not start two full schema embeds. The caller hands the existing
    job id back instead, so both clients poll the same run.
    """
    row = (await db.execute(
        text(f"""
            SELECT {_SELECT_COLS} FROM async_jobs
            WHERE tenant_id = :tid AND job_type = :jt
              AND datasource_id = CAST(:ds AS uuid) AND schema_name = :schema
              AND status = ANY(:unfinished)
            ORDER BY created_at DESC LIMIT 1
        """),
        {"tid": tenant_id, "jt": job_type, "ds": str(datasource_id),
         "schema": schema_name, "unfinished": list(UNFINISHED_STATUSES)},
    )).mappings().first()
    return _row_to_status(row) if row else None


async def latest(
    *, tenant_id: str, job_type: str, datasource_id: str, schema_name: str, db: AsyncSession,
) -> Optional[JobStatus]:
    """Most recent job for this target in any state -- what a tab shows on mount."""
    row = (await db.execute(
        text(f"""
            SELECT {_SELECT_COLS} FROM async_jobs
            WHERE tenant_id = :tid AND job_type = :jt
              AND datasource_id = CAST(:ds AS uuid) AND schema_name = :schema
            ORDER BY created_at DESC LIMIT 1
        """),
        {"tid": tenant_id, "jt": job_type, "ds": str(datasource_id), "schema": schema_name},
    )).mappings().first()
    return _row_to_status(row) if row else None


async def create_job(
    *, tenant_id: str, job_type: str, datasource_id: str, schema_name: str,
    created_by: Optional[str], db: AsyncSession,
) -> str:
    """
    Insert a queued row and return its id. Flushes only -- the ROUTER must
    commit before handing the id to the client (see SESSION DISCIPLINE).
    """
    if job_type not in JOB_TYPES:
        raise ValueError(f"unknown job_type {job_type!r}; expected one of {JOB_TYPES}")
    job_id = str(uuid.uuid4())
    await db.execute(
        text("""
            INSERT INTO async_jobs
                (id, tenant_id, job_type, datasource_id, schema_name, status, created_by)
            VALUES
                (CAST(:id AS uuid), :tid, :jt, CAST(:ds AS uuid), :schema, 'queued', :by)
        """),
        {"id": job_id, "tid": tenant_id, "jt": job_type,
         "ds": str(datasource_id), "schema": schema_name, "by": created_by},
    )
    await db.flush()
    return job_id


async def get_job(*, job_id: str, tenant_id: str, db: AsyncSession) -> Optional[JobStatus]:
    """
    One job, scoped to the caller tenant. Returns None for an id that does not
    exist OR belongs to another tenant -- the endpoint 404s either way, so a
    job id cannot be used to probe for another tenant's runs.
    """
    try:
        uuid.UUID(str(job_id))
    except (ValueError, AttributeError, TypeError):
        return None   # a malformed id is a 404, not a 500
    row = (await db.execute(
        text(f"SELECT {_SELECT_COLS} FROM async_jobs "
             "WHERE id = CAST(:id AS uuid) AND tenant_id = :tid"),
        {"id": str(job_id), "tid": tenant_id},
    )).mappings().first()
    return _row_to_status(row) if row else None


# ---------------------------------------------------------------------------
# Background-scoped (own short-lived sessions)
# ---------------------------------------------------------------------------

async def _set(job_id: str, assignments: str, params: dict[str, Any]) -> None:
    """
    One short UPDATE in its own committed session. Never raises: a status write
    failing must not take down the run it describes, and inside a
    BackgroundTask an exception has nowhere useful to go.
    """
    from app.db.session import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(
                text(f"UPDATE async_jobs SET {assignments} WHERE id = CAST(:id AS uuid)"),
                {**params, "id": str(job_id)},
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("async_jobs: status write failed for job %s: %s", job_id, exc)


async def set_progress(job_id: str, message: str) -> None:
    """
    Update the line the UI shows while polling. Safe to call as often as is
    useful -- one small UPDATE, committed in its own session so the poller sees
    it while `work` is still mid-transaction.
    """
    await _set(job_id, "progress = :msg", {"msg": message[:500]})


async def run_in_background(
    job_id: str,
    work: Callable[[AsyncSession], Awaitable[dict[str, Any]]],
) -> None:
    """
    Entry point for BackgroundTasks.add_task.

    `work` is an async callable taking a fresh AsyncSession and returning the
    summary dict to store as the result. It is called exactly once; this
    function owns the session, the commit and every status transition, and
    never propagates an exception.
    """
    from app.db.session import AsyncSessionLocal

    await _set(job_id, "status = 'running', started_at = now()", {})
    try:
        async with AsyncSessionLocal() as db:
            summary = await work(db)
            # `work` follows the services-flush convention, so the commit
            # belongs here. (index_code_domains also commits per source for
            # resumability; committing again is harmless.)
            await db.commit()
    except Exception as exc:  # noqa: BLE001 -- a background task must not crash
        logger.exception("async_jobs: job %s failed", job_id)
        await _set(
            job_id,
            "status = 'failed', error = :err, finished_at = now()",
            {"err": f"{type(exc).__name__}: {str(exc)[:500]}"},
        )
        return

    try:
        shaped = summary if isinstance(summary, dict) else {"result": summary}
        payload = json.dumps(_jsonable(shaped))
    except Exception as exc:  # noqa: BLE001
        logger.exception("async_jobs: job %s produced an unserialisable summary", job_id)
        await _set(
            job_id,
            "status = 'failed', error = :err, finished_at = now()",
            {"err": f"Result could not be stored: {type(exc).__name__}"},
        )
        return

    await _set(
        job_id,
        "status = 'succeeded', result = CAST(:res AS jsonb), progress = NULL, finished_at = now()",
        {"res": payload},
    )


def same_datasource(a: Any, b: Any) -> bool:
    """
    Compare two datasource ids by UUID value, not by string.

    A job row stores the canonical lowercase hyphenated form; the path
    parameter is whatever the caller typed. Comparing the raw strings would
    404 a perfectly valid job id because the caller used different casing.
    """
    try:
        return uuid.UUID(str(a)) == uuid.UUID(str(b))
    except (ValueError, AttributeError, TypeError):
        return False


async def reap_orphans() -> int:
    """
    Fail every row still queued/running at startup and return how many.

    Those rows belong to a process that no longer exists -- the container was
    redeployed or killed mid-run -- and without this the UI polls them forever.
    Called from the main.py lifespan. See MULTI-WORKER CAVEAT above before
    adding --workers.
    """
    from app.db.session import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                text("""
                    UPDATE async_jobs
                       SET status = 'failed', error = :err, finished_at = now()
                     WHERE status = ANY(:unfinished)
                """),
                {"err": ORPHAN_ERROR, "unfinished": list(UNFINISHED_STATUSES)},
            )
            await db.commit()
            n = res.rowcount or 0
    except Exception as exc:  # noqa: BLE001 -- never block startup
        logger.warning("async_jobs: orphan reap failed: %s", exc)
        return 0
    if n:
        logger.info("async_jobs: closed out %d orphaned job(s) from a previous process.", n)
    return n
