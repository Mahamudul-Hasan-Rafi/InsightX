"""
app/core/object_storage.py
────────────────────────────
Thin async wrapper around the MinIO Python SDK, used to store chat
artifacts (query-result CSV exports and saved chart snapshots — see
app/modules/artifacts/). See docs/MINIO_SETUP.md for how to stand up MinIO
itself and configure the MINIO_* settings this module reads.

WHY A WRAPPER
─────────────
The official `minio` Python SDK (https://pypi.org/project/minio/) is fully
SYNCHRONOUS — there is no official async client. Rather than sprinkle
`asyncio.to_thread(...)` calls all over app/modules/artifacts/service.py,
every blocking MinIO call is centralised here, behind a small async
interface. This mirrors how the rest of the codebase already treats other
synchronous drivers (pyodbc for MSSQL is always called via
`asyncio.to_thread` too — see schema_inspector.py's MSSQLDriver and
app/core/datasource_pool.py's `_MssqlThreadPool`).

WHAT THIS MODULE DOES NOT DO
──────────────────────────────
It has no opinion on WHAT gets stored or under what key — that's
app/modules/artifacts/service.py's job (it decides object keys, records
metadata rows in Postgres, and decides when an artifact should be created).
This module only knows how to talk to the bucket.
"""
from __future__ import annotations

import asyncio
import io
import logging
from datetime import timedelta
from functools import lru_cache
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)


@lru_cache()
def get_minio_client():
    """
    Lazily constructs the singleton MinIO client. @lru_cache (no args)
    gives the same "construct once, reuse everywhere" behaviour as
    app/core/config.py's `get_settings()`.

    Import of `minio` is deferred to inside this function (rather than a
    top-level `import minio`) so that environments which never touch chat
    artifacts don't need the `minio` package installed at all — consistent
    with how oracledb/pyodbc are imported lazily elsewhere in this codebase.
    """
    from minio import Minio
    print("minio client created")
    print(f"minio endpoint: {settings.minio_endpoint}")

    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key or None,
        secret_key=settings.minio_secret_key or None,
        secure=settings.minio_secure,
    )


async def ensure_bucket() -> None:
    """
    Creates the configured bucket if it doesn't already exist. Called once
    from app/main.py's lifespan startup — safe to call on every boot
    (idempotent: bucket_exists() short-circuits it to a no-op after the
    first successful run).
    """
    def _ensure() -> None:
        client = get_minio_client()
        print(f"minio bucket: {settings.minio_bucket}")
        if not client.bucket_exists(settings.minio_bucket):
            client.make_bucket(settings.minio_bucket)
            logger.info("Created MinIO bucket %r", settings.minio_bucket)

    try:
        await asyncio.to_thread(_ensure)
    except Exception:
        # Non-fatal at startup, matching the pattern main.py already uses
        # for the pgvector CREATE EXTENSION safety net below — chat
        # artifact upload will simply fail (and be logged) per-request if
        # MinIO is genuinely unreachable, rather than taking the whole API
        # down because an optional feature's backing store isn't up yet.
        logger.exception(
            "Could not verify/create MinIO bucket %r at startup — chat "
            "artifact storage will be unavailable until this is fixed. "
            "See docs/MINIO_SETUP.md.",
            settings.minio_bucket,
        )


async def upload_bytes(
    object_key: str,
    data:       bytes,
    content_type: str = "application/octet-stream",
) -> None:
    """Uploads an in-memory blob to the configured bucket under `object_key`."""
    def _put() -> None:
        client = get_minio_client()
        client.put_object(
            settings.minio_bucket,
            object_key,
            data=io.BytesIO(data),
            length=len(data),
            content_type=content_type,
        )

    await asyncio.to_thread(_put)


async def presigned_download_url(
    object_key: str,
    expiry_seconds: Optional[int] = None,
) -> str:
    """
    Returns a time-limited, pre-signed HTTPS URL the frontend can hand to
    the browser directly (an <a href> / window.open target) — the FastAPI
    backend is never in the download's data path, MinIO serves the bytes
    straight to the client's browser.
    """
    def _presign() -> str:
        try:
            from minio.error import S3Error
            client = get_minio_client()
            return client.presigned_get_object(
                settings.minio_bucket,
                object_key,
                expires=timedelta(
                    seconds=expiry_seconds or settings.minio_presigned_url_expiry_seconds
                ),
            )
        except S3Error as e:
            logger.error("Failed to generate presigned URL for %r: %s", object_key, e)
            raise

    return await asyncio.to_thread(_presign)


async def delete_object(object_key: str) -> None:
    def _delete() -> None:
        client = get_minio_client()
        client.remove_object(settings.minio_bucket, object_key)

    try:
        await asyncio.to_thread(_delete)
    except Exception:
        logger.warning("Failed to delete MinIO object %r (non-fatal)", object_key, exc_info=True)
