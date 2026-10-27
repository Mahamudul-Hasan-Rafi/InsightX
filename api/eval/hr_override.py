"""
eval/hr_override.py
────────────────────
Point the "HR Database" registration at a different Oracle server FOR THE
DURATION OF ONE EVAL PROCESS, without touching the shared metadata database.

WHY
───
The registered "HR Database" datasource (id 4a969ece-…) is where every ORBHRM
annotation, embedding and relationship lives — 118 tables, 2,095 annotated
columns. Its server at 10.11.204.76:1525 no longer has the `orbhrm` service
registered (DPY-6001), so every SQL benchmark against it fails at execution.
The same schema is now served elsewhere.

Repointing the registration (PUT /datasources/{id}/connection) would fix it
for everyone — but the metadata database is SHARED, and that is a decision for
whoever owns the environment, not for a benchmark run. This patches the
runtime config in memory instead: annotations stay keyed by the same
datasource_id, nothing is written, and the override dies with the process.

HOW
───
Set all of these in the environment before running an eval module:

    HR_DB_HOST=10.11.204.205  HR_DB_PORT=1521  HR_DB_SERVICE=ORCLPDB
    HR_DB_USER=...            HR_DB_PASSWORD=...

and call `install()` before the first pipeline invocation (the eval runners do
this themselves). With any variable missing, install() is a no-op and the
registration is used as stored. Credentials are read from the environment
only — never written to disk, never logged.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

HR_DATASOURCE_NAME = "HR Database"
_VARS = ("HR_DB_HOST", "HR_DB_PORT", "HR_DB_SERVICE", "HR_DB_USER", "HR_DB_PASSWORD")


def install() -> bool:
    """Patch the runtime-config builder for the HR datasource. True if active."""
    if not all(os.environ.get(v) for v in _VARS):
        return False

    from app.modules.datasources import service as ds_service

    original = ds_service._datasource_runtime_config
    if getattr(original, "_hr_override", False):
        return True   # already installed in this process

    host, port = os.environ["HR_DB_HOST"], int(os.environ["HR_DB_PORT"])
    service = os.environ["HR_DB_SERVICE"]
    user, password = os.environ["HR_DB_USER"], os.environ["HR_DB_PASSWORD"]

    def patched(datasource, *, check_active: bool = True) -> dict:
        if datasource.name != HR_DATASOURCE_NAME:
            return original(datasource, check_active=check_active)
        cfg = original(datasource, check_active=check_active)
        creds = ds_service.decrypt(datasource.encrypted_credentials)
        creds = {**creds, "username": user, "password": password}
        return ds_service._build_runtime_config(
            pool_key=str(datasource.id), engine=datasource.engine,
            host=host, port=port, database=service,
            oracle_connection_type="service_name",
            auth_method="password", credentials=creds, tls=None,
        ) if cfg else cfg

    patched._hr_override = True  # type: ignore[attr-defined]
    ds_service._datasource_runtime_config = patched
    logger.warning("eval: %s connection overridden in memory -> %s:%s/%s",
                   HR_DATASOURCE_NAME, host, port, service)
    return True
