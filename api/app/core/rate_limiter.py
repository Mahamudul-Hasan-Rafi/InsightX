"""
app/core/rate_limiter.py

Minimal in-process, per-IP rate limiter for endpoints that need a basic
DoS / cost-amplification deterrent but don't warrant pulling in an external
library. `api/requirements.txt` pins FastAPI/Starlette to exact versions
specifically because past `pip install`-driven resolver drift broke this app
(see that file's own comments) — adding slowapi (and its `limits` dependency
chain) for one route risks exactly that class of problem again. This instead
matches the codebase's existing "shared state = a module-level singleton"
pattern (`token_usage_service._catalog_cache`, `object_storage`'s
`@lru_cache()` client, `datasource_pool.pool_manager`).

DEPLOYMENT ASSUMPTION — read before reusing this elsewhere:
There is no Redis or other cross-process store anywhere in this app, and
`api/Dockerfile`'s actual `CMD` runs uvicorn WITHOUT `--workers` (single
process) even though `main.py`'s doc-comment mentions `--workers 4` for a
hypothetical manual invocation. A per-process, in-memory counter is only a
correct GLOBAL limit under that single-process reality. If a deployment ever
adds `--workers` or runs multiple container replicas behind a load balancer,
each process/replica gets its own independent budget and this stops being an
accurate global limit — revisit with a shared store (Redis) at that point.

NOT a security boundary. The client IP this keys on can be spoofed by a
motivated attacker (or, if a reverse proxy sits in front of the app without
stripping/trusting X-Forwarded-For correctly, may not distinguish real
clients from each other at all). This exists purely to blunt casual or
scripted hammering of a public, unauthenticated endpoint — not to enforce a
precise per-user quota.
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import Callable

from fastapi import HTTPException, Request, status

logger = logging.getLogger(__name__)


def client_ip_key(request: Request) -> str:
    """
    Default bucket key: the caller's IP.

    NOTE: X-Forwarded-For is client-settable and only trustworthy behind a
    proxy that overwrites rather than appends it — see the module docstring's
    "NOT a security boundary" note. Falling back to request.client.host keeps
    this correct in the current dev/compose topology where the browser talks
    to the backend directly.
    """
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limiter(
    *,
    max_requests: int,
    window_seconds: int,
    name: str,
    key_func: Callable[[Request], str] = client_ip_key,
) -> Callable:
    """
    Returns an async FastAPI dependency enforcing `max_requests` per
    `window_seconds` per bucket key. `name` namespaces the log line emitted
    when a caller is throttled, so two differently-configured limiters (e.g.
    on two separate routes) are distinguishable in server logs. Each call to
    this factory gets its own isolated hit-log.

    `key_func` chooses what to count per. It defaults to `client_ip_key`, the
    original and only behaviour — every existing caller is unaffected.

    M11 (Story 116901) needs a per-API-KEY limit rather than per-IP: many
    external integrators run behind one NAT or one cloud egress IP, so an
    IP-keyed limit would have them throttling each other, while a single key
    could dodge its own quota by calling from several hosts. An API key is also
    genuinely unspoofable in a way an IP is not, so for that use the module's
    "NOT a security boundary" caveat is weaker — though the single-process
    caveat above still applies in full.

    A `key_func` that raises would fail the request, so keep implementations
    total (return a sentinel string rather than raising on missing input).

    Deliberately `async def`, not a plain `def`: FastAPI/Starlette runs a
    synchronous dependency in a threadpool executor, which would let
    concurrent requests check-and-append the shared dict from different OS
    threads — reintroducing a real race on the read-then-write below. An
    `async def` dependency with no internal `await` instead runs directly on
    the event loop, where Python only context-switches at `await` points, so
    the check-and-append is atomic for free. That's sufficient given this
    app's single-process deployment (see module docstring); it would NOT be
    sufficient across multiple worker processes.
    """
    # {key: [timestamp, timestamp, ...]} — one sliding-window hit-log per bucket.
    hits: dict[str, list[float]] = defaultdict(list)
    # Bounds memory against many distinct (e.g. spoofed/rotating) IPs without
    # a dedicated background task — just an opportunistic sweep piggybacked
    # on a request that happens to land after the interval has elapsed.
    sweep_state = {"last": 0.0}
    SWEEP_INTERVAL_SECONDS = 300

    async def _check(request: Request) -> None:
        now = time.monotonic()
        key = key_func(request)

        bucket = hits[key]
        cutoff = now - window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.pop(0)

        if len(bucket) >= max_requests:
            logger.info("Rate limit exceeded: name=%s key=%s", name, key)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please try again shortly.",
            )
        bucket.append(now)

        if now - sweep_state["last"] > SWEEP_INTERVAL_SECONDS:
            sweep_state["last"] = now
            stale = [k for k, v in hits.items() if not v or v[-1] < cutoff]
            for k in stale:
                del hits[k]

    return _check
