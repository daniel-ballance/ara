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
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from pydantic import BaseModel, Field, SecretStr

from ara.settings import TelemetrySettings, get_settings

if TYPE_CHECKING:
    from ara.client_perf import ClientPerfSample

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
        "error_code",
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
        "perf_schema_version",
        "run_id",
        "active_duration_ms",
        "approval_wait_ms",
        "lock_wait_ms",
        "first_event_ms",
        "ttft_ms",
        "deferred_approval_wait_ms",
        "loop_lag_max_ms",
        "rss_mb",
        "peak_rss_mb",
        "session_messages_count",
        "session_bytes",
        "session_load_ms",
        "session_save_ms",
        "agent_load_ms",
        "tool_calls_count",
        "launch_ms",
        "ready_ms",
        "health_attempts",
        "worker_kind",
        "upstream_headers_ms",
        "ttfb_ms",
        "streaming",
        "provider",
        "restart",
        "transport",
        "task_mode",
        "parse_ms",
        "build_ms",
        "browser_span_id",
        "event_count",
        "sse_first_event_ms",
        "first_token_paint_ms",
        "jank_count",
        "jank_max_ms",
        "markdown_count",
        "markdown_total_us",
        "markdown_max_us",
        "highlight_count",
        "highlight_total_us",
        "highlight_max_us",
        "timeline_count",
        "timeline_total_us",
        "timeline_max_us",
        "first_visible_text_ms",
        "queue_wait_ms",
        "stream_elapsed_ms",
        "events_per_s",
        "markdown_update_count",
        "markdown_update_total_ms",
        "markdown_update_max_ms",
        "action_batch_max_ms",
        "refresh_wait_max_ms",
        "refresh_stall_count",
    }
)

_OTEL_DIAGNOSTIC_LOGGERS: tuple[str, ...] = (
    "opentelemetry",
    "urllib3",
)

_STATIC_HTTP_PATHS = frozenset({
    "/", "/index.html", "/manifest.webmanifest", "/sw.js", "/favicon.svg", "/apple-touch-icon.png",
    "/agents", "/context", "/context/instructions", "/context/uploads", "/context/artifacts", "/_internal/drain",
    "/health", "/events", "/ag-ui", "/commands", "/a2ui/action", "/reload",
    "/customizations", "/sessions", "/sessions/fork", "/threads/events", "/models", "/model",
    "/reasoning", "/permission-mode", "/files", "/projects", "/fs/dirs", "/debug/perf", "/telemetry/client",
})
_DYNAMIC_HTTP_ROUTES = (
    "/ext/{asset_id}",
    "/context/uploads/{name}",
    "/sessions/{session_id}",
    "/sessions/{session_id}/resume",
    "/threads/{thread_id}",
    *(f"/threads/{{thread_id}}/{suffix}" for suffix in (
        "events", "snapshot", "runs", "cancel", "queue", "turns", "compact", "export", "worktree",
    )),
    "/threads/{thread_id}/queue/{entry_id}",
    "/ask-user/{request_id}",
    "/projects/{project_id}",
    "/projects/{project_id}/wake",
)
_HTTP_ROUTE_PATTERNS = tuple(
    (re.compile(re.sub(r"\{[^}]+\}", "[^/]+", route)), route)
    for route in _DYNAMIC_HTTP_ROUTES
)
_PROJECT_PREFIX = re.compile(r"/p/[^/]+(?=/|$)")
_SKIP_HTTP_PATHS = frozenset({
    "/health", "/events", "/threads/events", "/threads/{thread_id}/events", "/debug/perf", "/telemetry/client", "/_internal/drain",
})
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "CONNECT", "TRACE"})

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


def sanitize_text(text: str, *, max_chars: int | None = 1000) -> str:
    """Redact common credential patterns and optionally limit the resulting text."""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if max_chars is not None and len(cleaned) > max_chars:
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
    """Match the server's finite route grammar, with at most one project prefix."""
    prefix = ""
    if match := _PROJECT_PREFIX.match(path):
        prefix = "/p/{project_id}"
        path = path[match.end():] or "/"
    if path in _STATIC_HTTP_PATHS:
        return prefix + path
    if path.startswith("/assets/") or path == "/assets":
        return prefix + "/assets/*"
    if path.startswith("/icons/") or path == "/icons":
        return prefix + "/icons/*"
    if path.startswith("/context/artifacts/"):
        return prefix + "/context/artifacts/{path}"
    for pattern, route in _HTTP_ROUTE_PATTERNS:
        if pattern.fullmatch(path):
            return prefix + route
    return prefix + "/*"


def _skip_http_route(route: str) -> bool:
    return route.removeprefix("/p/{project_id}") in _SKIP_HTTP_PATHS


def _normalize_http_method(method: str) -> str:
    method = method.upper()
    return method if method in _HTTP_METHODS else "_OTHER"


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
        self.perf_local = False
        self.client_perf = False
        self.span_processor: Any | None = None
        self.loop_lag_interval_ms = 100
        self.perf_metrics: dict[str, Any] = {}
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


def content_enabled() -> bool:
    return _STATE.include_content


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


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    **fields: Any,
) -> None:
    """Emit a sanitized, trace-correlated log record using allowlisted structured `fields`."""
    logger.log(level, message, extra={"ara_fields": fields})


def safe_log_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in value)


def _resolve_log_path(service_name: str, settings: TelemetrySettings) -> Path:
    if settings.log_file is not None:
        return settings.log_file.expanduser()
    safe_svc = safe_log_name(service_name)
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
    headers = _parse_otlp_headers(cfg.headers) if network else None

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


def _shutdown_failed_provider(provider: Any | None) -> None:
    if provider is not None:
        try:
            provider.shutdown()
        except Exception:
            pass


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


class OTelASGIMiddleware:
    """Pure ASGI middleware keeping a `SpanKind.SERVER` span open across full SSE responses."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not _STATE.otel_active:
            await self.app(scope, receive, send)
            return

        route_label = _normalize_http_route(str(scope.get("path") or "/"))
        if _skip_http_route(route_label):
            await self.app(scope, receive, send)
            return

        method = _normalize_http_method(str(scope.get("method") or "GET"))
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
        cancelled = False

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
                cancelled = True
                record_span_cancelled(span)
                raise
            except Exception as exc:
                errored = True
                record_span_error(span, str(exc), error_type=type(exc).__name__)
                raise
            finally:
                if span is not None:
                    client_aborted = disconnected and not response_completed
                    if client_aborted and not cancelled:
                        record_span_cancelled(span)
                    if status_code is not None:
                        span.set_attribute("http.response.status_code", status_code)
                        if status_code >= 500 and not (cancelled or client_aborted):
                            errored = True
                            record_span_error(span, f"HTTP {status_code}", error_type="HTTP5xx")
                    if not (errored or client_aborted or cancelled):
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


def discover_log_files(
    *,
    log_dir: Path | None = None,
    log_file: Path | None = None,
    include_rotated: bool = False,
) -> list[Path]:
    """Find configured, active, and per-service log files without duplicate paths."""
    files: dict[Path, None] = {}

    def add(path: Path) -> None:
        try:
            if path.is_file():
                files[path.resolve()] = None
        except (OSError, RuntimeError):
            # Rotation or a broken symlink can race with discovery.
            pass

    def add_with_backups(path: Path) -> None:
        add(path)
        if include_rotated:
            for sibling in path.parent.glob("*.[0-9]*"):
                base, _, suffix = sibling.name.rpartition(".")
                if base == path.name and suffix.isascii() and suffix.isdecimal():
                    add(sibling)

    def add_dir(directory: Path) -> None:
        if not directory.is_dir():
            return
        for path in sorted(directory.glob("*.jsonl")):
            add(path)
        if include_rotated:
            for path in sorted(directory.glob("*.jsonl.[0-9]*")):
                suffix = path.suffix[1:]
                if suffix.isascii() and suffix.isdecimal():
                    add(path)

    if log_file is not None:
        add_with_backups(log_file.expanduser())
    else:
        settings = get_settings()
        if settings.telemetry.log_file is not None:
            cfg_log = settings.telemetry.log_file.expanduser()
            add_with_backups(cfg_log)
            add_dir(cfg_log.parent)
        if _STATE.log_file is not None:
            add_with_backups(_STATE.log_file)
            add_dir(_STATE.log_file.parent)
        target_dir = log_dir or (settings.resolved_config_dir / "logs")
        add_dir(target_dir)
    return list(files)


def read_recent_logs(
    *,
    log_dir: Path | None = None,
    log_file: Path | None = None,
    limit: int = 30,
    level: str | None = None,
    trace_id: str | None = None,
) -> list[LogEntry]:
    """Read and merge the most recent unified JSONL log entries across configured log files."""
    files = discover_log_files(log_dir=log_dir, log_file=log_file)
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
