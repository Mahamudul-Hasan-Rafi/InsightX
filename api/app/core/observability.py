# api/app/core/observability.py
#
# Story 116917 — OpenTelemetry instrumentation (traces + metrics + logs),
# exported over OTLP/HTTP to an OpenTelemetry Collector which fans out to
# Grafana Tempo (traces), Prometheus (metrics) and Loki (logs).
#
# THE ONE RULE FOR THIS MODULE: every public function here must be safe to
# call when instrumentation is disabled.
#
# settings.otel_enabled defaults to False, and when it is False:
#   - setup_observability() installs nothing (no providers, no exporter, no
#     background export thread, no connection attempts),
#   - get_tracer() returns the OTel API's built-in no-op tracer, whose
#     start_as_current_span() is a context manager that does nothing.
#
# That is what lets the call sites — graph.py's 12 node wrappers,
# llm_factory.py's span callback, socket_handlers.py's root span — be written
# WITHOUT `if settings.otel_enabled:` guards. They always call get_tracer();
# when observability is off, those calls evaporate. It also means the default
# `docker compose up` (no observability profile, no collector running) behaves
# exactly as it did before this story: no spans, and no exporter retry noise
# in the logs from trying to reach a collector that isn't there.
#
# WHAT IS *NOT* INSTRUMENTED, and why:
#   - mcp/server.py is a separate process. It imports the same Settings, so it
#     could call setup_observability() too, but wiring that is out of scope
#     for 116917 — this module is deliberately importable from there when
#     someone picks it up.
#   - Target-datasource queries (the user's actual SQL) run through
#     app/core/datasource_pool.py's raw asyncpg/oracledb/pyodbc pools, which
#     SQLAlchemyInstrumentor cannot see — it only covers the metadata DB.
#     sql_executor_node already measures its own exec_ms; that value is
#     recorded as a span attribute instead of instrumenting three drivers.
#
# SENSITIVE DATA: span attributes carry STRUCTURE only — durations, table
# names, row counts, model/provider names, retry counts. Never SQL parameter
# values, credentials, PII-flagged column values, or result rows. Generated
# SQL text is gated behind settings.otel_capture_sql (default False).

from __future__ import annotations

import logging
from typing import Any, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

__all__ = [
    "setup_observability",
    "instrument_app_logger",
    "shutdown_observability",
    "get_tracer",
    "get_meter",
    "record_exception",
    "safe_set_attributes",
]

# Set once by setup_observability(); read by shutdown_observability().
_tracer_provider: Any = None
_meter_provider: Any = None
_logger_provider: Any = None
_otlp_log_handler: Any = None
_configured: bool = False


def setup_observability() -> None:
    """
    Install the OTel tracer/meter providers and the OTLP exporters.

    No-op (and logs nothing at warning level) when settings.otel_enabled is
    False. Idempotent — calling twice is harmless, which matters because
    uvicorn's reloader can import app.main more than once.

    Import of the OTel SDK happens INSIDE this function on purpose: when
    instrumentation is off we don't pay the import cost, and a partially
    installed OTel stack can't break app startup.
    """
    global _tracer_provider, _meter_provider, _logger_provider, _otlp_log_handler, _configured

    if not settings.otel_enabled:
        return
    if _configured:
        return

    try:
        from opentelemetry import metrics, trace
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

        endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/")
        resource = Resource.create({
            "service.name": settings.otel_service_name,
            "service.version": "1.0.0",
        })

        # ParentBased, not a bare ratio sampler: a trace that starts sampled
        # must stay sampled through every child span, or a single request
        # produces a half-recorded trace with gaps where the ratio said no.
        sampler = ParentBased(
            root=TraceIdRatioBased(max(0.0, min(1.0, settings.otel_traces_sampler_ratio)))
        )

        _tracer_provider = TracerProvider(resource=resource, sampler=sampler)
        if settings.otel_traces_enabled:
            _tracer_provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"))
            )
        # else: METRICS-ONLY mode. The provider and sampler are still installed
        # — deliberately — so spans keep RECORDING and therefore keep their
        # start/end timestamps, which is what the LLM and pipeline-stage
        # duration histograms are derived from. Only the exporter is omitted,
        # so spans are built and dropped locally with no network traffic and
        # no retry noise against a trace backend that isn't deployed.
        # (Using an ALWAYS_OFF sampler here instead would make spans
        # non-recording, strip their timestamps, and silently kill those
        # histograms — which is the whole point of metrics-only mode.)
        trace.set_tracer_provider(_tracer_provider)

        _meter_provider = MeterProvider(
            resource=resource,
            metric_readers=[
                PeriodicExportingMetricReader(
                    OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics")
                )
            ],
        )
        metrics.set_meter_provider(_meter_provider)

        # Injects otelTraceID / otelSpanID into every LogRecord, which is what
        # correlates a Loki log line back to its Tempo trace. See
        # app/core/logging_config.py for the formatter that consumes them.
        from opentelemetry.instrumentation.logging import LoggingInstrumentor

        LoggingInstrumentor().instrument(set_logging_format=False)

        # ── Logs → OTLP → collector → Loki ───────────────────────────────
        #
        # This was the gap that made the whole logging half of the stack a
        # no-op. The collector HAS a logs pipeline, Loki runs in compose, and
        # the Grafana datasource is provisioned with a derivedFields regex to
        # pull `trace_id=` out of a log line and link it to Tempo — but
        # nothing ever sent a log. Only a TracerProvider and a MeterProvider
        # were installed; there was no LoggerProvider, no OTLPLogExporter, no
        # promtail and no filelog receiver, so every line ended at `docker
        # logs` and Loki was permanently empty.
        #
        # Attached to the ROOT logger so uvicorn's access/error records ship
        # too — those are what you actually want when correlating an HTTP
        # failure with a trace.
        #
        # THIS ALONE STILL SHIPS NOTHING FROM THE APPLICATION'S OWN LOGS.
        # logging_config.py sets propagate=False on the `app` logger (every
        # `logging.getLogger(__name__)` call in this codebase lives under
        # that prefix) specifically so its records don't ALSO surface through
        # uvicorn's root handler as a second, differently-formatted stdout
        # line. That's the correct fix for the duplicate-stdout problem it
        # was written for — but propagate=False stops those records at `app`
        # unconditionally, so they never reach ANY handler attached only to
        # root, this one included. Every trace-correlated log line this
        # codebase actually cares about (see the module docstrings across
        # agent/nodes/*) was silently dropped before reaching Loki, while
        # only uvicorn's own logs got through.
        #
        # The fix is instrument_app_logger() below, attaching this SAME
        # handler object a second time directly onto the `app` logger. It is
        # deliberately NOT done here: configure_logging() (main.py's
        # lifespan) runs its dictConfig call AFTER this function — at import
        # time, `app` doesn't have its final handler list yet, and dictConfig
        # REPLACES a named logger's handlers wholesale when it configures it.
        # Attaching to `app` here would just get discarded the moment
        # configure_logging() runs. instrument_app_logger() exists to be
        # called after that, once `app`'s handler list is settled.
        if settings.otel_logs_enabled:
            from opentelemetry._logs import set_logger_provider
            from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
            from opentelemetry.exporter.otlp.proto.http._log_exporter import (
                OTLPLogExporter,
            )

            _logger_provider = LoggerProvider(resource=resource)
            _logger_provider.add_log_record_processor(
                BatchLogRecordProcessor(
                    OTLPLogExporter(endpoint=f"{endpoint}/v1/logs")
                )
            )
            set_logger_provider(_logger_provider)

            handler = LoggingHandler(
                level=logging.INFO, logger_provider=_logger_provider,
            )
            logging.getLogger().addHandler(handler)
            _otlp_log_handler = handler

        _configured = True
        logger.info(
            "OpenTelemetry enabled — service=%s endpoint=%s sample_ratio=%.2f traces=%s",
            settings.otel_service_name, endpoint, settings.otel_traces_sampler_ratio,
            "exported" if settings.otel_traces_enabled else "local-only (metrics-only mode)",
        )
    except Exception:
        # Observability must never be the reason the API fails to boot.
        _configured = False
        logger.warning(
            "OpenTelemetry setup failed — continuing without instrumentation",
            exc_info=True,
        )


def instrument_app_logger() -> None:
    """
    Attach the OTLP log handler to the `app` logger tree, so the
    application's own log records — the ones carrying trace_id/span_id,
    everything under logging.getLogger(__name__) in this codebase — reach
    Loki too, not just uvicorn's access/error logs.

    MUST be called AFTER configure_logging() — app/main.py's lifespan does so
    immediately after it. See the long comment in setup_observability() for
    why: logging_config.py's dictConfig sets `app`'s handler list explicitly
    (to enforce propagate=False, which stops these records reaching the
    handler setup_observability() attaches to root), and dictConfig replaces
    a named logger's handlers wholesale whenever it configures one. Attaching
    here any earlier would be silently wiped the moment configure_logging()
    ran.

    No-op if observability or log export is disabled, or if called again —
    idempotent, same reasoning as setup_observability()'s reload guard.
    """
    if _otlp_log_handler is None:
        return
    app_logger = logging.getLogger("app")
    if _otlp_log_handler not in app_logger.handlers:
        app_logger.addHandler(_otlp_log_handler)


def instrument_fastapi(fastapi_app: Any) -> None:
    """
    Auto-instrument every FastAPI route (all M1-M11 routers) with request /
    response spans — zero per-route code changes, per the story's AC.

    MUST be handed the FastAPI instance, never the socketio.ASGIApp wrapper
    that app/main.py exposes as `app` (that isn't a FastAPI object and this
    would raise). Socket.IO traffic bypasses FastAPI entirely, which is why
    socket_handlers.py starts its own root span for the chat pipeline.
    """
    if not _configured:
        return
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(
            fastapi_app,
            excluded_urls=settings.otel_excluded_urls,
        )
        logger.info("OpenTelemetry: FastAPI routes instrumented")
    except Exception:
        logger.warning("OpenTelemetry: FastAPI instrumentation failed", exc_info=True)


def instrument_sqlalchemy(engine: Any) -> None:
    """
    Instrument the METADATA DB engine so its queries appear as child spans.

    Takes the AsyncEngine and passes engine.sync_engine — SQLAlchemyInstrumentor
    works on the sync core, and handing it the AsyncEngine directly silently
    instruments nothing.

    enable_commenter stays off: it rewrites SQL to embed trace context as a
    comment, which changes the statements sent to the database. Not worth it
    for a metadata DB.
    """
    if not _configured:
        return
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        SQLAlchemyInstrumentor().instrument(
            engine=getattr(engine, "sync_engine", engine),
            enable_commenter=False,
        )
        logger.info("OpenTelemetry: SQLAlchemy metadata engine instrumented")
    except Exception:
        logger.warning("OpenTelemetry: SQLAlchemy instrumentation failed", exc_info=True)


def get_tracer(name: str):
    """
    A tracer for `name`. When instrumentation is disabled this is the OTel
    API's no-op tracer — start_as_current_span() still works as a context
    manager, it just records nothing. That is what keeps every call site free
    of enabled/disabled branching.
    """
    from opentelemetry import trace

    return trace.get_tracer(name)


def get_meter(name: str):
    """Meter counterpart to get_tracer — no-op when disabled."""
    from opentelemetry import metrics

    return metrics.get_meter(name)


def safe_set_attributes(span: Any, attributes: dict[str, Any]) -> None:
    """
    Set span attributes, skipping None values and coercing anything exotic to
    str. Callers pass dicts built straight from pipeline state, where a key is
    frequently absent — this keeps that from becoming an `if` at every site.

    Callers are responsible for what they pass: this is a convenience, not a
    redaction layer. See the module docstring for the never-record list.
    """
    if span is None or not attributes:
        return
    try:
        for key, value in attributes.items():
            if value is None:
                continue
            if isinstance(value, (str, bool, int, float)):
                span.set_attribute(key, value)
            else:
                span.set_attribute(key, str(value))
    except Exception:  # pragma: no cover - never let telemetry break a request
        pass


def record_exception(span: Any, exc: BaseException) -> None:
    """Mark a span as failed. Silently ignored when the span is a no-op."""
    if span is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, str(exc)))
    except Exception:  # pragma: no cover
        pass


def shutdown_observability() -> None:
    """
    Flush and shut down the providers. Called from app/main.py's lifespan
    shutdown so buffered spans/metrics are exported instead of dropped when
    the process exits.
    """
    global _tracer_provider, _meter_provider, _logger_provider, _otlp_log_handler, _configured

    for provider, label in (
        (_tracer_provider, "tracer"),
        (_meter_provider, "meter"),
        # Flush buffered log records too — without this, the last batch of
        # lines before shutdown (often the most interesting ones) is dropped.
        (_logger_provider, "logger"),
    ):
        if provider is None:
            continue
        try:
            provider.shutdown()
        except Exception:
            logger.warning("OpenTelemetry: %s provider shutdown failed", label, exc_info=True)

    _tracer_provider = None
    _meter_provider = None
    _logger_provider = None
    _otlp_log_handler = None
    _configured = False


def is_enabled() -> bool:
    """True once setup_observability() has successfully installed providers."""
    return _configured


def _optional_sql(sql: Optional[str]) -> Optional[str]:
    """
    Returns the SQL only when settings.otel_capture_sql is on. Single gate for
    every site tempted to attach a statement to a span — see the module
    docstring's sensitive-data rule.
    """
    if not sql or not settings.otel_capture_sql:
        return None
    return sql
