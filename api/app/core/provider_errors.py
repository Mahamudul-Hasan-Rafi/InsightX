"""
app/core/provider_errors.py
───────────────────────────
Is an exception raised by an LLM provider call a TRANSIENT hiccup that is
worth exactly one retry?

Why this exists
───────────────
sql_generator streams its completion (so a cancelled chat turn stops the
provider early). The streaming loop had no guard at all, so a momentary
provider fault in the middle of a stream ended the whole turn — measured on
an ORBHRM question whose retry generation died with OpenRouter's
"Upstream idle timeout exceeded". The same request issued again, non-streamed,
normally succeeds; that recovery path already existed for EMPTY streams and
is now reused for transient errors too (see sql_generator.py).

"Transient" is deliberately narrow — the categories the request named:
  * an idle/upstream timeout reported by the provider or a proxy;
  * HTTP 429 / 502 / 503 / 504 (rate limit, bad gateway, unavailable,
    gateway timeout);
  * a reset connection.
Anything else (bad request, auth failure, context overflow, a bug in our own
code) is NOT transient: retrying it would only double the latency of an
error that is going to happen again.

Logging rule: callers log only `type(exc).__name__` and
`provider_error_category(exc)` — never `str(exc)`. Provider/driver exception
strings can carry request data (prompt fragments, headers, connection
parameters); the category label is enough to diagnose the failure class.

Pure functions, no provider imports — tests fake the exceptions.
"""

from __future__ import annotations

from typing import Iterator

# Status codes that mean "the provider (or a gateway in front of it) is busy
# or briefly unreachable", as opposed to "your request is wrong".
_TRANSIENT_STATUS: frozenset[int] = frozenset({429, 502, 503, 504})
_IDLE_MARKERS  = ("idle timeout",)                     # "Upstream idle timeout exceeded"
_RESET_MARKERS = ("connection reset", "reset by peer")

# Wrappers (LangChain, the OpenAI SDK, httpx) chain the original error as
# __cause__/__context__; a few levels are plenty. The bound only guards
# against a pathological cycle.
_CHAIN_LIMIT = 6


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(seen) < _CHAIN_LIMIT:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _status_code(exc: BaseException) -> int | None:
    """HTTP status from the exception (OpenAI SDK, Ollama) or its .response (httpx)."""
    for candidate in (getattr(exc, "status_code", None),
                      getattr(getattr(exc, "response", None), "status_code", None)):
        try:
            if candidate is not None:
                return int(candidate)
        except (TypeError, ValueError):
            continue
    return None


def provider_error_category(exc: BaseException) -> str:
    """
    A short, data-free label for the failure: "idle_timeout", "http_429",
    "http_502", "http_503", "http_504", "connection_reset", or "other".
    Safe to log; never contains any part of the exception message.
    """
    for e in _exception_chain(exc):
        status = _status_code(e)
        if status in _TRANSIENT_STATUS:
            return f"http_{status}"
        if isinstance(e, ConnectionResetError):
            return "connection_reset"
        text = str(e).lower()
        if any(m in text for m in _IDLE_MARKERS):
            return "idle_timeout"
        if any(m in text for m in _RESET_MARKERS):
            return "connection_reset"
    return "other"


def is_transient_provider_error(exc: BaseException) -> bool:
    """True when one retry is worth trying (see the module docstring)."""
    return provider_error_category(exc) != "other"
