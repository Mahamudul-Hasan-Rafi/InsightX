"""Live schema timeouts must reach the user with a real reason, before the browser gives up.

Offline: no database is contacted.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.config import settings
from app.modules.datasources import schema_inspector, service
from app.modules.datasources.service import DatasourceConnectionError

# web/lib/utils/auth-fetch.utils.ts REQUEST_TIMEOUT_MS, in seconds.
BROWSER_CEILING_SECONDS = 20


def test_columns_deadline_sits_between_the_pool_and_the_browser():
    # Above the pool's acquire timeout, so a busy pool reports itself instead of
    # this deadline cancelling an in-flight acquire; below the browser's ceiling,
    # so the server always answers first.
    deadline = schema_inspector._TABLE_COLUMNS_TIMEOUT
    assert settings.datasource_pool_acquire_timeout_seconds < deadline < BROWSER_CEILING_SECONDS


@pytest.mark.asyncio
async def test_pool_timeout_message_is_passed_through():
    async def busy_pool():
        raise TimeoutError("Timed out after 15s waiting for a free oracle connection from the pool")

    with pytest.raises(DatasourceConnectionError) as info:
        await service._run_live_schema_op("oracle", busy_pool())
    # Not classify_error's "connection attempt timed out after 10 seconds".
    assert "waiting for a free oracle connection" in str(info.value)


@pytest.mark.asyncio
async def test_bare_deadline_gets_a_readable_message():
    async def slow():
        await asyncio.wait_for(asyncio.sleep(1), timeout=0.01)   # empty message

    with pytest.raises(DatasourceConnectionError) as info:
        await service._run_live_schema_op("oracle", slow())
    assert "did not answer in time" in str(info.value)
