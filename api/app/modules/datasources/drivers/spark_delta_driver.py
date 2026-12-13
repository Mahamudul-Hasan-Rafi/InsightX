# api/app/modules/datasources/drivers/spark_delta_driver.py
#
# PURPOSE:
#   Adapter that wraps Apache Spark Connect to test a Delta Lakehouse
#   connection and to run SQL against a catalog of Delta tables.
#
#   The user's Delta Lake sits on HDFS (or GCS) and is registered in a Spark
#   catalog (typically `spark_catalog.<database>.<table>`); the client talks
#   to a running Spark Connect gRPC server (`sc://host:port`) rather than
#   spinning up a local SparkSession, so this backend needs only the
#   lightweight `pyspark[connect]` client — no local Spark or Hadoop install.
#
# LIBRARY:
#   pyspark-client (the Connect-only client, no JVM and no bundled Spark jars).
#   Its version must match the server's: see infra/spark-cluster/README.md.
#
# SESSION CACHING:
#   Spark Connect sessions are thread-safe on the client and cheap once
#   established. This module keeps ONE `SparkSession` per datasource_id in a
#   process-wide dict, protected by an asyncio.Lock. This mirrors the intent
#   of app/core/datasource_pool.py (per-datasource resource) but is much
#   simpler because a Spark Connect session multiplexes queries internally —
#   there is nothing to check in/out per query.
#
# THREAD SAFETY:
#   pyspark's DataFrame API is fully synchronous. Every call from an async
#   FastAPI handler is wrapped in `asyncio.to_thread(...)` so the event loop
#   is never blocked, matching the pattern schema_inspector.py already uses
#   for MSSQL via pyodbc.

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import socket
import threading
import time
import uuid
from typing import Any, Optional

from app.core.iap_tunnel_manager import (
    TunnelConfig,
    iap_tunnel_manager,
)

logger = logging.getLogger(__name__)

# Bounded time budget for a single pyspark call.
#
# pyspark's Spark Connect client has an aggressive built-in retry policy
# and no supported public knob to shorten it — a failed first call can
# retry for MINUTES before it gives up with `RETRIES_EXCEEDED`, holding
# a worker thread the whole time. Every Spark call in this driver goes
# through _run_bounded() below with these deadlines so a single hung
# session cannot pin an OS thread indefinitely (which would in turn
# prevent uvicorn's shutdown-time executor.join() from completing).
_SPARK_OPEN_TIMEOUT_SECONDS  = 45   # SparkSession.builder.remote().getOrCreate()
_SPARK_PROBE_TIMEOUT_SECONDS = 30   # SELECT 1 round trip

async def _run_bounded(fn, *args, timeout: float):
    """Run a blocking `fn(*args)` on a DAEMON thread with an async timeout.

    We deliberately do NOT use `asyncio.to_thread` / a shared
    ThreadPoolExecutor here:

    * `asyncio.to_thread` uses the loop's default executor, whose threads
      block uvicorn shutdown for the executor's full grace period when a
      hung task lives inside them ("The executor did not finishing
      joining its threads within 300 seconds"). pyspark's Spark Connect
      client has an unshortenable retry loop, so a bad first call CAN
      easily hold the thread for minutes.
    * ThreadPoolExecutor also refuses to let us set the worker `daemon`
      flag from an initializer — the worker is already active by the
      time the initializer runs, so `setattr(thread, "daemon", True)`
      raises `RuntimeError: cannot set daemon status of active thread`.

    Spawning a fresh `threading.Thread(daemon=True)` per call is simple,
    has no state-across-calls to worry about, and — because daemon
    threads don't block interpreter exit — a stuck pyspark call cannot
    prevent the API process from shutting down.
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def _runner() -> None:
        try:
            setter, value = _set_result_if_pending, fn(*args)
        except BaseException as exc:  # noqa: BLE001 — forwarded verbatim
            setter, value = _set_exception_if_pending, exc
        try:
            loop.call_soon_threadsafe(setter, fut, value)
        except RuntimeError:
            pass   # the caller timed out and its event loop has since closed

    threading.Thread(
        target=_runner,
        name="spark-delta-bounded",
        daemon=True,
    ).start()

    return await asyncio.wait_for(fut, timeout=timeout)


def _set_result_if_pending(fut: asyncio.Future, value) -> None:
    if not fut.done():
        fut.set_result(value)


def _set_exception_if_pending(fut: asyncio.Future, exc: BaseException) -> None:
    if not fut.done():
        fut.set_exception(exc)

# Cheap pre-flight probe. pyspark's gRPC client retries UNAVAILABLE
# indefinitely by default and will keep the worker thread alive even after
# our outer asyncio timeout fires — a Windows-firewall-blocked port
# effectively leaks a Python thread per test attempt. A 2-second TCP probe
# up-front turns "endpoint unreachable" into a fast, classifiable failure
# instead of a 30-second grpc hang.
_TCP_PROBE_TIMEOUT = 2.0

# Per-datasource SparkSession cache. Populated lazily on first use; entries
# are dropped by drop_session() when a datasource is deactivated or deleted.
_SESSIONS: dict[str, Any] = {}
_SESSIONS_LOCK = asyncio.Lock()

# spark.sql.shuffle.partitions is a property of the SESSION, not of one query.
# When the KG optimizer sets it per query, two concurrent questions on one
# datasource would overwrite each other's value, so that path takes this lock
# for "set + run". Without the optimizer nothing is set and nothing is locked.
_CONF_LOCKS: dict[str, asyncio.Lock] = {}


def conf_lock(datasource_id: str) -> asyncio.Lock:
    return _CONF_LOCKS.setdefault(str(datasource_id), asyncio.Lock())


def is_stale_session_error(exc: BaseException) -> bool:
    """True when the server no longer knows our session (it was restarted)."""
    text = str(exc)
    return "INVALID_HANDLE.SESSION" in text or "SESSION_CHANGED" in text or "NO_ACTIVE_SESSION" in text

# Fallback key used for ad-hoc (pre-save) connection tests, where the caller
# has no datasource_id yet. Cached separately so a test attempt against a
# different endpoint before saving does not poison a saved-datasource cache.
_TEST_KEY_PREFIX = "__test__:"


def _iap_config_from(config: dict) -> Optional[TunnelConfig]:
    """
    Return a TunnelConfig if this datasource is configured for GCP IAP
    tunneling, else None (direct-connect mode). The credentials block is
    the single source of truth — direct-mode datasources will not carry
    any gcp_* fields.
    """
    creds = config.get("credentials") or {}
    if not isinstance(creds, dict):
        return None
    if creds.get("connection_mode") != "gcp_iap":
        return None
    return TunnelConfig(
        project=str(creds["gcp_project"]).strip(),
        zone=str(creds["gcp_zone"]).strip(),
        instance=str(creds["gcp_instance"]).strip(),
        remote_port=int(creds.get("gcp_remote_port") or 15002),
    )


async def _resolve_endpoint(config: dict) -> tuple[str, int]:
    """
    Return the (host, port) the SparkSession should actually connect to.

    Direct mode: the payload's own host/port.
    IAP mode:    localhost + the local port ensure_tunnel() bound to the
                 auto-managed `gcloud compute start-iap-tunnel` subprocess.
    """
    iap = _iap_config_from(config)
    if iap is None:
        return str(config["host"]).strip(), int(config["port"])

    # Every acquisition health-probes the existing tunnel and restarts it
    # if the subprocess died or the local port went cold — the SparkSession
    # never sees a stale endpoint.
    ds_id = config.get("datasource_id")
    if not ds_id:
        # Pre-save connection test — use a stable per-instance sentinel key
        # so a save immediately after a test can re-use the same tunnel
        # rather than orphaning it.
        ds_id = f"__test__:{iap.project}/{iap.zone}/{iap.instance}:{iap.remote_port}"
    local_port = await iap_tunnel_manager.ensure_tunnel(str(ds_id), iap)
    return "127.0.0.1", local_port


async def _build_remote_url(config: dict) -> str:
    """
    Compose the Spark Connect remote URL from a datasource config.

    Direct mode examples:
        host=localhost, port=15002, no token
            -> "sc://localhost:15002"

        host=spark.internal, port=15002, token=xyz
            -> "sc://spark.internal:15002/;token=xyz"

    IAP mode:
        localhost + the managed tunnel's local port, e.g.
            -> "sc://127.0.0.1:57312"

    The `;token=` param is Spark Connect's documented mechanism for passing
    a bearer credential to the server (the server side then decides how to
    validate it — no-op for anonymous deployments).
    """
    host, port = await _resolve_endpoint(config)
    creds = config.get("credentials") or {}
    token: Optional[str] = None
    if isinstance(creds, dict):
        raw = creds.get("token")
        # Whitespace-only counts as "no token": pyspark's Spark Connect
        # client AUTO-ENABLES TLS when it sees a token in the URL (Spark's
        # own security policy — a bearer credential must never traverse
        # plaintext). Sending any token to a plain-gRPC Spark Connect
        # server therefore produces an SSL_ERROR_SSL: WRONG_VERSION_NUMBER
        # on every handshake because pyspark speaks TLS to a server that
        # replies in plaintext. An accidental character in the UI's
        # Bearer Token field would silently break otherwise-fine
        # anonymous connections, so treat whitespace as unset.
        if isinstance(raw, str) and raw.strip():
            token = raw.strip()

    base = f"sc://{host}:{port}"
    if token:
        # Spark Connect parses params after "/;" — one round trip only.
        return f"{base}/;token={token}"
    return base


def _sync_tcp_probe(host: str, port: int) -> None:
    """Raise ConnectionError immediately if the TCP port isn't accepting.

    Called before `SparkSession.builder.remote(...).getOrCreate()` because
    pyspark's underlying gRPC channel will otherwise hang on retries — its
    own connect deadline is not honored when the remote host silently drops
    (Windows Firewall) or refuses (no listener), and there is no supported
    knob to shorten it from the client side.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(_TCP_PROBE_TIMEOUT)
        try:
            sock.connect((host, port))
        except (socket.timeout, TimeoutError) as exc:
            raise ConnectionError(
                f"Spark Connect endpoint {host}:{port} did not respond within "
                f"{_TCP_PROBE_TIMEOUT}s. The port is blocked by a firewall or "
                f"the server is not running."
            ) from exc
        except (ConnectionRefusedError, OSError) as exc:
            raise ConnectionError(
                f"Spark Connect endpoint {host}:{port} refused the connection. "
                f"No Spark Connect server is listening at that address."
            ) from exc


def _sync_open_session(remote: str, host: str, port: int) -> Any:
    """Open a fresh Spark Connect SparkSession. Runs on a worker thread."""
    # Pre-flight the TCP endpoint so a wrong host/port fails in ~2s with a
    # clear message rather than hanging the entire request on gRPC retries.
    _sync_tcp_probe(host, port)

    # Deferred import so `import app.modules.datasources.drivers` never pays
    # the pyspark import cost when the app has no Delta datasource wired up.
    from pyspark.sql.connect.session import SparkSession

    # create(), NOT getOrCreate(): the latter returns whatever session this
    # PROCESS already has, ignoring `remote`. With two Delta datasources the
    # second one would silently query the first one's cluster.
    return SparkSession.builder.remote(remote).create()


def _sync_close_session(session: Any) -> None:
    """Best-effort teardown of a cached SparkSession — never raises."""
    try:
        session.stop()
    except Exception:
        pass


async def _get_or_create_session(config: dict) -> Any:
    """
    Return the cached SparkSession for this datasource, opening one if none
    exists yet. Keyed by `datasource_id` for saved datasources, or by a
    per-endpoint sentinel for pre-save tests.

    For IAP-tunneled datasources this ALSO ensures the underlying
    `gcloud compute start-iap-tunnel` subprocess is up and healthy — the
    tunnel manager handles subprocess spawn / health-check / restart, and
    _resolve_endpoint returns the localhost port it bound to.
    """
    ds_id = config.get("datasource_id")
    # _build_remote_url is now async because IAP mode may need to spawn a
    # tunnel subprocess before it knows the local port to include in the URL.
    remote = await _build_remote_url(config)
    # Re-resolve host/port so the TCP pre-flight probes the RESOLVED
    # endpoint (localhost + managed port in IAP mode, not the payload's
    # original host/port which are unused in IAP mode).
    host, port = await _resolve_endpoint(config)

    key = str(ds_id) if ds_id else f"{_TEST_KEY_PREFIX}{remote}"

    existing = _SESSIONS.get(key)
    if existing is not None:
        return existing

    async with _SESSIONS_LOCK:
        # Re-check after acquiring the lock — a concurrent caller may have
        # opened the session while we were waiting (same pattern
        # DatasourcePoolManager._get_pool uses).
        existing = _SESSIONS.get(key)
        if existing is not None:
            return existing

        try:
            session = await _run_bounded(
                _sync_open_session, remote, host, port,
                timeout=_SPARK_OPEN_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise ConnectionError(
                f"Spark Connect handshake to {remote} did not complete within "
                f"{_SPARK_OPEN_TIMEOUT_SECONDS}s. The tunnel is reachable but "
                "the Spark Connect server is not responding — check that the "
                "Spark Connect service is running and that its version "
                "matches the client (pyspark-client 4.1.2)."
            ) from exc
        _SESSIONS[key] = session
        logger.info("Opened Spark Connect session for %s (remote=%s)", key, remote)
        return session


async def drop_session(datasource_id: str) -> None:
    """
    Close and forget the cached SparkSession for a datasource, AND stop the
    managed IAP tunnel if one is up for it. Called from
    service.deactivate_datasource() / delete_datasource() when the
    datasource is going away, mirroring `pool_manager.invalidate()`.
    Safe to call if nothing is cached.
    """
    session = _SESSIONS.pop(str(datasource_id), None)
    if session is not None:
        # Close bounded too — a stuck session should not block deactivate.
        try:
            await _run_bounded(_sync_close_session, session, timeout=5)
        except asyncio.TimeoutError:
            pass
        logger.info("Closed Spark Connect session for datasource %s", datasource_id)
    # Independent of whether a SparkSession existed — IAP mode datasources
    # may have failed to open a session but still have a live tunnel to
    # tear down (e.g. session-open failed due to Spark server error, but
    # the gcloud subprocess is still running fine and holding a port).
    await iap_tunnel_manager.stop(str(datasource_id))


async def drop_all_sessions() -> None:
    """Close every session and IAP tunnel. Called once, at API shutdown."""
    for key in list(_SESSIONS):
        await drop_session(key)
    await iap_tunnel_manager.stop_all()


# ---------------------------------------------------------------------------
# Query execution
# ---------------------------------------------------------------------------

def _sync_run_tagged(session: Any, sql: str, max_rows: int, tag: str,
                     conf: dict[str, str] | None) -> tuple[list[str], list[list]]:
    """Runs on a worker thread. The tag lets a timeout stop the work server-side."""
    for key, value in (conf or {}).items():
        session.conf.set(key, value)
    session.addTag(tag)   # tags are thread-local, and this thread is ours alone
    df = session.sql(sql).limit(max_rows)
    columns = list(df.columns)
    return columns, [list(row) for row in df.collect()]


async def run_query(config: dict, sql: str, max_rows: int, *, timeout: float,
                    conf: dict[str, str] | None = None) -> tuple[list[str], list[list]]:
    """
    Run one statement and return (columns, rows of raw Python values).

    - On timeout the statement is INTERRUPTED on the cluster. Giving up only on
      the client would leave it occupying executors and slowing later queries.
    - If the server was restarted, the dead session is replaced once.
    """
    for attempt in (1, 2):
        session = await _get_or_create_session(config)
        tag = f"insightx-{uuid.uuid4().hex}"
        try:
            return await _run_bounded(_sync_run_tagged, session, sql, max_rows, tag, conf,
                                      timeout=timeout)
        except asyncio.TimeoutError:
            try:
                await _run_bounded(session.interruptTag, tag, timeout=5)
            except Exception:
                logger.warning("Could not interrupt timed-out Spark query %s", tag, exc_info=True)
            raise
        except Exception as exc:
            if attempt == 1 and is_stale_session_error(exc):
                logger.info("Spark Connect session expired; reconnecting.")
                await drop_session(str(config.get("datasource_id")))
                continue
            raise
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# Connection test — non-destructive, mirrors the other drivers' contract
# ---------------------------------------------------------------------------

def _sync_probe(session: Any) -> None:
    """Cheap round-trip that proves the Spark Connect channel is live."""
    # `spark.sql("SELECT 1").collect()` triggers a full plan+execute round
    # trip end-to-end, so a successful call confirms the server accepted the
    # request and returned a result — the Spark equivalent of `SELECT 1`.
    session.sql("SELECT 1").collect()


async def test_spark_delta_connection(config: dict) -> dict:
    """
    Tests a Delta Lakehouse (Spark Connect) datasource.

    Non-destructive — only `SELECT 1` is executed. The SparkSession stays in
    the process-wide cache on success so the very next call (schema browse
    or NL query) reuses it without paying the connection cost again.
    """
    start_ms = int(time.time() * 1000)
    try:
        session = await _get_or_create_session(config)
        try:
            await _run_bounded(
                _sync_probe, session,
                timeout=_SPARK_PROBE_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise ConnectionError(
                f"Spark Connect probe (SELECT 1) did not return within "
                f"{_SPARK_PROBE_TIMEOUT_SECONDS}s. The tunnel is up and the "
                "Spark Connect server accepted the connection, but never "
                "executed the query — the Spark cluster may be overloaded, "
                "still starting up, or in a degraded state."
            ) from exc
        return {"success": True, "latency_ms": int(time.time() * 1000) - start_ms}
    except Exception as exc:
        # Do NOT cache a broken session — drop it so the next attempt tries
        # a fresh SparkSession.builder.remote() instead of reusing a channel
        # that already failed authentication or handshake. We deliberately
        # do NOT stop the IAP tunnel on a Spark-side failure — if the
        # SparkSession threw because the Spark master was momentarily
        # unhealthy, the tunnel is still fine and the retry should reuse it.
        # The tunnel manager's own health check handles the case where the
        # tunnel itself is what died.
        ds_id = config.get("datasource_id")
        try:
            remote = await _build_remote_url(config)
        except Exception:
            remote = "<unresolved>"
        key = str(ds_id) if ds_id else f"{_TEST_KEY_PREFIX}{remote}"
        stale = _SESSIONS.pop(key, None)
        if stale is not None:
            try:
                await _run_bounded(_sync_close_session, stale, timeout=5)
            except asyncio.TimeoutError:
                pass
        return {
            "success":    False,
            "latency_ms": int(time.time() * 1000) - start_ms,
            "raw_error":  exc,
        }
