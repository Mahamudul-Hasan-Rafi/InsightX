"""
app/core/datasource_pool.py
────────────────────────────
Connection pooling for TARGET datasources — the user's Oracle / PostgreSQL /
MSSQL databases being *queried* — as distinct from the InsightX metadata
database (which already has its own SQLAlchemy pool; see app/db/session.py's
`pool_size` / `max_overflow` settings, untouched by this module).

WHY THIS EXISTS
───────────────
Before this module, every single chat query (app/modules/nl_query/executor.py)
and every schema-browse click (app/modules/datasources/schema_inspector.py)
opened a brand-new raw connection to the target database and closed it
immediately afterward — one `asyncpg.connect()` / `oracledb.connect_async()`
/ `pyodbc.connect()` per call, every time. That doesn't scale: with N
concurrent users, each firing chat queries against potentially different
datasources, every single query pays a full TCP handshake + authentication
round-trip before it can even start running SQL. Oracle and MSSQL connection
setup in particular is expensive (often hundreds of milliseconds to seconds,
not the few milliseconds a pooled connection costs).

This module keeps a small, bounded pool of already-authenticated connections
open per datasource and hands them out on demand, closing that gap.

DESIGN
──────
- One pool PER datasource_id, not one global pool — each target database has
  its own credentials, host, and engine, so pools can never be shared across
  datasources.
- Pools are created lazily on first use and cached in-process (this is
  in-memory, per-worker-process state — see the "Multi-worker deployments"
  note near the bottom of this file for what that means operationally).
- A background reaper (started from app/main.py's lifespan, see
  `start_idle_reaper`) closes pools that have gone unused for longer than
  `settings.datasource_pool_idle_seconds`, so a datasource nobody is
  querying doesn't hold connections open forever.
- Three engine-specific strategies behind one uniform interface:
    postgresql -> asyncpg.Pool                 (asyncpg has native async pooling)
    oracle     -> oracledb.AsyncConnectionPool  (python-oracledb >= 2.0 native async pooling)
    mssql      -> _MssqlThreadPool (below)      (pyodbc has no async or native pool —
                                                  hand-rolled thread-safe pool of
                                                  blocking connections, borrowed via
                                                  asyncio.to_thread so the event loop
                                                  never blocks)
- ONE call site for every caller — app/modules/nl_query/executor.py and
  app/modules/datasources/schema_inspector.py both just do:

      async with pool_manager.connection(datasource_id, config) as conn:
          ...use conn exactly like a fresh, unpooled connection...

  `conn` is the engine-native connection object (asyncpg.Connection /
  oracledb.AsyncConnection / pyodbc.Connection). This module only manages
  pool lifecycle — it never builds or runs SQL itself.

WHEN A POOL GOES STALE
───────────────────────
Datasource credentials never change in place in this codebase — there is no
"edit datasource" endpoint, only register / re-test / deactivate / delete
(see app/modules/datasources/router.py). So only two events require actively
tearing a pool down, and both are wired in app/modules/datasources/service.py:
  1. `delete_datasource()`   — credentials are gone; keeping the pool open
                                would leak connections to a now-unregistered
                                database.
  2. `deactivate_datasource()` — not strictly required for correctness, but
                                there's no reason to keep connections open to
                                a datasource the user just turned off.

MULTI-WORKER DEPLOYMENTS
─────────────────────────
This registry lives in a single Python process's memory. If InsightX is ever
run with multiple uvicorn/gunicorn worker processes, each worker gets its
OWN independent set of pools — e.g. `datasource_pool_max_size=10` with 4
workers means up to 40 connections to one target database, not 10. Size
`datasource_pool_max_size` with that multiplication in mind, or (for a
larger future deployment) swap this for a connection-pooling proxy such as
Oracle's own pooled listener / pgbouncer sitting in front of the target
databases. For the current single-worker deployment this is not a concern.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import queue
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

from app.core.config import settings

logger = logging.getLogger(__name__)


# ═════════════════════════════════════════════════════════════════════════
# MSSQL: pyodbc is purely synchronous and has no built-in pool, so this is a
# minimal thread-safe pool built on a bounded queue.Queue. All blocking work
# (queue.get with a timeout, and pyodbc.connect() itself) runs on a worker
# thread via asyncio.to_thread — the event loop itself is never blocked.
# ═════════════════════════════════════════════════════════════════════════
class _MssqlThreadPool:
    def __init__(self, connect_fn: Callable[[], Any], max_size: int, acquire_timeout: float):
        self._connect_fn = connect_fn          # () -> pyodbc.Connection, synchronous
        self._max_size = max_size
        self._acquire_timeout = acquire_timeout
        self._idle: "queue.Queue[Any]" = queue.Queue(maxsize=max_size)
        self._created = 0
        self._lock = asyncio.Lock()            # guards self._created only

    async def acquire(self) -> Any:
        # Fast path: an idle connection is already sitting in the queue.
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            pass

        # Slow path A: we haven't hit max_size yet — open a new connection.
        async with self._lock:
            if self._created < self._max_size:
                self._created += 1
                try:
                    return await asyncio.to_thread(self._connect_fn)
                except Exception:
                    self._created -= 1
                    raise

        # Slow path B: pool is fully saturated — block on a worker thread
        # until a connection is released back, or give up after the timeout.
        # (queue.Queue.get's own timeout is what actually bounds this call;
        # an asyncio-level timeout wrapper wouldn't stop the worker thread.)
        def _blocking_get():
            return self._idle.get(timeout=self._acquire_timeout)

        try:
            return await asyncio.to_thread(_blocking_get)
        except queue.Empty:
            raise TimeoutError(
                f"Timed out after {self._acquire_timeout}s waiting for a free "
                f"MSSQL connection (pool max_size={self._max_size})."
            )

    async def release(self, conn: Any, *, discard: bool = False) -> None:
        if discard:
            await asyncio.to_thread(_safe_close, conn)
            async with self._lock:
                self._created -= 1
            return
        try:
            self._idle.put_nowait(conn)
        except queue.Full:
            # Shouldn't happen — we only ever release what acquire() handed
            # out — but never leak a connection if it somehow does.
            await asyncio.to_thread(_safe_close, conn)
            async with self._lock:
                self._created -= 1

    async def close_all(self) -> None:
        while True:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                break
            await asyncio.to_thread(_safe_close, conn)
        self._created = 0


def _safe_close(conn: Any) -> None:
    try:
        conn.close()
    except Exception:
        pass


def _build_mssql_connection_string(config: dict) -> str:
    """
    Re-derives the ODBC connection string for pooling purposes.

    This intentionally mirrors (rather than imports) the string-building
    logic already duplicated between app/modules/datasources/drivers/
    mssql_driver.py's `_sync_test_mssql` and schema_inspector.py's
    `MSSQLDriver._connection_string` — both are private, call-site-specific
    builders on classes/functions not meant to be reused externally. Keep
    all three in sync if the connection-string format ever changes.
    """
    from app.modules.datasources.drivers.mssql_driver import _get_odbc_driver

    auth_method = config["auth_method"]
    credentials = config["credentials"]
    tls = config.get("tls") or {}
    encrypt = bool(tls.get("enabled")) or auth_method == "azure_ad"

    parts = [
        f"DRIVER={{{_get_odbc_driver()}}}",
        f"SERVER={config['host']},{int(config['port'])}",
        f"DATABASE={config['database']}",
        "Connection Timeout=10",
        f"Encrypt={'yes' if encrypt else 'no'}",
    ]
    if encrypt:
        trust = "no" if tls.get("verify_server_cert", True) else "yes"
        parts.append(f"TrustServerCertificate={trust}")

    if auth_method == "password":
        parts += [f"UID={credentials['username']}", f"PWD={credentials['password']}"]
    elif auth_method == "windows":
        parts.append("Trusted_Connection=yes")
        if credentials.get("domain") and credentials.get("username"):
            parts.append(f"UID={credentials['domain']}\\{credentials['username']}")
            if credentials.get("password"):
                parts.append(f"PWD={credentials['password']}")
    elif auth_method != "azure_ad":
        raise ValueError(f"MSSQL pooling not supported for auth method: {auth_method}")

    return ";".join(parts)


def _build_mssql_connect_fn(config: dict) -> Callable[[], Any]:
    """Returns a zero-arg synchronous function that opens ONE new pyodbc connection."""
    import pyodbc

    conn_str = _build_mssql_connection_string(config)
    auth_method = config["auth_method"]
    credentials = config["credentials"]

    if auth_method == "azure_ad":
        import struct
        token = credentials["access_token"].encode("utf-16-le")
        token_struct = struct.pack(f"<I{len(token)}s", len(token), token)

        def _connect() -> Any:
            return pyodbc.connect(conn_str, attrs_before={1256: token_struct})
    else:
        def _connect() -> Any:
            return pyodbc.connect(conn_str)

    return _connect


def _build_mssql_pool(config: dict) -> _MssqlThreadPool:
    return _MssqlThreadPool(
        connect_fn=_build_mssql_connect_fn(config),
        max_size=settings.datasource_pool_max_size,
        acquire_timeout=settings.datasource_pool_acquire_timeout_seconds,
    )


# ═════════════════════════════════════════════════════════════════════════
# PostgreSQL / Oracle pool builders
# ═════════════════════════════════════════════════════════════════════════

async def _build_postgres_pool(config: dict):
    import asyncpg
    from app.modules.datasources.drivers.postgres_driver import _build_ssl_context

    creds = config.get("credentials", {})
    return await asyncpg.create_pool(
        host=config["host"],
        port=int(config["port"]),
        database=config["database"],
        user=creds.get("username") or creds.get("user", ""),
        password=creds.get("password", ""),
        ssl=_build_ssl_context(config.get("tls") or {}),
        min_size=settings.datasource_pool_min_size,
        max_size=settings.datasource_pool_max_size,
        # Trims the pool back down to min_size after a burst of activity —
        # keeps a datasource that briefly spiked from holding max_size
        # connections open indefinitely.
        max_inactive_connection_lifetime=settings.datasource_pool_idle_seconds,
        # NOTE: deliberately NOT setting command_timeout here. Query-level
        # timeout enforcement stays exactly as it was pre-pooling — a
        # `SET statement_timeout = ...` issued per-query in
        # app/modules/nl_query/executor.py's _execute_postgres(), which
        # raises asyncpg.exceptions.QueryCanceledError on expiry (a specific
        # exception that function already catches and re-raises with a
        # clear message). Setting command_timeout here too would add a
        # SECOND, client-side timeout that raises asyncio.TimeoutError
        # instead — a different exception type landing in a different
        # branch of that function's error handling.
    )


async def _build_oracle_pool(config: dict):
    try:
        import oracledb
    except ImportError:
        raise RuntimeError(
            "The 'oracledb' package is not installed. Run: pip install oracledb"
        )
    from app.modules.datasources.drivers.oracle_driver import _build_connect_string

    auth_method = config.get("auth_method", "password")
    credentials = config.get("credentials", {})
    dsn = _build_connect_string(config)

    kwargs: dict[str, Any] = dict(
        dsn=dsn,
        min=settings.datasource_pool_min_size,
        max=settings.datasource_pool_max_size,
        increment=1,
    )
    if auth_method == "password":
        kwargs["user"] = credentials["username"]
        kwargs["password"] = credentials["password"]
    elif auth_method == "wallet":
        kwargs["wallet_location"] = credentials["wallet_location"]
        kwargs["wallet_password"] = credentials.get("wallet_password")
        if credentials.get("username"):
            kwargs["user"] = credentials["username"]
    elif auth_method == "kerberos":
        kwargs["user"] = f"/{credentials['principal']}"
        kwargs["externalauth"] = True
        # Externally-authenticated pools cannot be homogeneous (oracledb
        # requires this combination — see python-oracledb's pooling docs).
        kwargs["homogeneous"] = False
    else:
        raise ValueError(f"Unsupported Oracle auth method for pooling: {auth_method!r}")

    if not hasattr(oracledb, "create_pool_async"):
        raise RuntimeError(
            "Installed `oracledb` version does not provide create_pool_async(). "
            "Upgrade to python-oracledb >= 2.0 to enable Oracle connection "
            "pooling (pip install --upgrade oracledb)."
        )

    # NOTE: depending on the installed oracledb version, create_pool_async()
    # may or may not itself need to be awaited (pool *creation* is lazy in
    # some versions — connections are opened on first acquire() — and
    # synchronous in others). Handle both shapes rather than assuming one.
    pool = oracledb.create_pool_async(**kwargs)
    if inspect.isawaitable(pool):
        pool = await pool
    return pool


async def _build_pool(engine: str, config: dict) -> Any:
    if engine == "postgresql":
        return await _build_postgres_pool(config)
    if engine == "oracle":
        return await _build_oracle_pool(config)
    if engine == "mssql":
        return _build_mssql_pool(config)
    raise ValueError(f"Connection pooling not supported for engine: {engine!r}")


async def _acquire(engine: str, pool: Any) -> Any:
    if engine in ("postgresql", "oracle"):
        try:
            return await asyncio.wait_for(
                pool.acquire(), timeout=settings.datasource_pool_acquire_timeout_seconds
            )
        except asyncio.TimeoutError:
            raise TimeoutError(
                f"Timed out after {settings.datasource_pool_acquire_timeout_seconds}s "
                f"waiting for a free {engine} connection from the pool."
            )
    if engine == "mssql":
        # _MssqlThreadPool.acquire() enforces its own timeout internally.
        return await pool.acquire()
    raise ValueError(f"Unknown pooled engine: {engine!r}")


async def _release(engine: str, pool: Any, conn: Any, *, discard: bool) -> None:
    if engine in ("postgresql", "oracle"):
        # Both asyncpg and python-oracledb pools are documented to detect a
        # connection left in a bad state when it's released, and to
        # silently close + replace it rather than returning it to
        # circulation — we don't need to (and shouldn't) second-guess that
        # by closing the connection ourselves first.
        await pool.release(conn)
    elif engine == "mssql":
        # Our hand-rolled pool has no such health-checking, so we do it
        # explicitly here: a connection we know just failed is closed and
        # NOT returned to the queue; a healthy one goes back for reuse.
        await pool.release(conn, discard=discard)
    else:
        raise ValueError(f"Unknown pooled engine: {engine!r}")


async def _close_pool(engine: str, pool: Any) -> None:
    if engine in ("postgresql", "oracle"):
        result = pool.close()
        if inspect.isawaitable(result):
            await result
    elif engine == "mssql":
        await pool.close_all()


# ═════════════════════════════════════════════════════════════════════════
# The manager itself
# ═════════════════════════════════════════════════════════════════════════

@dataclass
class _PoolEntry:
    engine: str
    pool: Any                      # asyncpg.Pool | oracledb.AsyncConnectionPool | _MssqlThreadPool
    last_used: float = field(default_factory=time.monotonic)


class DatasourcePoolManager:
    """Process-wide registry of one connection pool per datasource_id."""

    def __init__(self) -> None:
        self._pools: dict[str, _PoolEntry] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._registry_lock = asyncio.Lock()

    async def _get_or_create_lock(self, datasource_id: str) -> asyncio.Lock:
        async with self._registry_lock:
            lock = self._locks.get(datasource_id)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[datasource_id] = lock
            return lock

    async def _get_pool(self, datasource_id: str, config: dict) -> _PoolEntry:
        entry = self._pools.get(datasource_id)
        if entry is not None:
            entry.last_used = time.monotonic()
            return entry

        # One lock per datasource_id: concurrent first-queries against
        # DIFFERENT datasources don't serialize on each other, but two
        # concurrent first-queries against the SAME datasource don't both
        # race to build a duplicate pool.
        lock = await self._get_or_create_lock(datasource_id)
        async with lock:
            entry = self._pools.get(datasource_id)  # re-check after acquiring the lock
            if entry is not None:
                entry.last_used = time.monotonic()
                return entry

            engine = config.get("engine", "")
            pool = await _build_pool(engine, config)
            entry = _PoolEntry(engine=engine, pool=pool)
            self._pools[datasource_id] = entry
            logger.info(
                "Opened new %s connection pool for datasource %s (min=%d, max=%d)",
                engine, datasource_id,
                settings.datasource_pool_min_size, settings.datasource_pool_max_size,
            )
            return entry

    @asynccontextmanager
    async def connection(self, datasource_id: str, config: dict) -> AsyncIterator[Any]:
        """
        The one call site every caller uses:

            async with pool_manager.connection(datasource_id, config) as conn:
                ...use conn exactly like a fresh, unpooled connection...

        `config` is the dict produced by
        app/modules/datasources/service.py's `_datasource_runtime_config()`
        (decrypted credentials + connection details) — it MUST include a
        `"datasource_id"` key so this manager can key pools correctly; that
        key is injected by `_datasource_runtime_config()` itself.
        """
        entry = await self._get_pool(datasource_id, config)
        conn = await _acquire(entry.engine, entry.pool)
        discard = False
        try:
            yield conn
        except BaseException:
            # A connection that just threw is more likely broken than
            # healthy (dropped network, killed session, statement timeout
            # that desynced the protocol, ...) — flag it for discard rather
            # than silent reuse. See _release()'s per-engine handling above.
            #
            # BaseException, not Exception: asyncio.CancelledError (raised
            # here when chat's "cancel_message" calls task.cancel() on an
            # in-flight query) is a BaseException, not an Exception, since
            # Python 3.8. A bare `except Exception` misses it entirely, so a
            # cancelled mid-query connection was being released back to the
            # pool marked healthy despite being yanked out from under a live
            # cursor.execute()/fetch() — silently degrading the pool under
            # repeated cancellations. Re-raising immediately preserves normal
            # cancellation propagation; only the discard flag changes.
            discard = True
            raise
        finally:
            await _release(entry.engine, entry.pool, conn, discard=discard)

    async def invalidate(self, datasource_id: str) -> None:
        """Closes and forgets the pool for one datasource. Safe to call if none exists."""
        entry = self._pools.pop(datasource_id, None)
        if entry is None:
            return
        try:
            await _close_pool(entry.engine, entry.pool)
        except Exception:
            logger.exception("Error closing connection pool for datasource %s", datasource_id)
        logger.info("Closed connection pool for datasource %s", datasource_id)

    async def close_all(self) -> None:
        """Closes every pool. Called once, from app/main.py's lifespan shutdown."""
        for datasource_id in list(self._pools.keys()):
            await self.invalidate(datasource_id)

    async def reap_idle(self, max_idle_seconds: float) -> int:
        """Closes pools unused for longer than max_idle_seconds. Returns the count closed."""
        now = time.monotonic()
        stale = [
            ds_id for ds_id, entry in self._pools.items()
            if (now - entry.last_used) > max_idle_seconds
        ]
        for ds_id in stale:
            await self.invalidate(ds_id)
        return len(stale)

    def stats(self) -> dict[str, dict]:
        """Lightweight introspection, e.g. for a debug/admin endpoint."""
        now = time.monotonic()
        return {
            ds_id: {"engine": entry.engine, "idle_seconds": round(now - entry.last_used, 1)}
            for ds_id, entry in self._pools.items()
        }


# Module-level singleton — imported as `from app.core.datasource_pool import pool_manager`
# everywhere it's needed, mirroring the `settings = get_settings()` singleton
# pattern already used in app/core/config.py.
pool_manager = DatasourcePoolManager()


async def _idle_reaper_loop() -> None:
    """Background task: periodically closes pools nobody has used in a while."""
    interval = settings.datasource_pool_reaper_interval_seconds
    while True:
        await asyncio.sleep(interval)
        try:
            closed = await pool_manager.reap_idle(settings.datasource_pool_idle_seconds)
            if closed:
                logger.info("Idle-pool reaper closed %d unused datasource pool(s).", closed)
        except Exception:
            logger.exception("Idle-pool reaper iteration failed (will retry next interval).")


def start_idle_reaper() -> asyncio.Task:
    """Called once from app/main.py's lifespan startup. Cancel the returned task on shutdown."""
    return asyncio.create_task(_idle_reaper_loop(), name="datasource-pool-idle-reaper")
