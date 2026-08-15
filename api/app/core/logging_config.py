# api/app/core/logging_config.py
#
# Story 116917 — "logs are correlated by injecting trace_id into the existing
# Python logging formatter".
#
# There was no logging configuration in this codebase at all before this:
# every module did `logging.getLogger(__name__)` and inherited whatever
# uvicorn had set up. This adds the missing formatter, and only the formatter
# — no new handlers, no log routing, no file sinks.
#
# TWO TRAPS THIS FILE IS BUILT AROUND
# -----------------------------------
# 1. uvicorn installs its own logging config at startup and will happily
#    stomp on a dictConfig applied at import time. So configure_logging() is
#    called from main.py's lifespan STARTUP, which runs after uvicorn has
#    finished — not at module import.
#
# 2. LoggingInstrumentor(set_logging_format=True) rewrites the root formatter
#    globally, which fights any format defined here. observability.py
#    therefore calls it with set_logging_format=False: it still injects the
#    otelTraceID / otelSpanID attributes onto every LogRecord, and this module
#    owns how they're rendered. One of the two must own the format; this one
#    does.
#
# When observability is disabled, LoggingInstrumentor never runs and those
# attributes are absent — hence the filter below supplies defaults so the
# format string can reference them unconditionally without every log call
# raising KeyError.

from __future__ import annotations

import logging
from logging.config import dictConfig

from app.core.config import settings

__all__ = ["configure_logging"]

# "0" is what OTel itself uses for "no active trace", so a log line emitted
# outside any span is visually distinct from one inside a real trace.
_NO_TRACE = "0"


class _TraceContextFilter(logging.Filter):
    """
    Guarantees otelTraceID / otelSpanID exist on every record.

    LoggingInstrumentor adds them only while a span is active, and only when
    observability is enabled at all. Without this filter, the formatter's
    %(otelTraceID)s would raise on any record logged outside a span — which
    is most of them at startup.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "otelTraceID"):
            record.otelTraceID = _NO_TRACE
        if not hasattr(record, "otelSpanID"):
            record.otelSpanID = _NO_TRACE
        return True


# trace_id is placed in the message body rather than as a structured field
# because the Collector's Loki exporter derives labels from resource
# attributes, not log text — this is for a human reading `docker logs`, and
# for Grafana's "logs → trace" link, which regex-matches the id out.
_FORMAT = (
    "%(asctime)s %(levelname)-8s [%(name)s] "
    "[trace_id=%(otelTraceID)s span_id=%(otelSpanID)s] %(message)s"
)

# Without the trace ids — used when observability is off, so ordinary local
# development doesn't get two dead "trace_id=0" fields on every line.
_PLAIN_FORMAT = "%(asctime)s %(levelname)-8s [%(name)s] %(message)s"


def configure_logging() -> None:
    """
    Apply the app's logging format. Safe to call more than once.

    Deliberately leaves uvicorn's own access/error loggers alone — they have
    their own handlers and formats, and hijacking them would change the shape
    of request logs this story has no reason to touch.
    """
    fmt = _FORMAT if settings.otel_enabled else _PLAIN_FORMAT

    dictConfig({
        "version": 1,
        # Critical: uvicorn's loggers are already configured by the time this
        # runs. Disabling existing loggers here would silence them.
        "disable_existing_loggers": False,
        "filters": {
            "trace_context": {"()": _TraceContextFilter},
        },
        "formatters": {
            "insightx": {"format": fmt, "datefmt": "%Y-%m-%d %H:%M:%S"},
        },
        "handlers": {
            "default": {
                "class": "logging.StreamHandler",
                "formatter": "insightx",
                "filters": ["trace_context"],
                "stream": "ext://sys.stdout",
            },
        },
        # Only the `app` tree — the application's own modules, all of which
        # use logging.getLogger(__name__) under the `app.` package prefix.
        # propagate=False so these don't also surface through uvicorn's root
        # handler with a second, differently-formatted copy.
        "loggers": {
            "app": {"handlers": ["default"], "level": "INFO", "propagate": False},
        },
    })
