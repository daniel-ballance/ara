"""OpenTelemetry 1.46+ stable Logs SDK bridge for Ara's sanitized `logging` records.

Lazy leaf helper — imports `opentelemetry` strictly inside `build_otel_log_handler()`.
"""

from __future__ import annotations

import logging
from typing import Any


def build_otel_log_handler(
    *,
    resource: Any,
    level: int,
    endpoint: str,
    headers: dict[str, str] | None,
    log_record_processor: Any | None = None,
) -> tuple[Any, logging.Handler]:
    """Build a stable OTel `LoggerProvider` and `logging.Handler` forwarding sanitized Ara logs."""
    from opentelemetry.logs import SeverityNumber
    from opentelemetry.sdk.logs import LoggerProvider

    logger_provider = LoggerProvider(resource=resource)
    try:
        if log_record_processor is None:
            from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
            from opentelemetry.sdk.logs.export import BatchLogRecordProcessor

            log_record_processor = BatchLogRecordProcessor(
                OTLPLogExporter(endpoint=endpoint, headers=headers, timeout=2)
            )
        logger_provider.add_log_record_processor(log_record_processor)
    except BaseException:
        logger_provider.shutdown()
        raise

    level_map: tuple[tuple[int, Any], ...] = (
        (logging.CRITICAL, SeverityNumber.FATAL),
        (logging.ERROR, SeverityNumber.ERROR),
        (logging.WARNING, SeverityNumber.WARN),
        (logging.INFO, SeverityNumber.INFO),
        (logging.DEBUG, SeverityNumber.DEBUG),
    )

    class _OtelLogBridgeHandler(logging.Handler):
        """Emit pre-sanitized stdlib `LogRecord` entries through the stable OTel Logs SDK."""

        def emit(self, record: logging.LogRecord) -> None:
            try:
                severity = SeverityNumber.UNSPECIFIED
                for threshold, candidate in level_map:
                    if record.levelno >= threshold:
                        severity = candidate
                        break
                attrs: dict[str, Any] = {}
                for attr_name, key in (
                    ("ara_layer", "ara.layer"),
                    ("ara_service", "ara.service"),
                    ("ara_thread_id", "ara.thread_id"),
                ):
                    val = getattr(record, attr_name, None)
                    if val is not None:
                        attrs[key] = val
                fields = getattr(record, "ara_fields", None)
                if isinstance(fields, dict):
                    for k, v in fields.items():
                        if isinstance(v, (bool, int, float, str)):
                            attrs[f"ara.{k}"] = v
                otel_logger = logger_provider.get_logger(record.name)
                exception = record.exc_info[1] if record.exc_info else None
                otel_logger.emit(
                    timestamp=int(record.created * 1_000_000_000),
                    severity_number=severity,
                    severity_text=record.levelname,
                    body=record.getMessage(),
                    attributes=attrs,
                    exception=exception if isinstance(exception, BaseException) else None,
                )
            except Exception:
                self.handleError(record)

    handler = _OtelLogBridgeHandler(level=level)
    return logger_provider, handler
