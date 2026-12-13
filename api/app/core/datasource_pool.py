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
from typing import Any, AsyncIterator, Callable, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

# Ceiling on a graceful asyncpg pool close before falling back to terminate().
# asyncpg's close() waits for every checked-out connection to be released, so
# without a bound one long-running query could stall shutdown (or a connection
# update) indefinitely. Not a setting: it is a safety valve, not a knob.
_POOL_CLOSE_TIMEOUT_SECONDS = 10.0


# ═════════════════════════════════════════════════════════════════════════
# Telemetry
#
# This module emitted NOTHING until now, and that absence cost real time: an
# unreachable Oracle host produced a generic acquire timeout, which reads
# identically to genuine pool exhaustion. Three instruments make the two
# distinguishable at a glance, which is exactly the question an operator has
# at 2am:
#
#   connections  opened vs busy per datasource  -> "is the pool saturated?"
#   duration     acquire wait                   -> "is it slow or is it dead?"
#   timeouts     counter, split by cause        -> "and which of the two?"
#
# Labels are engine + a `state`/`cause` dimension. Deliberately NOT keyed by
# datasource_id: that is unbounded as datasources are added, and Prometheus
# cardinality is a real cost. Per-datasource detail belongs in a span.
# Instruments are created lazily on first use so importing this module never
# depends on observability being configured; when OTel is off, get_meter
# returns a no-op meter and every record() below is a no-op.
# ═════════════════════════════════════════════════════════════════════════

_metrics_cache: dict[str, Any] = {}


def _pool_metrics() -> dict[str, Any]:
    if not _metrics_cache:
        from app.core.observability import get_meter
        meter = get_meter("insightx.datasource")
        _metrics_cache["connections"] = meter.create_up_down_counter(
            name="insightx.datasource.pool.connections",
            unit="{connection}",
            description="Target-datasource pooled connections, by engine and state",
        )
        _metrics_cache["acquire_ms"] = meter.create_histogram(
            name="insightx.datasource.acquire.duration",
            unit="ms",
            description="Time spent waiting for a pooled target-datasource connection",
        )
        _metrics_cache["timeouts"] = meter.create_counter(
            name="insightx.datasource.acquire.timeouts",
            unit="{timeout}",
            description="Pooled-connection acquire timeouts, by engine and cause",
        )
    return _metrics_cache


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
        self._closed = False                   # see close_all()
        self._lock = asyncio.Lock()            # guards _created and _closed

    async def acquire(self) -> Any:
        # A closed pool must never hand out a connection. Without this,
        # close_all()'s reset of _created re-armed the pool: a caller that
        # had already resolved the _PoolEntry but not yet acquired would find
        # an empty queue and _created == 0, and open a BRAND-NEW connection to
        # the old configuration after the pool was supposedly torn down. The
        # asyncpg and oracledb pools are structurally immune to this because
        # their own close() marks the driver pool closed; this hand-rolled one
        # needs the flag.
        if self._closed:
            raise RuntimeError(
                "MSSQL connection pool is closed (the datasource was updated, "
                "deactivated or deleted). Retry — the next request builds a "
                "fresh pool from the current configuration."
            )

        # Fast path: an idle connection is already sitting in the queue.
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            pass

        # Slow path A: we haven't hit max_size yet — open a new connection.
        async with self._lock:
            if self._closed:
                raise RuntimeError("MSSQL connection pool is closed.")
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
        # A connection coming back to a CLOSED pool must be closed, never
        # re-queued. Previously it was put back onto the idle queue of a pool
        # that nothing could reach any more, silently leaking a live session
        # to the OLD database for as long as anything held a reference —
        # precisely across an apply_connection_update cutover, which is the
        # one moment it matters.
        if discard or self._closed:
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
        """
        Close every idle connection and mark the pool dead.

        Sets `_closed` INSTEAD OF resetting `_created = 0`, which is what the
        previous version did. That reset was wrong twice over:

        1. It re-armed the pool — see acquire()'s guard for the interleaving
           that let a closed pool open a fresh connection to the old config.
        2. It was the only mutation of `_created` made OUTSIDE `self._lock`,
           violating this class's own documented invariant, and it drove the
           counter negative when a checked-out connection was later discarded.

        Connections still checked out are handled on their way back in
        release(), which now closes rather than re-queues them. That matches
        what _close_pool()'s docstring already promises: tearing down
        in-flight borrows is the intended behaviour, not an accident.
        """
        async with self._lock:
            self._closed = True

        while True:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                break
            await asyncio.to_thread(_safe_close, conn)
            async with self._lock:
                self._created -= 1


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
        # getmode is LOAD-BEARING. The driver default is POOL_GETMODE_WAIT,
        # under which acquire() blocks FOREVER when no session can be
        # obtained — including when the Oracle server itself is refusing new
        # sessions (ORA-02391 exceeded simultaneous SESSIONS_PER_USER,
        # ORA-00018 maximum number of sessions exceeded). The real error is
        # then never raised and never logged; all anyone ever sees is our own
        # client-side timeout, which points at the wrong layer entirely and
        # cost real debugging time.
        #
        # TIMEDWAIT makes the DRIVER own the wait and surface its own error,
        # which also lets _acquire() stop wrapping acquire() in
        # asyncio.wait_for — cancelling an in-flight acquire can leave the
        # pool's internal accounting believing a slot is held by nobody.
        getmode=oracledb.POOL_GETMODE_TIMEDWAIT,
        # Oracle wants milliseconds here; our setting is in seconds.
        wait_timeout=int(settings.datasource_pool_acquire_timeout_seconds * 1000),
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


def _pool_stats(engine: str, pool: Any) -> str:
    """
    Best-effort "how full is this pool" string for diagnostics.

    Pool exhaustion used to surface as a bare timeout with no indication of
    whether the pool was genuinely saturated, or whether the SERVER was
    refusing sessions while the pool sat mostly idle. Those have completely
    different fixes, and the message is the only place to tell them apart.
    """
    try:
        if engine == "oracle":
            return f"opened={pool.opened} busy={pool.busy} max={pool.max}"
        if engine == "postgresql":
            return (
                f"size={pool.get_size()} idle={pool.get_idle_size()} "
                f"max={pool.get_max_size()}"
            )
    except Exception:  # a stats read must never mask the real error
        pass
    return "stats unavailable"


def _is_oracle_acquire_timeout(exc: BaseException) -> bool:
    """
    True when an oracledb error is the TIMEDWAIT expiry (DPY-4005) rather
    than a genuine connection/auth failure — the two need different messages.
    """
    err = getattr(exc, "args", [None])[0]
    full_code = getattr(err, "full_code", "") or ""
    return full_code == "DPY-4005" or "DPY-4005" in str(exc)


def _open_count(engine: str, pool: Any) -> Optional[int]:
    """
    How many connections this pool has actually ESTABLISHED, or None if the
    driver won't say. Zero is the signal that matters — see _acquire_message.
    """
    try:
        if engine == "oracle":
            return int(pool.opened)
        if engine == "postgresql":
            return int(pool.get_size())
    except Exception:
        pass
    return None


def _acquire_message(engine: str, pool: Any, timeout: float) -> str:
    """
    Turn an acquire timeout into a message that names the RIGHT problem.

    This distinction cost real debugging time, so it is worth being explicit
    about: an acquire timeout has two completely different causes, and the
    remedies point in opposite directions.

      opened == 0  The pool never established a single session. Nothing is
                   being held, so nothing can be exhausted — the database is
                   simply unreachable (host down, wrong port, firewall/VPN,
                   listener not accepting). Telling the operator to look at
                   pool sizing or SESSIONS_PER_USER here sends them hunting
                   for a leak that does not exist.

      opened > 0   Sessions exist but none came free within the timeout. NOW
                   it is genuinely contention or exhaustion.
    """
    stats = _pool_stats(engine, pool)
    if _open_count(engine, pool) == 0:
        return (
            f"Could not open a connection to the {engine} server within "
            f"{timeout}s. The pool is empty ({stats}) — no session was ever "
            f"established — so this is a CONNECTIVITY problem, not pool "
            f"exhaustion: check that the host and port are reachable from "
            f"the API server (firewall / VPN / listener), and that the "
            f"credentials are still valid."
        )
    return (
        f"Timed out after {timeout}s waiting for a free {engine} connection "
        f"from the pool ({stats}). Every pooled session is busy — either "
        f"raise DATASOURCE_POOL_MAX_SIZE, or look for a query holding a "
        f"connection far longer than expected."
    )


async def _acquire(engine: str, pool: Any) -> Any:
    timeout = settings.datasource_pool_acquire_timeout_seconds
    _started = time.perf_counter()

    def _record(outcome: str) -> None:
        """
        Emit acquire duration, and on a timeout also the CAUSE.

        `cause` is the whole point of this metric: "exhausted" (the pool has
        connections and none came free) and "unreachable" (the pool has none
        at all, so the database is not answering) look identical in a bare
        timeout, and they have opposite remedies. `_open_count(...) == 0` is
        the discriminator — see _acquire_message.
        """
        try:
            m = _pool_metrics()
            m["acquire_ms"].record(
                (time.perf_counter() - _started) * 1000.0,
                {"insightx.engine": engine, "insightx.outcome": outcome},
            )
            if outcome == "timeout":
                opened = _open_count(engine, pool)
                m["timeouts"].add(1, {
                    "insightx.engine": engine,
                    "insightx.cause": "unreachable" if opened == 0 else "exhausted",
                })
        except Exception:
            # Telemetry must never break a query.
            pass

    # NOTE: neither branch below wraps acquire() in asyncio.wait_for any more.
    # Both drivers take a native timeout, and cancelling an in-flight acquire
    # (which is what wait_for does on expiry) risks stranding a slot that the
    # pool has already committed to the cancelled waiter — a leak that
    # compounds, since each lost slot makes the next timeout likelier.
    if engine == "postgresql":
        try:
            conn = await pool.acquire(timeout=timeout)
            _record("ok")
            return conn
        except asyncio.TimeoutError:
            _record("timeout")
            raise TimeoutError(_acquire_message(engine, pool, timeout))

    if engine == "oracle":
        # The wait is enforced by the driver via getmode=TIMEDWAIT +
        # wait_timeout (see _build_oracle_pool). Anything else propagates
        # unchanged so a real ORA- error keeps its own message.
        try:
            conn = await pool.acquire()
            _record("ok")
            return conn
        except Exception as exc:
            if _is_oracle_acquire_timeout(exc):
                _record("timeout")
                raise TimeoutError(
                    _acquire_message(engine, pool, timeout)
                ) from exc
            _record("error")
            raise

    if engine == "mssql":
        # _MssqlThreadPool.acquire() enforces its own timeout internally.
        try:
            conn = await pool.acquire()
            _record("ok")
            return conn
        except TimeoutError:
            _record("timeout")
            raise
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
    """
    Closes a pool, INCLUDING one that still has connections checked out.

    `force` is the whole point. python-oracledb's `close()` defaults to
    `force=False` and RAISES when the pool still has busy connections; the
    caller then treated the pool as closed while its Oracle sessions stayed
    open forever. Since every caller here has already decided the pool must
    go (credentials changed, datasource deleted/deactivated, or shutdown),
    tearing down in-flight borrows is the intended behaviour — leaving the
    sessions alive is strictly worse than interrupting them.
    """
    if engine == "oracle":
        result = pool.close(force=True)
        if inspect.isawaitable(result):
            await result
    elif engine == "postgresql":
        # asyncpg's close() waits for checked-out connections to be released,
        # which can hang behind a long query. terminate() is the forceful
        # equivalent and is synchronous; close() is preferred but must not be
        # allowed to block shutdown indefinitely.
        try:
            await asyncio.wait_for(
                pool.close(), timeout=_POOL_CLOSE_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            logger.warning(
                "asyncpg pool close timed out after %ss; terminating instead",
                _POOL_CLOSE_TIMEOUT_SECONDS,
            )
            pool.terminate()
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
        # Busy-connection gauge. An UpDownCounter incremented on borrow and
        # decremented on release gives "how many are checked out right now" —
        # the number that distinguishes a saturated pool from an idle one, and
        # the one nothing in this app could previously report.
        try:
            _pool_metrics()["connections"].add(
                1, {"insightx.engine": entry.engine, "insightx.state": "busy"},
            )
        except Exception:
            pass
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
            try:
                _pool_metrics()["connections"].add(
                    -1, {"insightx.engine": entry.engine, "insightx.state": "busy"},
                )
            except Exception:
                pass
            await _release(entry.engine, entry.pool, conn, discard=discard)

    async def invalidate(self, datasource_id: str) -> None:
        """
        Closes and forgets the pool for one datasource. Safe to call if none exists.

        ORDERING IS LOAD-BEARING — this used to leak entire pools.

        The previous version popped the entry FIRST, then attempted the close,
        then swallowed any failure and logged success unconditionally. Since
        oracledb's `close()` raises on a pool with busy connections (it
        defaulted to `force=False`), invalidating a pool that was actively
        serving a request left it unreachable with up to `max` Oracle sessions
        still open, nothing able to retry the close, and a log line claiming
        it had been closed. The next request built a fresh pool, so the
        sessions accumulated against the server's SESSIONS_PER_USER limit
        until it refused new ones — at which point every datasource operation
        started timing out and only a process restart recovered it.

        Now: close first (forcefully — see _close_pool), and only drop the
        registry entry once the pool is genuinely gone. If the close still
        fails, the entry is dropped anyway to avoid handing out connections
        from a pool we've decided is invalid, but it is logged as a leak
        rather than as a success so it is visible instead of silent.

        Delta Lakehouse keeps a Spark Connect session instead of a pool, in
        its own driver. It is dropped here because every caller that must not
        keep talking to the OLD database (deactivate, delete, repoint, the
        preview key) already calls invalidate(), so none can forget it.
        """
        from app.modules.datasources.drivers.spark_delta_driver import drop_session
        await drop_session(datasource_id)

        entry = self._pools.get(datasource_id)
        if entry is None:
            return

        try:
            await _close_pool(entry.engine, entry.pool)
            self._pools.pop(datasource_id, None)
            logger.info("Closed connection pool for datasource %s", datasource_id)
        except Exception:
            self._pools.pop(datasource_id, None)
            logger.exception(
                "LEAKED connection pool for datasource %s — close failed, so its "
                "server-side sessions may remain open until this process exits (%s)",
                datasource_id,
                _pool_stats(entry.engine, entry.pool),
            )

    async def close_all(self) -> None:
        """Closes every pool. Called once, from app/main.py's lifespan shutdown."""
        for datasource_id in list(self._pools.keys()):
            await self.invalidate(datasource_id)
        # Spark Connect sessions and their managed IAP tunnels (a gcloud child
        # process would otherwise outlive the API).
        from app.modules.datasources.drivers.spark_delta_driver import drop_all_sessions
        await drop_all_sessions()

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
