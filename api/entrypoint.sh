#!/bin/sh
# api/entrypoint.sh
#
# Container entrypoint for the API service.
#
#   1. Apply metadata-DB schema migrations (Alembic) BEFORE serving traffic.
#      `alembic upgrade head` is idempotent: a no-op when the DB is already at
#      head, so it is safe to run on every container start / restart.
#   2. Exec uvicorn (via `exec`, so it becomes PID 1 and receives signals for
#      clean shutdown).
#
# The DB may not be ready the instant the container starts (esp. on a cold
# `docker compose up`), so the upgrade is retried a few times before giving up.
set -eu

RETRIES=10
DELAY=3

echo "[entrypoint] Applying database migrations (alembic upgrade head)..."
i=1
while : ; do
    if alembic upgrade head; then
        echo "[entrypoint] Migrations applied."
        break
    fi
    if [ "$i" -ge "$RETRIES" ]; then
        echo "[entrypoint] ERROR: 'alembic upgrade head' failed after ${RETRIES} attempts." >&2
        exit 1
    fi
    echo "[entrypoint] Migration attempt ${i}/${RETRIES} failed (DB not ready?) — retrying in ${DELAY}s..."
    i=$((i + 1))
    sleep "$DELAY"
done

echo "[entrypoint] Starting API server..."
exec uvicorn app.main:app --host 0.0.0.0 --port 8091
