"""Bounded transient `LogStream` in-memory ring with explicit overflow gap markers.

Strictly outside `CanvasCommit`, disk persistence, and the shared 4,000-record journal so high-rate
execution logs (e.g., background job log batches) never cause journal eviction storms.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

LOG_STREAM_MAX_LINES = 2_000
LOG_STREAM_MAX_BYTES = 512 * 1024
LOG_STREAM_MAX_STREAMS = 64

LogLevel = Literal["TRACE", "DEBUG", "INFO", "WARN", "ERROR"]
_VALID_LEVELS = frozenset({"TRACE", "DEBUG", "INFO", "WARN", "ERROR"})


class LogLine(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    seq: int = Field(ge=1)
    timestamp: str
    level: LogLevel = "INFO"
    message: str
    task_id: str | None = Field(default=None, alias="taskId")
    byte_size: int = Field(ge=0, alias="byteSize")

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


class LogGap(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    skipped_from: int = Field(ge=1, alias="skippedFrom")
    skipped_to: int = Field(ge=1, alias="skippedTo")
    missed_count: int = Field(ge=1, alias="missedCount")


class LogReadBatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    stream_id: str = Field(alias="streamId")
    lines: list[LogLine] = Field(default_factory=list)
    gap: LogGap | None = None
    oldest_seq: int = Field(default=0, alias="oldestSeq")
    latest_seq: int = Field(default=0, alias="latestSeq")
    dropped_total: int = Field(default=0, alias="droppedTotal")
    buffered_bytes: int = Field(default=0, alias="bufferedBytes")

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


def _normalize_level(raw: str | None) -> LogLevel:
    upper = (raw or "INFO").strip().upper()
    if upper == "WARNING":
        return "WARN"
    if upper == "TRACE":
        return "TRACE"
    if upper == "DEBUG":
        return "DEBUG"
    if upper == "INFO":
        return "INFO"
    if upper == "WARN":
        return "WARN"
    if upper == "ERROR":
        return "ERROR"
    return "INFO"


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text
    if max_bytes <= 3:
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    return encoded[: max_bytes - 3].decode("utf-8", errors="ignore") + "..."


class LogStreamRing:
    """Single-stream bounded ring buffer enforcing both line-count and byte ceilings."""

    def __init__(
        self,
        stream_id: str,
        *,
        max_lines: int = LOG_STREAM_MAX_LINES,
        max_bytes: int = LOG_STREAM_MAX_BYTES,
    ) -> None:
        if max_lines < 1 or max_bytes < 16:
            raise ValueError("max_lines must be >= 1 and max_bytes >= 16.")
        self.stream_id = stream_id
        self._max_lines = max_lines
        self._max_bytes = max_bytes
        self._lines: deque[LogLine] = deque()
        self._buffered_bytes = 0
        self._next_seq = 1
        self._dropped_total = 0

    @property
    def buffered_bytes(self) -> int:
        return self._buffered_bytes

    @property
    def line_count(self) -> int:
        return len(self._lines)

    @property
    def latest_seq(self) -> int:
        return self._next_seq - 1

    @property
    def oldest_seq(self) -> int:
        return self._lines[0].seq if self._lines else 0

    @property
    def dropped_total(self) -> int:
        return self._dropped_total

    def append(
        self,
        message: str,
        *,
        level: str = "INFO",
        task_id: str | None = None,
        timestamp: str | None = None,
    ) -> LogLine:
        bounded_msg = _truncate_utf8(str(message), self._max_bytes)
        byte_size = len(bounded_msg.encode("utf-8"))
        line = LogLine(
            seq=self._next_seq,
            timestamp=timestamp or datetime.now(UTC).isoformat(),
            level=_normalize_level(level),
            message=bounded_msg,
            task_id=task_id,
            byte_size=byte_size,
        )
        self._next_seq += 1
        self._lines.append(line)
        self._buffered_bytes += byte_size
        while len(self._lines) > self._max_lines or (
            self._buffered_bytes > self._max_bytes and len(self._lines) > 1
        ):
            evicted = self._lines.popleft()
            self._buffered_bytes -= evicted.byte_size
            self._dropped_total += 1
        return line

    def append_batch(self, entries: list[dict[str, Any]]) -> list[LogLine]:
        out: list[LogLine] = []
        for raw in entries:
            out.append(
                self.append(
                    str(raw.get("message") or ""),
                    level=str(raw.get("level") or "INFO"),
                    task_id=str(raw["taskId"]) if raw.get("taskId") else (
                        str(raw["task_id"]) if raw.get("task_id") else None
                    ),
                    timestamp=str(raw["timestamp"]) if raw.get("timestamp") else None,
                )
            )
        return out

    def read(self, *, after_seq: int = 0, limit: int = 500) -> LogReadBatch:
        cursor = max(0, int(after_seq))
        cap = max(1, min(int(limit), self._max_lines))
        gap: LogGap | None = None
        if self._lines:
            oldest = self._lines[0].seq
            expected_next = cursor + 1
            if oldest > expected_next:
                gap = LogGap(
                    skipped_from=expected_next,
                    skipped_to=oldest - 1,
                    missed_count=oldest - expected_next,
                )
            lines = [item for item in self._lines if item.seq > cursor][:cap]
        else:
            lines = []
        return LogReadBatch(
            stream_id=self.stream_id,
            lines=lines,
            gap=gap,
            oldest_seq=self.oldest_seq,
            latest_seq=self.latest_seq,
            dropped_total=self._dropped_total,
            buffered_bytes=self._buffered_bytes,
        )


class LogStreamRegistry:
    """Bounded LRU registry of transient in-memory `LogStreamRing` buffers."""

    def __init__(
        self,
        *,
        max_streams: int = LOG_STREAM_MAX_STREAMS,
        max_lines: int = LOG_STREAM_MAX_LINES,
        max_bytes: int = LOG_STREAM_MAX_BYTES,
    ) -> None:
        self._max_streams = max(1, max_streams)
        self._max_lines = max_lines
        self._max_bytes = max_bytes
        self._streams: OrderedDict[str, LogStreamRing] = OrderedDict()

    def get_or_create(self, stream_id: str) -> LogStreamRing:
        cleaned = stream_id.strip()
        if not cleaned or len(cleaned) > 128:
            raise ValueError("stream_id must be 1..128 characters.")
        existing = self._streams.get(cleaned)
        if existing is not None:
            self._streams.move_to_end(cleaned)
            return existing
        ring = LogStreamRing(cleaned, max_lines=self._max_lines, max_bytes=self._max_bytes)
        self._streams[cleaned] = ring
        while len(self._streams) > self._max_streams:
            self._streams.popitem(last=False)
        return ring

    def append_batch(self, stream_id: str, entries: list[dict[str, Any]]) -> LogReadBatch:
        ring = self.get_or_create(stream_id)
        ring.append_batch(entries)
        return ring.read(after_seq=max(0, ring.latest_seq - len(entries)))

    def read(self, stream_id: str, *, after_seq: int = 0, limit: int = 500) -> LogReadBatch:
        ring = self._streams.get(stream_id.strip())
        if ring is None:
            return LogReadBatch(stream_id=stream_id.strip())
        self._streams.move_to_end(stream_id.strip())
        return ring.read(after_seq=after_seq, limit=limit)

    def list_streams(self) -> list[dict[str, Any]]:
        return [
            {
                "streamId": sid,
                "oldestSeq": ring.oldest_seq,
                "latestSeq": ring.latest_seq,
                "lineCount": ring.line_count,
                "bufferedBytes": ring.buffered_bytes,
                "droppedTotal": ring.dropped_total,
            }
            for sid, ring in self._streams.items()
        ]

    def clear(self) -> None:
        self._streams.clear()
