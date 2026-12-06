"""OpenTelemetry tracing, metrics, logs lifecycle, and span helpers.

Zero eager `opentelemetry` or `pydantic_ai` imports when disabled or when `[telemetry]`
is not installed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from pydantic import SecretStr

from ara.settings import TelemetrySettings, get_settings
from ara.telemetry.logging import (
    _OTEL_DIAGNOSTIC_LOGGERS,
    _STATE,
    _JsonlFormatter,
    _resolve_log_path,
    _SanitizingLogFilter,
    _SecureRotatingFileHandler,
    log_event,
    sanitize_text,
)

if TYPE_CHECKING:
    from ara.client_perf import ClientPerfSample

_PERF_BUCKETS = (1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 15000, 60000, 300000)
_TURN_HISTOGRAMS = {
    "duration_ms": "duration",
    "active_duration_ms": "active.duration",
    "approval_wait_ms": "approval.wait",
    "deferred_approval_wait_ms": "deferred_approval.wait",
    "first_event_ms": "first_event",
    "ttft_ms": "ttft",
    "lock_wait_ms": "lock.wait",
}


def parse_otlp_headers(raw: str | SecretStr | None) -> dict[str, str] | None:
    """Parse comma-separated `key=value` OTLP header strings into a dict."""
    text = raw.get_secret_value() if isinstance(raw, SecretStr) else raw
    if not text or not text.strip():
        return None
    headers: dict[str, str] = {}
    for part in text.split(","):
        if "=" in part:
            k, _, v = part.partition("=")
            k_clean = unquote(k.strip())
            if k_clean:
                headers[k_clean] = unquote(v.strip())
    return headers or None


_parse_otlp_headers = parse_otlp_headers


def perf_enabled() -> bool:
    return _STATE.otel_active or _STATE.perf_local


def perf_metrics_enabled() -> bool:
    return bool(_STATE.perf_metrics)


def loop_lag_interval_ms() -> int:
    return _STATE.loop_lag_interval_ms


def otel_active() -> bool:
    return _STATE.otel_active


def client_perf_enabled() -> bool:
    return _STATE.client_perf


def content_enabled() -> bool:
    return _STATE.include_content


def telemetry_status() -> dict[str, Any]:
    """Return compact runtime telemetry status for `/trace` and diagnostics."""
    return {
        "configured": _STATE.configured,
        "otel_active": _STATE.otel_active,
        "include_content": _STATE.include_content,
        "service_name": _STATE.service_name,
        "project_name": _STATE.project_name,
        "viewer_url": _STATE.viewer_url,
        "log_file": str(_STATE.log_file) if _STATE.log_file else None,
    }


def emit_client_turn_span(sample: ClientPerfSample) -> bool:
    processor, provider = _STATE.span_processor, _STATE.tracer_provider
    if not _STATE.otel_active or processor is None or provider is None:
        return False
    now_ms = time.time() * 1000
    end_epoch_ms = sample.request_epoch_ms + sample.duration_ms
    if abs(now_ms - end_epoch_ms) > 300_000 or sample.request_epoch_ms > now_ms + 300_000:
        return False

    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope
    from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

    start = sample.request_epoch_ms * 1_000_000
    span = ReadableSpan(
        name="ara.web.turn",
        kind=SpanKind.CLIENT,
        parent=None,
        context=SpanContext(
            trace_id=int(sample.trace_id, 16),
            span_id=int(sample.browser_span_id, 16),
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        ),
        resource=provider.resource,
        instrumentation_scope=InstrumentationScope("ara.web.perf"),
        start_time=start,
        end_time=start + sample.duration_ms * 1_000_000,
        status=Status(StatusCode.OK),
        attributes={
            "openinference.span.kind": "CHAIN",
            "ara.thread_id": sample.thread_id,
            "ara.run_id": sample.run_id,
            "session.id": sample.thread_id,
            "gen_ai.conversation.id": sample.thread_id,
            **{f"ara.web.{key}": value for key, value in sample.numeric_fields().items()},
        },
    )
    processor.on_end(span)
    return True


def _perf_instruments(meter: Any) -> dict[str, Any]:
    instruments = {
        "count": meter.create_counter("ara.turn.count", unit="{turn}"),
        "active": meter.create_up_down_counter("ara.turn.active", unit="{turn}"),
    }
    names = {field: f"ara.turn.{name}" for field, name in _TURN_HISTOGRAMS.items()}
    names["loop_lag"] = "ara.runtime.loop.lag"
    for field, name in names.items():
        instruments[field] = meter.create_histogram(
            name, unit="ms", explicit_bucket_boundaries_advisory=_PERF_BUCKETS,
        )
    return instruments


def record_turn_metrics(sample: Any) -> None:
    instruments = _STATE.perf_metrics
    if not instruments:
        return
    attrs = {"outcome": sample.outcome}
    instruments["count"].add(1, attrs)
    for field in _TURN_HISTOGRAMS:
        value = getattr(sample, field)
        if value is not None:
            instruments[field].record(value, attrs)


def record_turn_active_delta(delta: int, *, instrument: Any | None = None) -> Any | None:
    active = instrument if instrument is not None else (
        _STATE.perf_metrics["active"] if _STATE.perf_metrics else None
    )
    if active is not None:
        active.add(delta)
    return active


def record_loop_lag_ms(ms: float) -> None:
    if instruments := _STATE.perf_metrics:
        instruments["loop_lag"].record(ms)


@contextmanager
def root_trace_context() -> Iterator[None]:
    if not _STATE.otel_active:
        yield
        return
    from opentelemetry.context import Context, attach, detach

    token = attach(Context())
    try:
        yield
    finally:
        detach(token)


def set_current_span_attributes(attributes: Mapping[str, Any]) -> None:
    if _STATE.otel_active:
        from opentelemetry.trace import get_current_span

        span = get_current_span()
        if span.is_recording():
            span.set_attributes({key: value for key, value in attributes.items() if value is not None})


def current_trace_id() -> str | None:
    """Return the 32-hex active OTel trace ID, or None if no valid span is active."""
    if not _STATE.otel_active:
        return None
    try:
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx is not None and ctx.is_valid:
            return f"{ctx.trace_id:032x}"
    except Exception:
        pass
    return None


def current_span_id() -> str | None:
    """Return the 16-hex active OTel span ID, or None if no valid span is active."""
    if not _STATE.otel_active:
        return None
    try:
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx is not None and ctx.is_valid:
            return f"{ctx.span_id:016x}"
    except Exception:
        pass
    return None


def get_tracer(name: str = "ara") -> Any | None:
    """Return an OTel `Tracer` when telemetry is active, or None (zero-cost no-op)."""
    if not _STATE.otel_active or _STATE.tracer_provider is None:
        return None
    return _STATE.tracer_provider.get_tracer(name)


def inject_trace_headers(headers: MutableMapping[str, str]) -> None:
    """Inject W3C `traceparent`/`tracestate` into outgoing HTTP headers when OTel is active."""
    if not _STATE.otel_active:
        return
    try:
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        TraceContextTextMapPropagator().inject(headers)
    except Exception:
        pass


def extract_trace_context(headers: Mapping[str, str]) -> Any | None:
    """Extract W3C parent trace context from incoming HTTP headers when OTel is active."""
    if not _STATE.otel_active:
        return None
    try:
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        return TraceContextTextMapPropagator().extract({k.lower(): v for k, v in headers.items()})
    except Exception:
        pass


def record_span_ok(span: Any | None) -> None:
    """Mark a span as OK when it completed cleanly without an earlier ERROR status."""
    if span is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        current = getattr(getattr(span, "status", None), "status_code", None)
        if current == StatusCode.ERROR:
            return
        span.set_status(Status(StatusCode.OK))
        span.set_attribute("ara.outcome", "ok")
    except Exception:
        pass


def record_span_input(span: Any | None, text: str | None) -> None:
    """Attach sanitized `input.value` on a span strictly when `include_content=True`."""
    if span is None or not _STATE.include_content or not text:
        return
    cleaned = sanitize_text(text.strip(), max_chars=4000)
    if not cleaned:
        return
    try:
        span.set_attribute("input.value", cleaned)
        span.set_attribute("input.mime_type", "text/plain")
    except Exception:
        pass


def record_span_output(span: Any | None, text: str | None) -> None:
    """Attach sanitized `output.value` on a span strictly when `include_content=True`."""
    if span is None or not _STATE.include_content or not text:
        return
    cleaned = sanitize_text(text.strip(), max_chars=4000)
    if not cleaned:
        return
    try:
        span.set_attribute("output.value", cleaned)
        span.set_attribute("output.mime_type", "text/plain")
    except Exception:
        pass


def record_span_error(span: Any | None, message: str, *, error_type: str | None = None) -> None:
    """Mark a span as ERROR, gating free-form error text on `include_content`."""
    if span is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        desc = (
            sanitize_text(message, max_chars=300)
            if _STATE.include_content
            else (error_type or "error")
        )
        span.set_status(Status(StatusCode.ERROR, desc))
        span.set_attribute("ara.outcome", "error")
        if error_type:
            span.set_attribute("error.type", error_type)
    except Exception:
        pass


def record_span_cancelled(span: Any | None) -> None:
    """Record cancellation as a distinct non-error outcome attribute on a span."""
    if span is None:
        return
    try:
        span.set_attribute("ara.outcome", "cancelled")
        span.add_event("ara.cancelled")
    except Exception:
        pass


def _set_global_tracer_provider_if_unset(tracer_provider: Any) -> None:
    """Set global OTel tracer provider only if still on the default proxy provider."""
    from opentelemetry import trace

    if isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
        trace.set_tracer_provider(tracer_provider)


def _shutdown_failed_provider(provider: Any | None) -> None:
    if provider is not None:
        try:
            provider.shutdown()
        except Exception:
            pass


def configure_telemetry(
    *,
    service_name: str = "ara",
    settings: TelemetrySettings | None = None,
    span_processor: Any | None = None,
    log_record_processor: Any | None = None,
    metric_reader: Any | None = None,
    silence_otel_stderr: bool = True,
) -> dict[str, Any]:
    """Bootstrap unified JSONL logging and (when enabled) OTel + Pydantic AI GenAI tracing.

    Intended to be called once per process entrypoint (`ara`, `ara run`, `ara serve`).
    Calling again after `shutdown_telemetry()` cleanly reinitializes Ara's providers.
    """
    if _STATE.configured:
        shutdown_telemetry()

    cfg = settings or get_settings().telemetry
    resolved_service = cfg.service_name or service_name
    log_path = _resolve_log_path(resolved_service, cfg)

    ara_logger = logging.getLogger("ara")
    _STATE._saved_ara_logger = (
        list(ara_logger.handlers),
        list(ara_logger.filters),
        ara_logger.propagate,
        ara_logger.level,
    )

    # 1. Configure local rotating JSONL logging (best-effort on unwritable paths; never stderr).
    sanitizing_filter = _SanitizingLogFilter(service_name=resolved_service)
    file_handler: logging.Handler | None = None
    try:
        file_handler = _SecureRotatingFileHandler(
            str(log_path),
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(_JsonlFormatter(service_name=resolved_service))
        file_handler.addFilter(sanitizing_filter)
    except OSError:
        file_handler = logging.NullHandler()

    ara_logger.setLevel(getattr(logging, cfg.log_level, logging.INFO))
    ara_logger.propagate = False
    ara_logger.handlers.clear()
    ara_logger.addFilter(sanitizing_filter)
    ara_logger.addHandler(file_handler)

    _STATE.configured = True
    _STATE.include_content = cfg.include_content
    _STATE.perf_local = cfg.perf_local
    _STATE.client_perf = cfg.client_perf
    _STATE.loop_lag_interval_ms = cfg.loop_lag_interval_ms
    _STATE.service_name = resolved_service
    _STATE.project_name = cfg.project_name
    _STATE.log_file = log_path
    _STATE.file_handler = file_handler
    _STATE.log_filter = sanitizing_filter
    _STATE.viewer_url = cfg.resolved_viewer_url

    # Route OTel/urllib3 diagnostic loggers to local file ONLY (never stderr, never OTLP logs).
    if silence_otel_stderr:
        for diag_name in _OTEL_DIAGNOSTIC_LOGGERS:
            dl = logging.getLogger(diag_name)
            _STATE._saved_diag_loggers[diag_name] = (
                list(dl.handlers),
                dl.propagate,
                dl.level,
            )
            dl.handlers.clear()
            dl.addHandler(file_handler)
            dl.propagate = False
            dl.setLevel(logging.WARNING)

    network = cfg.resolved_enabled
    traces = network or span_processor is not None
    metrics = metric_reader is not None or (network and cfg.export_metrics)
    logs = log_record_processor is not None or (network and cfg.export_logs)
    if not (traces or metrics or logs):
        return telemetry_status()

    try:
        from opentelemetry.sdk.resources import Resource
    except ImportError:
        ara_logger.warning(
            "OpenTelemetry requested but `[telemetry]` extra is not installed (`uv sync --extra telemetry`)."
        )
        return telemetry_status()

    resource = Resource.create({
        "service.name": resolved_service,
        "openinference.project.name": cfg.project_name,
    })
    headers = parse_otlp_headers(cfg.headers) if network else None

    if metrics:
        reader_owned = metric_reader is None
        try:
            from opentelemetry.sdk.metrics import MeterProvider

            if reader_owned:
                from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
                from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

                metric_reader = PeriodicExportingMetricReader(
                    OTLPMetricExporter(endpoint=cfg.resolved_metrics_endpoint, headers=headers, timeout=2)
                )
            _STATE.meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
            _STATE.perf_metrics = _perf_instruments(_STATE.meter_provider.get_meter("ara.core.perf"))
        except Exception as exc:
            if _STATE.meter_provider is not None:
                _shutdown_failed_provider(_STATE.meter_provider)
            elif reader_owned:
                _shutdown_failed_provider(metric_reader)
            _STATE.meter_provider = None
            ara_logger.warning("Could not initialize OTel metrics: %s", type(exc).__name__)

    if traces:
        try:
            from opentelemetry.sdk.trace import TracerProvider
            from pydantic_ai import Agent
            from pydantic_ai.models.instrumented import InstrumentationSettings

            _STATE.tracer_provider = tracer_provider = TracerProvider(resource=resource)
            if span_processor is None:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
                from opentelemetry.sdk.trace.export import BatchSpanProcessor

                span_processor = BatchSpanProcessor(
                    OTLPSpanExporter(endpoint=cfg.resolved_traces_endpoint, headers=headers, timeout=2),
                    schedule_delay_millis=1000,
                )
            tracer_provider.add_span_processor(span_processor)
            Agent.instrument_all(
                InstrumentationSettings(
                    tracer_provider=tracer_provider,
                    meter_provider=_STATE.meter_provider,
                    include_content=cfg.include_content,
                    include_binary_content=cfg.include_binary_content,
                    version=cfg.genai_version,
                    use_aggregated_usage_attribute_names=True,
                )
            )
            _set_global_tracer_provider_if_unset(tracer_provider)
            _STATE.span_processor = span_processor
            _STATE.otel_active = True
        except Exception as exc:
            _shutdown_failed_provider(_STATE.tracer_provider)
            _STATE.tracer_provider = None
            ara_logger.warning("Could not initialize OTel traces: %s", type(exc).__name__)

    if logs:
        try:
            from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler

            _STATE.logger_provider = logger_provider = LoggerProvider(resource=resource)
            if log_record_processor is None:
                from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
                from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

                log_record_processor = BatchLogRecordProcessor(
                    OTLPLogExporter(endpoint=cfg.resolved_logs_endpoint, headers=headers, timeout=2)
                )
            logger_provider.add_log_record_processor(log_record_processor)
            otel_handler = LoggingHandler(level=ara_logger.level, logger_provider=logger_provider)
            otel_handler.addFilter(sanitizing_filter)
            ara_logger.addHandler(otel_handler)
            _STATE.otel_log_handler = otel_handler
        except Exception as exc:
            _shutdown_failed_provider(_STATE.logger_provider)
            _STATE.logger_provider = None
            ara_logger.warning("Could not initialize OTel logs: %s", type(exc).__name__)

    log_event(
        ara_logger,
        logging.DEBUG,
        "Telemetry configured",
        event="telemetry.configured",
        interface=resolved_service,
    )
    return telemetry_status()


def flush_telemetry(*, timeout_ms: int = 1500) -> None:
    """Force-flush active OTel providers without shutting them down."""
    if not _STATE.configured:
        return
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    for provider in (_STATE.tracer_provider, _STATE.logger_provider, _STATE.meter_provider):
        if provider is None or not hasattr(provider, "force_flush"):
            continue
        remaining_ms = max(50, int((deadline - time.monotonic()) * 1000))
        try:
            provider.force_flush(timeout_millis=remaining_ms)
        except Exception:
            pass


def shutdown_telemetry(*, timeout_ms: int = 2000) -> None:
    """Flush and close all OTel providers within one bounded deadline and restore loggers."""
    if not _STATE.configured:
        return

    if _STATE.otel_active:
        try:
            from pydantic_ai import Agent

            Agent.instrument_all(False)
        except Exception:
            pass

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    for provider in (_STATE.tracer_provider, _STATE.logger_provider, _STATE.meter_provider):
        if provider is None:
            continue
        remaining_ms = max(50, int((deadline - time.monotonic()) * 1000))
        try:
            if hasattr(provider, "force_flush"):
                provider.force_flush(timeout_millis=remaining_ms)
        except Exception:
            pass
        try:
            provider.shutdown()
        except Exception:
            pass

    # Restore diagnostic loggers
    for diag_name, (old_handlers, old_prop, old_level) in _STATE._saved_diag_loggers.items():
        dl = logging.getLogger(diag_name)
        dl.handlers.clear()
        for h in old_handlers:
            dl.addHandler(h)
        dl.propagate = old_prop
        dl.setLevel(old_level)
    _STATE._saved_diag_loggers.clear()

    # Restore `ara` logger cleanly (so pytest `caplog` and subsequent callers aren't muted)
    ara_logger = logging.getLogger("ara")
    for h in (_STATE.otel_log_handler, _STATE.file_handler):
        if h is not None:
            try:
                ara_logger.removeHandler(h)
                h.flush()
                h.close()
            except Exception:
                pass
    if _STATE.log_filter is not None:
        ara_logger.removeFilter(_STATE.log_filter)
    if _STATE._saved_ara_logger is not None:
        old_handlers, old_filters, old_prop, old_level = _STATE._saved_ara_logger
        ara_logger.handlers.clear()
        for h in old_handlers:
            ara_logger.addHandler(h)
        ara_logger.filters.clear()
        for f in old_filters:
            ara_logger.addFilter(f)
        ara_logger.propagate = old_prop
        ara_logger.setLevel(old_level)
        _STATE._saved_ara_logger = None

    _STATE.configured = False
    _STATE.otel_active = False
    _STATE.include_content = False
    _STATE.perf_local = False
    _STATE.client_perf = False
    _STATE.span_processor = None
    _STATE.loop_lag_interval_ms = 100
    _STATE.perf_metrics.clear()
    _STATE.tracer_provider = None
    _STATE.logger_provider = None
    _STATE.meter_provider = None
    _STATE.file_handler = None
    _STATE.log_file = None
    _STATE.otel_log_handler = None
    _STATE.log_filter = None


@contextmanager
def start_active_span(
    name: str,
    *,
    tracer_name: str = "ara",
    kind: str = "internal",
    openinference_kind: str | None = None,
    attributes: Mapping[str, Any] | None = None,
    parent_context: Any | None = None,
) -> Iterator[Any | None]:
    """Start and activate an OTel span inside one coroutine/task (never cross `async yield`)."""
    tracer = get_tracer(tracer_name)
    if tracer is None:
        yield None
        return

    from opentelemetry.trace import SpanKind

    kind_map = {
        "internal": SpanKind.INTERNAL,
        "client": SpanKind.CLIENT,
        "server": SpanKind.SERVER,
    }
    span_kind = kind_map.get(kind, SpanKind.INTERNAL)
    clean_attrs = {k: v for k, v in (attributes or {}).items() if v is not None}
    if openinference_kind and "openinference.span.kind" not in clean_attrs:
        clean_attrs["openinference.span.kind"] = openinference_kind
    with tracer.start_as_current_span(
        name,
        context=parent_context,
        kind=span_kind,
        attributes=clean_attrs,
        record_exception=_STATE.include_content,
        set_status_on_exception=False,
    ) as span:
        yield span
