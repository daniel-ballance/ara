"""Unified structured logging & OpenTelemetry (+ GenAI semconv) for `ara-core` and interfaces.

Design invariants:
  - Strictly UI-framework-free (never imports `textual`).
  - Zero eager `opentelemetry` SDK imports when disabled or when `[telemetry]` is not installed.
  - Local rotating JSONL log files (`<config_dir>/logs/<service>.jsonl`, `0600` file / `0700` dir)
    with automatic `trace_id`, `span_id`, `thread_id`, and `layer` correlation.
  - Pre-fan-out sanitization filter redacts secrets & allowlists fields BEFORE either JSONL
    or OTLP log handlers see the record.
  - Redirects OTel/urllib3 background diagnostics away from `stderr` while Textual owns the screen.
  - Pure ASGI `OTelASGIMiddleware` keeps `SpanKind.SERVER` spans open for the full SSE stream.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from pydantic import BaseModel, Field, SecretStr

from ara.settings import TelemetrySettings, get_settings

_THREAD_ID_VAR: ContextVar[str | None] = ContextVar("ara_thread_id", default=None)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # URL userinfo credentials (`https://user:pass@host`)
    (re.compile(r"(://)[^/\s:@]+:[^@\s]+@"), r"\1[REDACTED]@"),
    # Authorization header
    (re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?)(bearer\s+)?[^\s,;\"'&}]+"), r"\1[REDACTED]"),
    # Bearer tokens
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    # JWTs (`eyJ...`)
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*\b"), "[REDACTED]"),
    # Common provider API key prefixes (OpenAI, Anthropic, xAI, GitHub, Google)
    (
        re.compile(
            r"\b(sk-[A-Za-z0-9_-]{10,}|xai-[A-Za-z0-9_-]{10,}|ghp_[A-Za-z0-9]{10,}|AIza[A-Za-z0-9_-]{20,})\b"
        ),
        "[REDACTED]",
    ),
    # JSON / query / key=value secrets (`"access_token": "..."`, `?key=...`, `token=...`)
    (
        re.compile(
            r"(?i)([\"']?(?:api[_-]?key|x-api-key|access[_-]?token|refresh[_-]?token|client[_-]?secret|secret|password|token|key)[\"']?\s*[:=]\s*[\"']?)[^\s,;\"'&}]+"
        ),
        r"\1[REDACTED]",
    ),
)

_ALLOWED_LOG_EXTRA_KEYS: frozenset[str] = frozenset(
    {
        "agent",
        "command",
        "count",
        "duration_ms",
        "error_type",
        "event",
        "http_method",
        "http_path",
        "http_status",
        "interface",
        "model",
        "outcome",
        "permission_mode",
        "plugin",
        "server",
        "session_id",
        "tool",
    }
)

_OTEL_DIAGNOSTIC_LOGGERS: tuple[str, ...] = (
    "opentelemetry",
    "urllib3",
)

_SESSION_RESUME_PATH_RE = re.compile(r"^/sessions/[^/]+/resume$")
_SESSION_ID_PATH_RE = re.compile(r"^/sessions/[^/]+$")
_ASK_USER_PATH_RE = re.compile(r"^/ask-user/[^/]+$")
_SKIP_HTTP_PATHS: frozenset[str] = frozenset({"/health", "/events"})


class LogEntry(BaseModel):
    """One structured JSONL log record shared across core, TUI, CLI, MCP, and providers."""

    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    level: str
    logger: str
    layer: str
    service: str = "ara"
    msg: str
    trace_id: str | None = None
    span_id: str | None = None
    thread_id: str | None = None
    fields: dict[str, Any] = Field(default_factory=dict)


def sanitize_text(text: str, *, max_chars: int = 1000) -> str:
    """Redact common credential/token patterns and clamp length before logging."""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1] + "…"
    return cleaned


def sanitize_fields(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Filter structured log fields through an explicit allowlist and redact string values."""
    if not raw:
        return {}
    out: dict[str, Any] = {}
    for key, val in raw.items():
        if key not in _ALLOWED_LOG_EXTRA_KEYS or val is None:
            continue
        if isinstance(val, str):
            out[key] = sanitize_text(val, max_chars=240)
        elif isinstance(val, (int, float, bool)):
            out[key] = val
        else:
            out[key] = sanitize_text(str(val), max_chars=240)
    return out


def _infer_layer(logger_name: str) -> str:
    if logger_name.startswith("ara.tui"):
        return "tui"
    if logger_name.startswith("ara.core"):
        return "core"
    if logger_name.startswith("ara.mcp") or logger_name.startswith("ara._shims.mcp"):
        return "mcp"
    if logger_name.startswith("ara.providers"):
        return "provider"
    if logger_name.startswith("ara.cli"):
        return "cli"
    if logger_name.startswith(("opentelemetry", "urllib3")):
        return "otel"
    return "ara"


def _parse_otlp_headers(raw: str | SecretStr | None) -> dict[str, str] | None:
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


def _normalize_http_route(path: str) -> str:
    """Collapse dynamic path segments so OTel server span names stay low-cardinality."""
    if _SESSION_RESUME_PATH_RE.match(path):
        return "/sessions/{session_id}/resume"
    if _ASK_USER_PATH_RE.match(path):
        return "/ask-user/{request_id}"
    if _SESSION_ID_PATH_RE.match(path) and path != "/sessions/fork":
        return "/sessions/{session_id}"
    return path


class _SecureRotatingFileHandler(RotatingFileHandler):
    """`RotatingFileHandler` that enforces `0700` dir and `0600` file perms on open and rollover."""

    def _open(self) -> Any:
        path = Path(self.baseFilename)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        fd = os.open(path, flags, 0o600)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return os.fdopen(fd, self.mode, encoding=self.encoding or "utf-8")

    def doRollover(self) -> None:
        super().doRollover()
        base = Path(self.baseFilename)
        for idx in range(1, self.backupCount + 1):
            rotated = Path(f"{self.baseFilename}.{idx}")
            if rotated.is_file():
                try:
                    os.chmod(rotated, 0o600)
                except OSError:
                    pass
        if base.is_file():
            try:
                os.chmod(base, 0o600)
            except OSError:
                pass


class _SanitizingLogFilter(logging.Filter):
    """Pre-fan-out filter redacting message, exception info, and fields before ANY handler runs."""

    def __init__(self, *, service_name: str) -> None:
        super().__init__()
        self._service_name = service_name

    def filter(self, record: logging.LogRecord) -> bool:
        msg = sanitize_text(record.getMessage())
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            if _STATE.include_content:
                msg = f"{msg} ({type(exc).__name__}: {sanitize_text(str(exc), max_chars=240)})"
            else:
                msg = f"{msg} ({type(exc).__name__})"
        record.msg = msg
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None

        raw_fields = getattr(record, "ara_fields", None)
        safe_fields = sanitize_fields(raw_fields if isinstance(raw_fields, Mapping) else None)
        # Replace raw dict with sanitized dict AND expose flat `ara.*` attrs for OTLP log handler.
        record.ara_fields = safe_fields
        record.ara_layer = _infer_layer(record.name)
        record.ara_service = self._service_name
        thread_id = _THREAD_ID_VAR.get()
        if thread_id:
            record.ara_thread_id = thread_id
        for k, v in safe_fields.items():
            setattr(record, f"ara.{k}", v)
        return True


class _JsonlFormatter(logging.Formatter):
    """Formats pre-sanitized `logging.LogRecord`s into `LogEntry` JSONL lines."""

    def __init__(self, *, service_name: str) -> None:
        super().__init__()
        self._service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        raw_fields = getattr(record, "ara_fields", None)
        safe_fields = sanitize_fields(raw_fields if isinstance(raw_fields, Mapping) else None)
        entry = LogEntry(
            ts=datetime.fromtimestamp(record.created, tz=UTC),
            level=record.levelname,
            logger=record.name,
            layer=_infer_layer(record.name),
            service=self._service_name,
            msg=sanitize_text(record.getMessage()),
            trace_id=current_trace_id(),
            span_id=current_span_id(),
            thread_id=_THREAD_ID_VAR.get(),
            fields=safe_fields,
        )
        return entry.model_dump_json(exclude_none=True)


class _TelemetryRuntimeState:
    """Single process-level owner for active logging handlers and OTel providers."""

    def __init__(self) -> None:
        self.configured: bool = False
        self.otel_active: bool = False
        self.include_content: bool = False
        self.service_name: str = "ara"
        self.project_name: str = "ara"
        self.viewer_url: str | None = None
        self.log_file: Path | None = None
        self.file_handler: logging.Handler | None = None
        self.otel_log_handler: logging.Handler | None = None
        self.log_filter: logging.Filter | None = None
        self.tracer_provider: Any | None = None
        self.logger_provider: Any | None = None
        self.meter_provider: Any | None = None
        self._saved_ara_logger: tuple[list[logging.Handler], list[logging.Filter], bool, int] | None = None
        self._saved_diag_loggers: dict[str, tuple[list[logging.Handler], bool, int]] = {}


_STATE = _TelemetryRuntimeState()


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


def set_thread_id_context(thread_id: str | None) -> Token[str | None]:
    return _THREAD_ID_VAR.set(thread_id)


def reset_thread_id_context(token: Token[str | None]) -> None:
    try:
        _THREAD_ID_VAR.reset(token)
    except ValueError:
        pass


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
        from opentelemetry.propagate import inject

        inject(headers)
    except Exception:
        pass


def extract_trace_context(headers: Mapping[str, str]) -> Any | None:
    """Extract W3C parent trace context from incoming HTTP headers when OTel is active."""
    if not _STATE.otel_active:
        return None
    try:
        from opentelemetry.propagate import extract

        return extract({k.lower(): v for k, v in headers.items()})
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


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    **fields: Any,
) -> None:
    """Emit a sanitized, trace-correlated log record using allowlisted structured `fields`."""
    logger.log(level, message, extra={"ara_fields": fields})


def _resolve_log_path(service_name: str, settings: TelemetrySettings) -> Path:
    if settings.log_file is not None:
        return settings.log_file.expanduser()
    safe_svc = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "-" for ch in service_name)
    return get_settings().resolved_config_dir / "logs" / f"{safe_svc or 'ara'}.jsonl"


def _set_global_tracer_provider_if_unset(tracer_provider: Any) -> None:
    """Set global OTel tracer provider only if still on the default proxy provider."""
    from opentelemetry import trace

    if isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
        trace.set_tracer_provider(tracer_provider)


def configure_telemetry(
    *,
    service_name: str = "ara",
    settings: TelemetrySettings | None = None,
    span_processor: Any | None = None,
    log_record_processor: Any | None = None,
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

    if not cfg.resolved_enabled and span_processor is None and log_record_processor is None:
        _STATE.otel_active = False
        return telemetry_status()

    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from pydantic_ai import Agent
        from pydantic_ai.models.instrumented import InstrumentationSettings

        if span_processor is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
    except ImportError:
        ara_logger.warning(
            "OpenTelemetry requested but `[telemetry]` extra is not installed (`uv sync --extra telemetry`)."
        )
        _STATE.otel_active = False
        return telemetry_status()

    resource = Resource.create(
        {
            "service.name": resolved_service,
            "openinference.project.name": cfg.project_name,
        }
    )

    tracer_provider = TracerProvider(resource=resource)
    headers = _parse_otlp_headers(cfg.headers)

    if span_processor is not None:
        tracer_provider.add_span_processor(span_processor)
    else:
        exporter = OTLPSpanExporter(
            endpoint=cfg.resolved_traces_endpoint,
            headers=headers,
            timeout=2,
        )
        tracer_provider.add_span_processor(
            BatchSpanProcessor(exporter, schedule_delay_millis=1000)
        )

    _set_global_tracer_provider_if_unset(tracer_provider)
    _STATE.tracer_provider = tracer_provider

    meter_provider: Any | None = None
    if cfg.export_metrics and span_processor is None:
        try:
            from opentelemetry import metrics
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
                OTLPMetricExporter,
            )
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

            reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(
                    endpoint=cfg.resolved_metrics_endpoint,
                    headers=headers,
                    timeout=2,
                )
            )
            meter_provider = MeterProvider(resource=resource, metric_readers=[reader])
            if isinstance(metrics.get_meter_provider(), metrics.ProxyMeterProvider):
                metrics.set_meter_provider(meter_provider)
            _STATE.meter_provider = meter_provider
        except Exception as exc:
            ara_logger.warning("Could not initialize OTel metrics exporter: %s", type(exc).__name__)

    if (cfg.export_logs or log_record_processor is not None):
        try:
            from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

            logger_provider = LoggerProvider(resource=resource)
            if log_record_processor is not None:
                logger_provider.add_log_record_processor(log_record_processor)
            else:
                from opentelemetry.exporter.otlp.proto.http._log_exporter import (
                    OTLPLogExporter,
                )

                logger_provider.add_log_record_processor(
                    BatchLogRecordProcessor(
                        OTLPLogExporter(
                            endpoint=cfg.resolved_logs_endpoint,
                            headers=headers,
                            timeout=2,
                        )
                    )
                )
            otel_handler = LoggingHandler(
                level=getattr(logging, cfg.log_level, logging.INFO),
                logger_provider=logger_provider,
            )
            otel_handler.addFilter(sanitizing_filter)
            ara_logger.addHandler(otel_handler)
            _STATE.logger_provider = logger_provider
            _STATE.otel_log_handler = otel_handler
        except Exception as exc:
            ara_logger.warning("Could not initialize OTel log exporter: %s", type(exc).__name__)

    # Wire Pydantic AI's native OTel GenAI Semantic Conventions uniformly for all Agents.
    Agent.instrument_all(
        InstrumentationSettings(
            tracer_provider=tracer_provider,
            meter_provider=meter_provider,
            include_content=cfg.include_content,
            include_binary_content=cfg.include_binary_content,
            version=cfg.genai_version,
            use_aggregated_usage_attribute_names=True,
        )
    )

    _STATE.otel_active = True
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
    if not _STATE.otel_active:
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
    _STATE.tracer_provider = None
    _STATE.logger_provider = None
    _STATE.meter_provider = None
    _STATE.file_handler = None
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


class OTelASGIMiddleware:
    """Pure ASGI middleware keeping a `SpanKind.SERVER` span open across full SSE responses."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        raw_path = str(scope.get("path") or "/")
        if scope.get("type") != "http" or not _STATE.otel_active or raw_path in _SKIP_HTTP_PATHS:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        route_label = _normalize_http_route(raw_path)
        raw_headers = scope.get("headers") or ()
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in raw_headers
            if isinstance(k, bytes) and isinstance(v, bytes)
        }
        parent_ctx = extract_trace_context(headers)

        status_code: int | None = None
        disconnected = False
        response_completed = False
        errored = False

        async def _receive_wrapper() -> dict[str, Any]:
            nonlocal disconnected
            msg = await receive()
            if msg.get("type") == "http.disconnect":
                disconnected = True
            return msg

        async def _send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code, response_completed
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
            elif message.get("type") == "http.response.body" and not message.get("more_body", False):
                response_completed = True
            await send(message)

        with start_active_span(
            f"HTTP {method} {route_label}",
            tracer_name="ara.core.server",
            kind="server",
            openinference_kind="CHAIN",
            parent_context=parent_ctx,
            attributes={
                "http.request.method": method,
                "http.route": route_label,
                "url.path": route_label,
            },
        ) as span:
            try:
                await self.app(scope, _receive_wrapper, _send_wrapper)
            except asyncio.CancelledError:
                record_span_cancelled(span)
                raise
            except Exception as exc:
                errored = True
                record_span_error(span, str(exc), error_type=type(exc).__name__)
                raise
            finally:
                if span is not None:
                    client_aborted = disconnected and not response_completed
                    if client_aborted:
                        record_span_cancelled(span)
                    if status_code is not None:
                        span.set_attribute("http.response.status_code", status_code)
                        if status_code >= 500:
                            errored = True
                            record_span_error(span, f"HTTP {status_code}", error_type="HTTP5xx")
                    if not errored and not client_aborted:
                        record_span_ok(span)


def _iter_lines_reverse(path: Path, *, chunk_size: int = 16384) -> Iterator[str]:
    """Yield lines from `path` in reverse order without reading multi-MB files all at once."""
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        pos = fh.tell()
        carry = b""
        while pos > 0:
            read_size = min(chunk_size, pos)
            pos -= read_size
            fh.seek(pos)
            buf = fh.read(read_size) + carry
            lines = buf.split(b"\n")
            carry = lines[0]
            for raw in reversed(lines[1:]):
                if raw:
                    yield raw.decode("utf-8", errors="replace")
        if carry:
            yield carry.decode("utf-8", errors="replace")


def read_recent_logs(
    *,
    log_dir: Path | None = None,
    log_file: Path | None = None,
    limit: int = 30,
    level: str | None = None,
    trace_id: str | None = None,
) -> list[LogEntry]:
    """Read and merge the most recent unified JSONL log entries across configured log files."""
    files: list[Path] = []
    if log_file is not None:
        if log_file.is_file():
            files = [log_file]
    else:
        seen_paths: set[Path] = set()
        configured_file = get_settings().telemetry.log_file
        if configured_file is not None:
            resolved_cfg = configured_file.expanduser()
            if resolved_cfg.is_file():
                files.append(resolved_cfg)
                seen_paths.add(resolved_cfg.resolve())
        if _STATE.log_file is not None and _STATE.log_file.is_file():
            resolved_active = _STATE.log_file.resolve()
            if resolved_active not in seen_paths:
                files.append(_STATE.log_file)
                seen_paths.add(resolved_active)
        target_dir = log_dir or (get_settings().resolved_config_dir / "logs")
        if target_dir.is_dir():
            for p in sorted(target_dir.glob("*.jsonl")):
                rp = p.resolve()
                if rp not in seen_paths:
                    files.append(p)
                    seen_paths.add(rp)

    if not files:
        return []

    want_level = level.upper() if level else None
    want_trace = trace_id.strip().lower() if trace_id else None
    entries: list[LogEntry] = []

    for path in files:
        matched_in_file = 0
        try:
            for raw_line in _iter_lines_reverse(path):
                cleaned = raw_line.strip()
                if not cleaned:
                    continue
                try:
                    entry = LogEntry.model_validate_json(cleaned)
                except Exception:
                    continue
                if want_level and entry.level.upper() != want_level:
                    continue
                if want_trace and (
                    not entry.trace_id or not entry.trace_id.lower().startswith(want_trace)
                ):
                    continue
                entries.append(entry)
                matched_in_file += 1
                if matched_in_file >= limit:
                    break
        except OSError:
            continue

    entries.sort(key=lambda e: e.ts)
    return entries[-limit:]
