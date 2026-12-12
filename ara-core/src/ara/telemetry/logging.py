"""Structured JSONL logging, secret redaction, thread context, and log readers.

Pure leaf module — never imports `opentelemetry`, `starlette`, `textual`, or `pydantic_ai`.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator, Mapping
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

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
        "reasoning_tokens",
        "in_flight_peak",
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


def current_thread_id() -> str | None:
    """Return the active thread/session ID bound to the current async context, if any."""
    return _THREAD_ID_VAR.get()


def set_thread_id_context(thread_id: str | None) -> Token[str | None]:
    return _THREAD_ID_VAR.set(thread_id)


def reset_thread_id_context(token: Token[str | None]) -> None:
    try:
        _THREAD_ID_VAR.reset(token)
    except ValueError:
        pass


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


def _active_trace_and_span_ids() -> tuple[str | None, str | None]:
    if not _STATE.otel_active:
        return None, None
    try:
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx is not None and ctx.is_valid:
            return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
    except Exception:
        pass
    return None, None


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
        trace_id, span_id = _active_trace_and_span_ids()
        entry = LogEntry(
            ts=datetime.fromtimestamp(record.created, tz=UTC),
            level=record.levelname,
            logger=record.name,
            layer=_infer_layer(record.name),
            service=self._service_name,
            msg=sanitize_text(record.getMessage()),
            trace_id=trace_id,
            span_id=span_id,
            thread_id=_THREAD_ID_VAR.get(),
            fields=safe_fields,
        )
        return entry.model_dump_json(exclude_none=True)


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
