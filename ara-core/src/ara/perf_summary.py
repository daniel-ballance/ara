"""Shared read models for local turn and worker performance diagnostics."""

from __future__ import annotations

import heapq
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal, get_args
from urllib.parse import urlsplit

from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, Field, ValidationError

from ara.perf import Outcome, RuntimePerfSnapshot, TurnPerfSample
from ara.telemetry import LogEntry, discover_log_files, get_settings


def _iso_timestamp(value: object) -> object:
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    if isinstance(value, datetime):
        return value
    raise ValueError("Use an ISO timestamp with a timezone offset")


def _utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("Timestamp is out of range in UTC") from exc


Timestamp = Annotated[AwareDatetime, BeforeValidator(_iso_timestamp), AfterValidator(_utc)]
Number = Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]
Count = Annotated[int, Field(ge=0, strict=True)]


class PerfQuery(BaseModel, frozen=True, extra="forbid"):
    limit: int = Field(default=50, ge=1, le=10_000)
    since: Timestamp | None = None
    model: str | None = None
    agent: str | None = None
    service: str | None = None
    slow: int = Field(default=5, ge=0, le=50)

    def for_runtime(self) -> PerfQuery:
        return self.model_copy(update={"limit": min(self.limit, 256)})

    def params(self) -> dict[str, str]:
        return {key: str(value) for key, value in self.model_dump(mode="json", exclude_none=True).items()}


class TurnRow(BaseModel, frozen=True):
    ended_at: Timestamp
    service: str
    agent: str | None = None
    model: str | None = None
    thread_id: str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    outcome: Outcome
    version: Literal[1] | None = None
    duration_ms: Number
    active_duration_ms: Number | None = None
    lock_wait_ms: Number | None = None
    ttft_ms: Number | None = None
    first_event_ms: Number | None = None
    approval_wait_ms: Number | None = None
    deferred_approval_wait_ms: Number | None = None
    loop_lag_max_ms: Number | None = None
    session_load_ms: Number | None = None
    session_save_ms: Number | None = None
    agent_load_ms: Number | None = None
    tool_calls_count: Count | None = None


class SlowTurn(TurnRow, frozen=True):
    trace_url: str | None = None


class SpawnRow(BaseModel, frozen=True):
    ended_at: Timestamp
    service: str
    worker_kind: str
    outcome: str
    duration_ms: Number
    launch_ms: Number | None = None
    ready_ms: Number | None = None
    health_attempts: Count | None = None


class Distribution(BaseModel, frozen=True):
    n: Count
    p50: Number | None = None
    p95: Number | None = None
    max: Number | None = None
    mean: Number | None = None


class TurnStats(BaseModel, frozen=True):
    count: Count
    legacy_count: Count
    outcomes: dict[Outcome, Count]
    metrics: dict[str, Distribution]


class TargetStats(TurnStats, frozen=True):
    service: str
    agent: str | None = None
    model: str | None = None


class SpawnStats(BaseModel, frozen=True):
    count: Count
    outcomes: dict[str, Count]
    worker_kinds: dict[str, Count]
    duration_ms: Distribution
    launch_ms: Distribution
    ready_ms: Distribution
    health_attempts: Distribution


class PerfSummary(BaseModel, frozen=True):
    turns: TurnStats
    by_target: list[TargetStats]
    slowest: list[SlowTurn]
    worker_spawns: SpawnStats | None = None


class ProcessMemory(BaseModel, frozen=True):
    rss_mb: Number | None = None
    peak_rss_mb: Number | None = None


class WorkerPerf(BaseModel, frozen=True):
    project_id: str
    status: Literal["in-process", "running", "stopped", "unavailable"]
    active_turns: Count | None = None
    turns: TurnStats | None = None


class PerfReport(BaseModel, frozen=True):
    schema_version: Literal[1] = 1
    source: Literal["runtime", "jsonl"]
    generated_at: Timestamp
    query: PerfQuery
    summary: PerfSummary
    snapshot: RuntimePerfSnapshot | None = None
    memory: ProcessMemory | None = None
    workers: list[WorkerPerf] | None = None
    files_scanned: Count | None = None
    oldest_ts: Timestamp | None = None


_TURN_METRICS = (
    "duration_ms", "active_duration_ms", "lock_wait_ms", "ttft_ms", "first_event_ms",
    "approval_wait_ms", "deferred_approval_wait_ms", "loop_lag_max_ms", "session_load_ms",
    "session_save_ms", "agent_load_ms", "tool_calls_count",
)
_SPAWN_METRICS = ("duration_ms", "launch_ms", "ready_ms", "health_attempts")
_MAX_LINE = 64 * 1024
_OUTCOMES = get_args(Outcome)


def from_sample(sample: TurnPerfSample, *, service: str) -> TurnRow:
    return TurnRow(service=service, version=sample.schema_version, **sample.model_dump())


def from_log(entry: LogEntry) -> TurnRow | SpawnRow | None:
    """Translate known log schemas using envelope IDs and measured fields only."""
    fields = entry.fields
    event = fields.get("event")
    version = fields.get("perf_schema_version")
    if "perf_schema_version" in fields and (type(version) is not int or version != 1):
        return None

    envelope = {"ended_at": entry.ts, "service": entry.service, "outcome": fields.get("outcome")}
    try:
        if event == "turn.finish":
            metric_names = _TURN_METRICS if version == 1 else ("duration_ms",)
            return TurnRow(
                **envelope,
                agent=fields.get("agent"),
                model=fields.get("model"),
                thread_id=entry.thread_id,
                run_id=fields.get("run_id"),
                trace_id=entry.trace_id,
                version=version,
                **{name: fields[name] for name in metric_names if name in fields},
            )
        if event == "hub.worker_spawn" and fields.get("outcome") in _OUTCOMES:
            return SpawnRow(
                **envelope,
                worker_kind=fields.get("worker_kind"),
                **{name: fields[name] for name in _SPAWN_METRICS if name in fields},
            )
    except (ValidationError, OverflowError):
        pass
    return None


def distribution(values: Iterable[float | int | None]) -> Distribution:
    x = sorted(value for value in values if value is not None)
    n = len(x)
    if not n:
        return Distribution(n=0)
    try:
        mean = math.fsum(x) / n
    except OverflowError:
        # Finite observations can overflow the sum even when the mean fits.
        mean = math.fsum(value / n for value in x)
    return Distribution(
        n=n, p50=x[(n * 50) // 100], p95=x[(n * 95) // 100], max=x[-1], mean=mean,
    )


def http_base_url(url: str) -> str:
    """Accept only an HTTP(S) base without userinfo, query, or fragment."""
    if any(c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in url) or any(
        c in url for c in ("\\", "?", "#")
    ):
        raise ValueError("Expected an HTTP(S) base URL without credentials, query, or fragment")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise ValueError("Expected an HTTP(S) base URL without credentials, query, or fragment")
    # Accessing port triggers urllib's syntax and range validation.
    if parts.port == 0:
        raise ValueError("Expected a nonzero port")
    return url.rstrip("/")


def build_trace_url(viewer_url: str | None, trace_id: str | None) -> str | None:
    if not viewer_url or not trace_id or not re.fullmatch(r"[0-9a-fA-F]{32}", trace_id):
        return None
    if not int(trace_id, 16):
        return None
    h = trace_id.lower()
    trace_uuid = f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
    try:
        base = http_base_url(viewer_url)
        return f"{base}?traceId={trace_uuid}" if base.endswith("/traces") else f"{base}/traces?traceId={trace_uuid}"
    except ValueError:
        return None


def _matches(row: TurnRow | SpawnRow, query: PerfQuery) -> bool:
    if query.since is not None and row.ended_at < query.since:
        return False
    if query.service is not None and row.service != query.service:
        return False
    if isinstance(row, TurnRow):
        return (query.agent is None or row.agent == query.agent) and (
            query.model is None or row.model == query.model
        )
    return True


def _turn_stats(turns: list[TurnRow]) -> TurnStats:
    outcomes = dict.fromkeys(_OUTCOMES, 0)
    for turn in turns:
        outcomes[turn.outcome] += 1
    return TurnStats(
        count=len(turns), legacy_count=sum(turn.version is None for turn in turns),
        outcomes=outcomes,
        metrics={metric: distribution(getattr(t, metric) for t in turns) for metric in _TURN_METRICS},
    )


def summarize(
    turns: Iterable[TurnRow], spawns: Iterable[SpawnRow], *, query: PerfQuery, viewer_url: str | None,
) -> PerfSummary:
    selected = sorted(
        (row for row in turns if _matches(row, query)), key=lambda row: row.ended_at, reverse=True,
    )[:query.limit]
    selected_spawns = sorted(
        (row for row in spawns if _matches(row, query)), key=lambda row: row.ended_at, reverse=True,
    )[:query.limit]

    groups: dict[tuple[str, str | None, str | None], list[TurnRow]] = defaultdict(list)
    for turn in selected:
        groups[turn.service, turn.agent, turn.model].append(turn)
    targets = []
    for key in sorted(groups, key=lambda parts: tuple((p is not None, p or "") for p in parts)):
        service, agent, model = key
        targets.append(TargetStats(
            service=service, agent=agent, model=model, **_turn_stats(groups[key]).model_dump(),
        ))
    ranked = sorted(
        selected, key=lambda t: (-t.duration_ms, -t.ended_at.timestamp(), t.thread_id or "", t.run_id or ""),
    )
    slowest = [
        SlowTurn(**turn.model_dump(), trace_url=build_trace_url(viewer_url, turn.trace_id))
        for turn in ranked[:query.slow]
    ]

    spawn_stats = None
    if selected_spawns:
        spawn_stats = SpawnStats(
            count=len(selected_spawns),
            outcomes=dict(Counter(row.outcome for row in selected_spawns)),
            worker_kinds=dict(Counter(row.worker_kind for row in selected_spawns)),
            **{metric: distribution(getattr(s, metric) for s in selected_spawns) for metric in _SPAWN_METRICS},
        )
    return PerfSummary(turns=_turn_stats(selected), by_target=targets, slowest=slowest, worker_spawns=spawn_stats)


def read_log_perf(
    query: PerfQuery, *, log_dir: Path | None = None, log_file: Path | None = None,
) -> PerfReport:
    """Scan each readable file once, retaining only the newest matching rows of each kind."""
    turns: list[tuple[datetime, int, TurnRow]] = []
    spawns: list[tuple[datetime, int, SpawnRow]] = []
    files_scanned = serial = 0
    oldest_ts: datetime | None = None
    for path in discover_log_files(log_dir=log_dir, log_file=log_file, include_rotated=True):
        try:
            with path.open("rb") as fh:
                files_scanned += 1
                while line := fh.readline(_MAX_LINE):
                    if len(line) == _MAX_LINE and not line.endswith(b"\n"):
                        # Never treat a chunk of an oversized line as another record.
                        while (remainder := fh.readline(_MAX_LINE)) and not remainder.endswith(b"\n"):
                            pass
                        continue
                    if b"turn.finish" not in line and b"hub.worker_spawn" not in line:
                        continue
                    try:
                        entry = LogEntry.model_validate_json(line)
                    except ValidationError:
                        continue
                    if "ts" not in entry.model_fields_set or (row := from_log(entry)) is None:
                        continue
                    oldest_ts = row.ended_at if oldest_ts is None else min(oldest_ts, row.ended_at)
                    if not _matches(row, query):
                        continue
                    serial += 1
                    heap = turns if isinstance(row, TurnRow) else spawns
                    item = (row.ended_at, serial, row)
                    if len(heap) < query.limit:
                        heapq.heappush(heap, item)
                    else:
                        heapq.heappushpop(heap, item)
        except OSError:
            continue

    return PerfReport(
        source="jsonl", generated_at=datetime.now(UTC), query=query, files_scanned=files_scanned,
        oldest_ts=oldest_ts, summary=summarize(
            (row for _, _, row in turns), (row for _, _, row in spawns),
            query=query, viewer_url=get_settings().telemetry.resolved_viewer_url,
        ),
    )
