"""async_jobs: job status for long-running operations

Revision ID: 0035_async_jobs
Revises: 0034_merge_context_schema
Create Date: 2026-11-26

WHY THIS EXISTS
---------------
Schema Discovery (POST /knowledge-graph/{ds}/discover) and code-domain
indexing (POST /code-domains/{ds}/index) ran synchronously: the browser held
one request open for the whole run, with a client-side ceiling of 15 and 10
minutes respectively. Chunking the embedding calls removed the per-request
Ollama timeout but not the total wall-clock, so a wide enough schema could
still blow the browser's ceiling on a run the server then finished fine --
reported as a ReadTimeout 502 on ORBHRM.

Both endpoints now return 202 with a job id and do the work in a
BackgroundTask. Nothing holds a request open, so there is no duration ceiling;
the frontend polls instead. This table is what makes the outcome outlive the
request that started it.

See app/db/models/async_job.py for the column-by-column rationale (including
why this is a table rather than an in-memory dict, and why datasource_id is
deliberately not a foreign key) and app/core/async_jobs.py for the reaper that
closes out rows whose process died mid-run.

Idempotent: every statement is guarded, so a re-run is a no-op.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0035_async_jobs"
down_revision: Union[str, Sequence[str], None] = "0034_merge_context_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Column types mirror app/db/models/async_job.py exactly -- if they drift,
    # the next `alembic revision --autogenerate` reports spurious changes.
    # Note status has NO server default: the model sets it Python-side only.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS async_jobs (
            id             UUID         PRIMARY KEY,
            tenant_id      VARCHAR(100) NOT NULL,
            job_type       VARCHAR(40)  NOT NULL,
            datasource_id  UUID         NOT NULL,
            schema_name    VARCHAR(255) NOT NULL,
            status         VARCHAR(20)  NOT NULL,
            progress       TEXT,
            result         JSONB,
            error          TEXT,
            created_by     VARCHAR(100),
            created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
            started_at     TIMESTAMPTZ,
            finished_at    TIMESTAMPTZ,
            CONSTRAINT chk_async_job_type
                CHECK (job_type IN ('schema_discovery', 'code_domain_index')),
            CONSTRAINT chk_async_job_status
                CHECK (status IN ('queued', 'running', 'succeeded', 'failed'))
        )
        """
    )
    # Serves the duplicate-run guard ("any unfinished job for this target?")
    # and the most-recent-job lookup a tab does on mount.
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_async_jobs_target
            ON async_jobs (tenant_id, datasource_id, job_type, created_at)
        """
    )


def downgrade() -> None:
    # Dropping the table loses run history, which is acceptable: no other table
    # references it (datasource_id is intentionally not a FK) and nothing reads
    # a job row after its run finished other than the UI that was polling it.
    op.execute("DROP INDEX IF EXISTS idx_async_jobs_target")
    op.execute("DROP TABLE IF EXISTS async_jobs")
