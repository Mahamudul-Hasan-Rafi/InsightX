# api/app/core/iap_tunnel_manager.py
#
# PURPOSE
# ───────
# Owns the lifetime of one `gcloud compute start-iap-tunnel` subprocess per
# datasource_id, so a Delta Lakehouse datasource pointed at a GCP Dataproc
# cluster can always be queried "within a session" — the tunnel is spawned
# on first use, health-checked before each acquisition, transparently
# restarted if it dies, and torn down when the datasource is deactivated
# or deleted. From the SparkSession's perspective it always talks to a
# live `localhost:<local_port>` — the IAP dance is invisible.
#
# WHY A SUBPROCESS RATHER THAN A PYTHON IAP CLIENT
# ────────────────────────────────────────────────
# Spark Connect's `SparkSession.builder.remote()` does not expose gRPC
# channel-interceptor hooks, so an IAP OAuth token cannot be injected into
# its channel without patching pyspark. Google's own recommendation for
# IAP + a gRPC client that doesn't natively support IAP auth is exactly
# this subprocess-tunnel pattern (`gcloud compute start-iap-tunnel`
# already handles token refresh and TCP-over-HTTPS relay on our behalf).
#
# WHY NOT USE THE EXISTING datasource_pool.py MANAGER
# ───────────────────────────────────────────────────
# `datasource_pool.py` manages DB CONNECTION POOLS, not OS subprocesses —
# very different lifecycle (fork/exec, port allocation, health checks via
# TCP probe rather than borrow/release semantics). Kept separate for the
# same reason `spark_delta_driver._SESSIONS` sits outside the pool
# manager: subprocesses aren't asyncpg / oracledb connections.
#
# LOCAL PORT ALLOCATION
# ─────────────────────
# We bind a fresh ephemeral port per datasource once (never reused across
# datasources within the same process) so multiple Delta datasources can
# coexist without port collisions. The chosen port is cached on the
# TunnelEntry — the datasource record does NOT store it; the user only
# ever sees the logical GCP config (project / zone / instance / remote
# port), and the local port is an internal implementation detail.

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# --- Timings ---
# `gcloud compute start-iap-tunnel` typically prints "Listening on port [X]"
# in 5–15s on a cold auth cache, sub-second on a warm one. Give it 30s.
_TUNNEL_READY_TIMEOUT     = 30.0
# TCP probe interval — cheap enough to run before every acquire().
_TUNNEL_HEALTH_PROBE_TIMEOUT = 1.5
# How long to wait for gcloud to exit gracefully when we shut it down.
_TUNNEL_STOP_GRACE_SECONDS = 5.0


class IAPUnavailableError(RuntimeError):
    """gcloud CLI is missing or not on PATH."""


class IAPTunnelStartError(RuntimeError):
    """Tunnel subprocess started but never became reachable."""


@dataclass
class TunnelConfig:
    """The user-facing GCP identifiers, taken from the datasource credentials."""
    project:      str
    zone:         str
    instance:     str
    remote_port:  int = 15002


@dataclass
class _TunnelEntry:
    process:    subprocess.Popen
    local_port: int
    config:     TunnelConfig
    started_at: float = field(default_factory=time.monotonic)
    # Rolling in-memory tail of the gcloud subprocess's stdout, kept up to
    # date by a daemon reader thread (see _start_stdout_drainer). This is
    # what lets us:
    #   (a) never let the OS stdout pipe fill up — an unread PIPE causes
    #       gcloud to block on writes, which stalls the tunnel silently
    #       (the exact bug that made a SparkSession opened through the
    #       tunnel hang indefinitely on its first SQL round trip);
    #   (b) still surface a meaningful error snippet when gcloud dies
    #       unexpectedly (we splice the last few lines into the exception
    #       message).
    log_tail: deque = field(default_factory=lambda: deque(maxlen=200))


def _find_gcloud_executable() -> Optional[str]:
    """
    Locate a WORKING gcloud on this host.

    On Windows there are commonly two independent Cloud SDK installs — the
    machine-wide one under `C:\\Program Files (x86)\\` and the per-user one
    under `%LOCALAPPDATA%\\Google\\Cloud SDK\\`. The per-user install ships
    a bundled Python interpreter and its own `gcloud auth` credentials; the
    machine-wide install often lacks `lib/gcloud.py` after a partial
    upgrade AND depends on the system PATH picking up its own bundled
    Python. Prefer the per-user install first — that's what the interactive
    Windows terminal picks up when a user types `gcloud`, so it's the one
    the user has actually authenticated (`gcloud auth login`) into.

    PATH lookup is checked LAST rather than first because a Python child
    process typically inherits a truncated PATH from the parent uvicorn
    process (services, IDE-launched shells, etc.) that misses the per-user
    Cloud SDK entry even when a fresh interactive `cmd` has it.
    """
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA", "")
        candidates: list[str] = []
        if local_appdata:
            candidates.append(
                os.path.join(
                    local_appdata,
                    "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd",
                )
            )
        userprofile = os.environ.get("USERPROFILE", "")
        if userprofile:
            candidates.append(
                os.path.join(
                    userprofile,
                    "AppData", "Local", "Google", "Cloud SDK",
                    "google-cloud-sdk", "bin", "gcloud.cmd",
                )
            )
        # Machine-wide install — checked AFTER per-user because it's the
        # one that's commonly half-broken. Kept as a fallback so hosts
        # where the SDK was only installed system-wide still work.
        candidates.append(
            r"C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"
        )
        candidates.append(
            r"C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"
        )
        for c in candidates:
            if os.path.isfile(c):
                return c

    # POSIX / catch-all: honor whatever the environment says.
    resolved = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    if resolved:
        return resolved
    return None


def _pick_free_local_port() -> int:
    """Ask the OS for a currently-unused ephemeral TCP port."""
    # SO_REUSEADDR isn't needed here — we open, ask for port 0 (kernel picks
    # a free one), read what we got, then close so gcloud can bind it a
    # moment later. There is a theoretical race between our close() and
    # gcloud's bind() but ephemeral-range collisions are unlikely enough
    # in practice that we do not add a retry loop.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _tcp_reachable(host: str, port: int, timeout: float) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect((host, port))
            return True
        except (socket.timeout, ConnectionRefusedError, OSError):
            return False


class IAPTunnelManager:
    """Process-wide registry — one `gcloud` subprocess per datasource_id."""

    def __init__(self) -> None:
        self._tunnels: dict[str, _TunnelEntry] = {}
        self._locks:   dict[str, asyncio.Lock] = {}
        self._registry_lock = asyncio.Lock()

    async def _get_or_create_lock(self, datasource_id: str) -> asyncio.Lock:
        async with self._registry_lock:
            lock = self._locks.get(datasource_id)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[datasource_id] = lock
            return lock

    async def ensure_tunnel(
        self,
        datasource_id: str,
        tunnel_config: TunnelConfig,
    ) -> int:
        """
        Guarantee that a healthy IAP tunnel is reachable on some local port
        for this datasource. Returns that port. Spawns / respawns the
        `gcloud` subprocess as needed. Concurrent calls for the same
        datasource are serialised by a per-datasource lock (concurrent
        calls for DIFFERENT datasources are not — each has its own tunnel).
        """
        lock = await self._get_or_create_lock(datasource_id)
        async with lock:
            entry = self._tunnels.get(datasource_id)

            # ── Fast path: tunnel already up and reachable ────────────────
            if entry is not None and self._entry_is_healthy(entry):
                return entry.local_port

            # ── Restart path: dead subprocess or dead port — clean up ─────
            if entry is not None:
                logger.info(
                    "IAP tunnel for datasource %s is unhealthy — restarting.",
                    datasource_id,
                )
                await self._stop_entry(entry)
                self._tunnels.pop(datasource_id, None)

            # ── Cold-start path ───────────────────────────────────────────
            entry = await asyncio.to_thread(self._spawn_tunnel_sync, tunnel_config)
            self._tunnels[datasource_id] = entry
            logger.info(
                "IAP tunnel up for datasource %s: project=%s zone=%s instance=%s "
                "remote=%d local=%d",
                datasource_id,
                tunnel_config.project, tunnel_config.zone, tunnel_config.instance,
                tunnel_config.remote_port, entry.local_port,
            )
            return entry.local_port

    def _entry_is_healthy(self, entry: _TunnelEntry) -> bool:
        """A tunnel is healthy iff its subprocess is alive AND its local port answers."""
        if entry.process.poll() is not None:
            return False   # subprocess exited
        return _tcp_reachable("127.0.0.1", entry.local_port, _TUNNEL_HEALTH_PROBE_TIMEOUT)

    @staticmethod
    def _start_stdout_drainer(proc: subprocess.Popen, tail: deque) -> None:
        """Daemon thread that continuously drains gcloud's stdout into `tail`.

        Without this, the OS pipe buffer (typically 64 KiB) fills after
        startup and gcloud blocks on its next `write()` — the tunnel then
        appears to be up (TCP probe passes) but is actually stalled: any
        Spark Connect gRPC call over it hangs indefinitely. The drainer
        keeps the pipe empty so gcloud never blocks. Marked daemon so it
        cannot prevent process exit if a probe misses closing the pipe.
        """
        def _drain() -> None:
            if proc.stdout is None:
                return
            try:
                for line in iter(proc.stdout.readline, ""):
                    if not line:
                        break
                    tail.append(line.rstrip("\r\n"))
            except Exception:
                pass  # pipe closed / process gone — drainer exits quietly
        t = threading.Thread(
            target=_drain,
            name=f"iap-tunnel-drain-{proc.pid}",
            daemon=True,
        )
        t.start()

    def _spawn_tunnel_sync(self, cfg: TunnelConfig) -> _TunnelEntry:
        """Fork gcloud, then block until the local port answers TCP or the timeout fires."""
        gcloud = _find_gcloud_executable()
        if gcloud is None:
            raise IAPUnavailableError(
                "The `gcloud` CLI is not installed or not on PATH. Install the "
                "Google Cloud SDK (https://cloud.google.com/sdk/docs/install) "
                "and authenticate with `gcloud auth login` before using an "
                "IAP-tunneled Delta Lakehouse datasource."
            )

        local_port = _pick_free_local_port()

        # gcloud compute start-iap-tunnel <instance> <remote-port>
        #   --local-host-port=localhost:<local_port>
        #   --zone=<zone> --project=<project>
        #
        # We deliberately use the Windows-safe subprocess flags: no shell, no
        # signal group tricks that break on non-POSIX. On POSIX we set a new
        # session so we can SIGTERM the whole gcloud process group later
        # (gcloud spawns child helpers for the WebSocket relay).
        argv = [
            gcloud,
            "compute", "start-iap-tunnel",
            cfg.instance, str(cfg.remote_port),
            f"--local-host-port=localhost:{local_port}",
            f"--zone={cfg.zone}",
            f"--project={cfg.project}",
            # Explicit verbosity so parse issues surface in the log stream.
            "--verbosity=info",
        ]
        popen_kwargs: dict = dict(
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        if sys.platform == "win32":
            # New process group so KeyboardInterrupt in the parent doesn't
            # kill the tunnel, and so we can send CTRL_BREAK on shutdown.
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(argv, **popen_kwargs)

        # Start draining stdout IMMEDIATELY, before the readiness loop —
        # if we wait until after the tunnel is up, a chatty startup can
        # fill the 64 KiB pipe buffer and cause gcloud to block, which
        # freezes the tunnel silently and hangs the very first Spark
        # Connect request through it.
        tail: deque = deque(maxlen=200)
        self._start_stdout_drainer(proc, tail)

        # Wait for the tunnel to accept connections. gcloud prints "Listening
        # on port [X]" when ready — probing the port is a stronger signal
        # (proves both the subprocess and the underlying IAP relay are up).
        deadline = time.monotonic() + _TUNNEL_READY_TIMEOUT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                # gcloud exited before we saw a listener — most commonly an
                # auth failure ("Reauthentication required"), a missing IAM
                # role (roles/iap.tunnelResourceAccessor), or a wrong
                # project/zone/instance triple. Give the drainer a moment
                # to flush the last chunk before we read the tail.
                time.sleep(0.2)
                snippet = "\n".join(tail) or "(no output)"
                raise IAPTunnelStartError(
                    "gcloud IAP tunnel exited before it started listening "
                    f"(exit={proc.returncode}). Output:\n{snippet}"
                )
            if _tcp_reachable("127.0.0.1", local_port, 0.5):
                return _TunnelEntry(
                    process=proc, local_port=local_port, config=cfg, log_tail=tail,
                )
            time.sleep(0.3)

        # Timed out — kill it so we don't leak a zombie.
        try:
            proc.terminate()
        except Exception:
            pass
        snippet = "\n".join(tail)
        raise IAPTunnelStartError(
            f"gcloud IAP tunnel to {cfg.instance}:{cfg.remote_port} "
            f"(project={cfg.project} zone={cfg.zone}) did not start listening "
            f"on localhost:{local_port} within {_TUNNEL_READY_TIMEOUT:.0f}s. "
            "Check that gcloud is authenticated (`gcloud auth login`), that "
            "the caller has the roles/iap.tunnelResourceAccessor role, and "
            "that the project/zone/instance are correct.\n"
            f"Output:\n{snippet or '(no output)'}"
        )

    async def stop(self, datasource_id: str) -> None:
        """Kill and forget the tunnel for one datasource. Safe if none exists."""
        entry = self._tunnels.pop(str(datasource_id), None)
        if entry is None:
            return
        await self._stop_entry(entry)
        logger.info("IAP tunnel for datasource %s stopped.", datasource_id)

    async def _stop_entry(self, entry: _TunnelEntry) -> None:
        proc = entry.process
        if proc.poll() is not None:
            return
        # On Windows `gcloud.cmd` is a batch wrapper that spawns cmd.exe,
        # which spawns the actual `python.exe` holding the tunnel socket.
        # Signalling `proc` reaches only the batch wrapper — the python
        # child survives and keeps the local port open, so a subsequent
        # datasource restart collides with a still-listening zombie port.
        # `taskkill /F /T` walks the whole process tree from a given PID
        # and force-kills every descendant, which is what we actually need.
        if sys.platform == "win32":
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            except Exception:
                # As a last resort, fall through to the standard kill path
                # below — better than leaving a listening zombie.
                try:
                    proc.kill()
                except Exception:
                    pass
        else:
            # On POSIX, killing the process group we created via
            # `start_new_session=True` reaches gcloud + all its children.
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass

        try:
            await asyncio.to_thread(proc.wait, _TUNNEL_STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass

    async def stop_all(self) -> None:
        """Called once from app/main.py's lifespan shutdown."""
        for datasource_id in list(self._tunnels.keys()):
            await self.stop(datasource_id)

    def stats(self) -> dict[str, dict]:
        """Lightweight introspection, mirroring DatasourcePoolManager.stats()."""
        now = time.monotonic()
        return {
            ds_id: {
                "project":     e.config.project,
                "zone":        e.config.zone,
                "instance":    e.config.instance,
                "remote_port": e.config.remote_port,
                "local_port":  e.local_port,
                "up_seconds":  round(now - e.started_at, 1),
                "alive":       e.process.poll() is None,
            }
            for ds_id, e in self._tunnels.items()
        }


# Module-level singleton — mirrors `pool_manager` in datasource_pool.py.
iap_tunnel_manager = IAPTunnelManager()
