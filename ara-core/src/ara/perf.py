"""Local performance measurements for Ara turns and runtime operations."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import Context, ContextVar
from datetime import UTC, datetime
from functools import cache
from typing import Any, Literal

from pydantic import BaseModel

from ara import telemetry

Outcome = Literal["ok", "error", "cancelled", "interrupt"]
logger = logging.getLogger(__name__)


class TurnPerfSample(BaseModel, frozen=True):
    schema_version: Literal[1] = 1
    ended_at: datetime
    thread_id: str
    run_id: str
    agent: str
    model: str
    trace_id: str | None = None
    outcome: Outcome
    duration_ms: float
    active_duration_ms: float
    approval_wait_ms: float
    lock_wait_ms: float
    first_event_ms: float | None = None
    ttft_ms: float | None = None
    deferred_approval_wait_ms: float | None = None
    loop_lag_max_ms: float | None = None
    rss_mb: float | None = None
    peak_rss_mb: float | None = None
    session_messages_count: int | None = None
    session_bytes: int | None = None
    session_load_ms: float = 0.0
    session_save_ms: float = 0.0
    agent_load_ms: float = 0.0
    tool_calls_count: int = 0
    reasoning_tokens: int | None = None
    in_flight_peak: int = 0


class RuntimePerfSnapshot(BaseModel, frozen=True):
    enabled: bool
    active_turns: int
    loop_lag_last_ms: float | None = None
    loop_lag_sampled_at: datetime | None = None
    last_turn: TurnPerfSample | None = None


_TURN: ContextVar[TurnTiming | None] = ContextVar("ara_perf_turn", default=None)


def current_turn() -> TurnTiming | None:
    turn = _TURN.get()
    return turn if turn is not None and not turn.closed else None


def should_measure_op() -> bool:
    return telemetry.perf_enabled() or current_turn() is not None


@cache
def _page_size() -> int:
    return os.sysconf("SC_PAGE_SIZE")


def read_process_memory() -> tuple[int | None, int | None]:
    """Return current and peak resident memory in bytes where available."""
    current = peak = None
    if sys.platform == "linux":
        try:
            with open("/proc/self/statm", encoding="ascii") as statm:
                current = int(statm.read().split()[1]) * _page_size()
        except (OSError, ValueError, IndexError):
            pass
    if sys.platform in ("linux", "darwin"):
        try:
            import resource

            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            if sys.platform == "linux":
                peak *= 1024
        except (ImportError, OSError, ValueError):
            pass
    return current, peak


class TurnTiming:
    """Mutable accumulator shared by operations in one live turn."""

    def __init__(
        self, thread_id: str, run_id: str, agent: str, model: str, *,
        lock_wait_ms: float = 0.0, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.thread_id = thread_id
        self.run_id = run_id
        self.agent = agent
        self.model = model
        self.trace_id = telemetry.current_trace_id()
        self.lock_wait_ms = lock_wait_ms
        self.clock = clock
        self.started_at = clock()
        self.first_event_ms: float | None = None
        self.ttft_ms: float | None = None
        self.deferred_approval_wait_ms: float | None = None
        self.loop_lag_max_ms: float | None = None
        self.session_messages_count: int | None = None
        self.session_bytes: int | None = None
        self.session_load_ms = 0.0
        self.session_save_ms = 0.0
        self.agent_load_ms = 0.0
        self.reasoning_tokens: int | None = None
        self.in_flight_peak = 0
        self._tool_calls: set[str] = set()
        self._wait_depth = 0
        self._wait_started = 0.0
        self._wait_total = 0.0
        self._sample: TurnPerfSample | None = None
        self._active_counter: Any = None
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    @contextmanager
    def activate(self) -> Generator[None]:
        token = _TURN.set(self)
        try:
            yield
        finally:
            _TURN.reset(token)

    def mark_first_event(self) -> float | None:
        if self.closed or self.first_event_ms is not None:
            return None
        self.first_event_ms = (self.clock() - self.started_at) * 1000
        return self.first_event_ms

    def mark_first_token(self) -> float | None:
        if self.closed or self.ttft_ms is not None:
            return None
        self.ttft_ms = (self.clock() - self.started_at) * 1000
        return self.ttft_ms

    def begin_human_wait(self) -> Callable[[], None]:
        if self.closed:
            return lambda: None
        if self._wait_depth == 0:
            self._wait_started = self.clock()
        self._wait_depth += 1
        finished = False

        def end() -> None:
            nonlocal finished
            if finished or self.closed:
                return
            finished = True
            self._wait_depth -= 1
            if self._wait_depth == 0:
                self._wait_total += self.clock() - self._wait_started

        return end

    def record_tool_call(self, call_id: str | None) -> None:
        if not self.closed and call_id:
            self._tool_calls.add(call_id)

    def add_session_load(self, ms: float, bytes_: int, messages_count: int) -> None:
        if not self.closed:
            self.session_load_ms += ms
            self.session_bytes = bytes_
            self.session_messages_count = messages_count

    def add_session_save(self, ms: float, bytes_: int, messages_count: int) -> None:
        if not self.closed:
            self.session_save_ms += ms
            self.session_bytes = bytes_
            self.session_messages_count = messages_count

    def add_agent_load(self, ms: float) -> None:
        if not self.closed:
            self.agent_load_ms += ms

    def set_session_messages_count(self, n: int) -> None:
        if not self.closed:
            self.session_messages_count = n

    def finish(self, outcome: Outcome) -> TurnPerfSample:
        if self._sample is not None:
            return self._sample
        self._closed = True
        now = self.clock()
        duration = (now - self.started_at) * 1000
        wait = self._wait_total
        if self._wait_depth:
            wait += now - self._wait_started
        rss, peak = read_process_memory()
        self._sample = TurnPerfSample(
            ended_at=datetime.now(UTC),
            thread_id=self.thread_id, run_id=self.run_id, agent=self.agent, model=self.model,
            trace_id=self.trace_id, outcome=outcome, duration_ms=duration,
            active_duration_ms=max(0.0, duration - wait * 1000), approval_wait_ms=wait * 1000,
            lock_wait_ms=self.lock_wait_ms, first_event_ms=self.first_event_ms, ttft_ms=self.ttft_ms,
            deferred_approval_wait_ms=self.deferred_approval_wait_ms,
            loop_lag_max_ms=self.loop_lag_max_ms,
            rss_mb=rss / 1_000_000 if rss is not None else None,
            peak_rss_mb=peak / 1_000_000 if peak is not None else None,
            session_bytes=self.session_bytes, session_messages_count=self.session_messages_count,
            session_load_ms=self.session_load_ms, session_save_ms=self.session_save_ms,
            reasoning_tokens=self.reasoning_tokens, in_flight_peak=self.in_flight_peak,
            agent_load_ms=self.agent_load_ms, tool_calls_count=len(self._tool_calls),
        )
        return self._sample


class LoopLagSampler:
    """One timer shared across the measured turns on a runtime's event loop."""

    def __init__(
        self, turns: dict[str, TurnTiming], *, clock: Callable[[], float] | None = None,
        call_at: Callable[..., asyncio.TimerHandle] | None = None,
    ) -> None:
        self._turns = turns
        self._clock = clock
        self._call_at = call_at
        self._handle: asyncio.TimerHandle | None = None
        self._expected = 0.0
        self.last_ms: float | None = None
        self.sampled_at: datetime | None = None

    def start(self, interval_ms: int) -> None:
        if self._handle is None:
            self._interval = interval_ms / 1000
            self._schedule(self._now())

    def _now(self) -> float:
        return self._clock() if self._clock is not None else asyncio.get_running_loop().time()

    def _schedule(self, now: float) -> None:
        self._expected = now + self._interval
        call_at = self._call_at or asyncio.get_running_loop().call_at
        self._handle = call_at(self._expected, self._tick, context=Context())

    def _observe(self, now: float) -> None:
        self.last_ms = max(0.0, now - self._expected) * 1000
        self.sampled_at = datetime.now(UTC)
        telemetry.record_loop_lag_ms(self.last_ms)
        for turn in self._turns.values():
            lag = max(0.0, now - max(self._expected, turn.started_at)) * 1000
            turn.loop_lag_max_ms = max(turn.loop_lag_max_ms or 0.0, lag)

    def _tick(self) -> None:
        now = self._now()
        self._observe(now)
        self._schedule(now)

    def check_overdue(self) -> None:
        if self._handle is not None:
            now = self._now()
            if now >= self._expected:
                self.stop()
                self._observe(now)
                if len(self._turns) > 1:
                    self._schedule(now)

    def stop(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None


class RuntimePerf:
    def __init__(
        self, *, clock: Callable[[], float] | None = None,
        call_at: Callable[..., asyncio.TimerHandle] | None = None,
    ) -> None:
        self._clock = clock
        self._turns: dict[str, TurnTiming] = {}
        self._sampler = LoopLagSampler(self._turns, clock=clock, call_at=call_at)
        self._recent: deque[TurnPerfSample] = deque(maxlen=256)
        self._subscribers: dict[object, Callable[[TurnPerfSample], None]] = {}
        self._closed = False

    @property
    def enabled(self) -> bool:
        return not self._closed and (
            telemetry.perf_enabled() or telemetry.perf_metrics_enabled() or bool(self._subscribers)
        )

    def subscribe(self, callback: Callable[[TurnPerfSample], None]) -> Callable[[], None]:
        key = object()
        if not self._closed:
            self._subscribers[key] = callback

        def unsubscribe() -> None:
            self._subscribers.pop(key, None)

        return unsubscribe

    def snapshot(self) -> RuntimePerfSnapshot:
        return RuntimePerfSnapshot(
            enabled=self.enabled, active_turns=len(self._turns),
            loop_lag_last_ms=self._sampler.last_ms, loop_lag_sampled_at=self._sampler.sampled_at,
            last_turn=self._recent[-1] if self._recent else None,
        )

    def recent(self, limit: int = 50) -> list[TurnPerfSample]:
        return list(self._recent)[-limit:] if limit > 0 else []

    def turn_for_thread(self, thread_id: str) -> TurnTiming | None:
        return self._turns.get(thread_id)

    def start_turn(
        self, thread_id: str, run_id: str, agent: str, model: str, *, lock_wait_ms: float = 0.0,
    ) -> TurnTiming:
        clock = self._clock or asyncio.get_running_loop().time
        turn = TurnTiming(thread_id, run_id, agent, model, lock_wait_ms=lock_wait_ms, clock=clock)
        self._turns[thread_id] = turn
        self._sampler.start(telemetry.loop_lag_interval_ms())
        turn._active_counter = telemetry.record_turn_active_delta(1)
        return turn

    def finish_turn(self, turn: TurnTiming, outcome: Outcome) -> TurnPerfSample:
        registered = self._turns.get(turn.thread_id) is turn
        if registered:
            self._sampler.check_overdue()
        sample = turn.finish(outcome)
        if registered:
            del self._turns[turn.thread_id]
            if not self._turns:
                self._sampler.stop()
            if (active_counter := getattr(turn, "_active_counter", None)) is not None:
                telemetry.record_turn_active_delta(-1, instrument=active_counter)
                turn._active_counter = None
            telemetry.record_turn_metrics(sample)
            self._recent.append(sample)
            for callback in tuple(self._subscribers.values()):
                try:
                    callback(sample)
                except (Exception, asyncio.CancelledError) as exc:
                    logger.debug("Performance subscriber raised %s", type(exc).__name__)
        return sample

    def close(self) -> None:
        self._closed = True
        self._sampler.stop()
        if self._turns:
            for turn in self._turns.values():
                if (active_counter := getattr(turn, "_active_counter", None)) is not None:
                    telemetry.record_turn_active_delta(-1, instrument=active_counter)
                    turn._active_counter = None
                turn._closed = True
            self._turns.clear()
        self._subscribers.clear()


@contextmanager
def measure_step(span: Any, event: str, *, attribute: str | None = None) -> Generator[None]:
    """Record the elapsed time of a provider startup step on its parent span."""
    if span is None:
        yield
        return
    start = time.monotonic()
    try:
        yield
    finally:
        elapsed = (time.monotonic() - start) * 1000
        span.add_event(event, {"ara.elapsed_ms": elapsed})
        if attribute is not None:
            span.set_attribute(attribute, elapsed)


@contextmanager
def measure_operation(
    name: str, op_logger: logging.Logger, *, root_level: int = logging.DEBUG,
) -> Generator[dict[str, int | float] | None]:
    """Measure an operation and publish numeric fields when collection is enabled."""
    if not should_measure_op():
        yield None
        return
    turn = current_turn()
    started = time.monotonic()
    fields: dict[str, int | float] = {}
    with telemetry.start_active_span(f"ara.{name}") as span:
        outcome = "ok"
        try:
            yield fields
        except asyncio.CancelledError:
            outcome = "cancelled"
            telemetry.record_span_cancelled(span)
            raise
        except Exception as exc:
            outcome = "error"
            telemetry.record_span_error(span, str(exc), error_type=type(exc).__name__)
            raise
        finally:
            duration = (time.monotonic() - started) * 1000
            if name == "agent.load" and turn is not None:
                turn.add_agent_load(duration)
            if span is not None:
                domain = name.split(".", 1)[0]
                span.set_attributes({
                    f"ara.{domain}.{key.removeprefix('session_')}": value
                    for key, value in fields.items()
                })
                span.set_attribute("ara.duration_ms", duration)
                if outcome == "ok":
                    telemetry.record_span_ok(span)
            telemetry.log_event(
                op_logger, root_level if turn is None else logging.DEBUG,
                f"Measured {name}", event=name, duration_ms=duration, outcome=outcome, **fields,
            )


@contextmanager
def measure_startup(
    name: str, op_logger: logging.Logger, *, attributes: dict[str, Any], **fields: Any,
) -> Generator[Any | None]:
    if not should_measure_op():
        yield None
        return
    started = time.monotonic()
    with telemetry.start_active_span(f"ara.{name}", attributes=attributes) as span:
        outcome = "ok"
        try:
            yield span
            telemetry.record_span_ok(span)
        except asyncio.CancelledError:
            outcome = "cancelled"
            telemetry.record_span_cancelled(span)
            raise
        except Exception as exc:
            outcome = "error"
            telemetry.record_span_error(span, str(exc), error_type=type(exc).__name__)
            raise
        finally:
            duration = (time.monotonic() - started) * 1000
            if span is not None:
                span.set_attribute("ara.duration_ms", duration)
            telemetry.log_event(
                op_logger, logging.DEBUG, f"Measured {name}", event=name,
                duration_ms=duration, outcome=outcome, **fields,
            )
