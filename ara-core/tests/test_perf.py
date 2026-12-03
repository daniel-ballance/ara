"""Deterministic tests for local turn and event-loop measurements."""

from __future__ import annotations

import asyncio
import contextvars
import io
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from ag_ui.core import (
    CustomEvent,
    Interrupt,
    RunAgentInput,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunStartedEvent,
    TextMessageChunkEvent,
    ToolCallChunkEvent,
    ToolCallStartEvent,
)
from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.ask_user import AskUserRequest

from ara import perf
from ara.core.plugins import PluginRegistry
from ara.core.session import AraAGUIAdapter, AraRuntime, InterruptDecision
from ara.perf import RuntimePerf, TurnTiming, current_turn


@dataclass
class _FakeHandle:
    when: float
    callback: Any
    context: contextvars.Context
    cancelled: bool = False

    def cancel(self) -> None:
        self.cancelled = True


class _Clock:
    now = 0.0

    def __init__(self) -> None:
        self.handles: list[_FakeHandle] = []

    def __call__(self) -> float:
        return self.now

    def call_at(self, when: float, callback: Any, *, context: contextvars.Context) -> _FakeHandle:
        handle = _FakeHandle(when, callback, context)
        self.handles.append(handle)
        return handle

    def runtime_perf(self) -> RuntimePerf:
        return RuntimePerf(clock=self, call_at=self.call_at)


def test_overlapping_lag_timer_context_and_overdue_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    memory_calls = []

    def memory() -> tuple[int, int]:
        memory_calls.append(True)
        return 31_000_000, 42_000_000

    monkeypatch.setattr(perf, "read_process_memory", memory)
    clock = _Clock()
    runtime = clock.runtime_perf()
    unsubscribe = runtime.subscribe(lambda sample: None)
    first = runtime.start_turn("one", "r1", "agent", "model")
    handle = clock.handles[0]
    assert handle.when == pytest.approx(0.1)
    assert not list(handle.context)
    with first.activate():
        assert current_turn() is first
        clock.now = 0.13
        second = runtime.start_turn("two", "r2", "agent", "model")
        clock.now = 0.15
        handle.context.run(handle.callback)
        assert len(clock.handles) == 2
        assert clock.handles[-1].when == pytest.approx(0.25)
        assert first.loop_lag_max_ms == pytest.approx(50)
        assert second.loop_lag_max_ms == pytest.approx(20)
        clock.now = 0.27
        sample = runtime.finish_turn(first, "ok")
        assert current_turn() is None
    assert runtime.snapshot().active_turns == 1
    assert runtime.snapshot().loop_lag_last_ms == pytest.approx(20)
    assert runtime.snapshot().loop_lag_sampled_at is not None
    assert clock.handles[1].cancelled
    assert sample.rss_mb == 31 and sample.peak_rss_mb == 42
    assert memory_calls == [True]
    assert second.loop_lag_max_ms == pytest.approx(20)
    runtime.finish_turn(second, "cancelled")
    assert clock.handles[-1].cancelled
    assert runtime.snapshot().active_turns == 0
    unsubscribe()
    unsubscribe()
    assert runtime.recent() == [sample, runtime.snapshot().last_turn]
    runtime.close()
    runtime.close()


def test_human_wait_union_frozen_sample_and_closed_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(perf, "read_process_memory", lambda: (None, None))
    clock = _Clock()
    timing = TurnTiming("tid", "rid", "agent", "model", clock=clock, lock_wait_ms=9)
    clock.now = 0.01
    assert timing.mark_first_event() == pytest.approx(10)
    clock.now = 0.02
    end_first = timing.begin_human_wait()
    clock.now = 0.03
    end_second = timing.begin_human_wait()
    clock.now = 0.04
    end_first()
    end_first()
    clock.now = 0.07
    end_second()
    clock.now = 0.08
    assert timing.mark_first_token() == pytest.approx(80)
    unfinished_wait = timing.begin_human_wait()
    clock.now = 0.1
    timing.record_tool_call("tool")
    timing.record_tool_call("tool")
    timing.add_session_load(3, 100, 2)
    sample = timing.finish("interrupt")
    unfinished_wait()
    timing.add_session_save(7, 200, 4)
    assert timing.finish("error") is sample
    assert sample.approval_wait_ms == pytest.approx(70)
    assert sample.active_duration_ms == pytest.approx(30)
    assert sample.lock_wait_ms == 9
    assert sample.tool_calls_count == 1
    assert sample.session_bytes == 100
    assert sample.session_save_ms == 0
    assert sample.ended_at.utcoffset().total_seconds() == 0
    with pytest.raises(ValidationError, match="frozen"):
        sample.outcome = "error"


def test_subscriber_isolation_ring_bound_and_close(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(perf, "read_process_memory", lambda: (None, None))
    runtime = _Clock().runtime_perf()

    def broken(sample: Any) -> None:
        raise RuntimeError("subscriber error")

    unsubscribe_broken = runtime.subscribe(broken)
    seen = []
    unsubscribe_good = runtime.subscribe(seen.append)
    assert runtime.snapshot().enabled
    for i in range(260):
        turn = runtime.start_turn("thread", str(i), "agent", "model")
        runtime.finish_turn(turn, "ok")
    assert len(seen) == 260
    assert runtime.recent(500) == seen[4:]
    assert runtime.recent(0) == []
    assert runtime.recent() == seen[-50:]
    assert runtime.snapshot().last_turn is seen[-1]
    unsubscribe_broken()
    unsubscribe_good()
    assert not runtime.snapshot().enabled
    unfinished = runtime.start_turn("thread", "unfinished", "agent", "model")
    with unfinished.activate():
        runtime.close()
        assert current_turn() is None
        assert runtime.turn_for_thread("thread") is None


@pytest.mark.parametrize(("platform", "current", "peak"), [
    ("linux", 9 * 4096, 703 * 1024),
    ("darwin", None, 703),
    ("win32", None, None),
])
def test_process_memory_units(monkeypatch, platform, current, peak) -> None:
    resource = pytest.importorskip("resource")
    monkeypatch.setattr(perf, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(perf, "open", lambda *a, **kw: io.StringIO("25 9 4 0"), raising=False)
    monkeypatch.setattr(perf, "_page_size", lambda: 4096)
    monkeypatch.setattr(resource, "getrusage", lambda *a: SimpleNamespace(ru_maxrss=703))
    assert perf.read_process_memory() == (current, peak)


def _make_runtime(tmp_path, clock: _Clock) -> AraRuntime:
    runtime = AraRuntime(
        Agent(TestModel()), workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False), enable_workspace=False,
    )
    runtime._perf = clock.runtime_perf()
    runtime.perf.subscribe(lambda sample: None)
    return runtime


@pytest.mark.anyio
@pytest.mark.parametrize("text", [True, False])
async def test_event_selection_and_tool_deduplication(tmp_path, monkeypatch, text) -> None:
    clock = _Clock()
    runtime = _make_runtime(tmp_path, clock)

    async def run_stream(adapter, **kwargs):
        yield RunStartedEvent(thread_id=runtime.thread_id, run_id="run")
        clock.now = 0.01
        yield CustomEvent(name="irrelevant", value={})
        clock.now = 0.02
        yield ToolCallStartEvent(tool_call_id="call", tool_call_name="lookup")
        yield ToolCallChunkEvent(tool_call_id="call", delta="{}")
        yield ToolCallChunkEvent(tool_call_id="nested", subagent_run_id="sub")
        if text:
            clock.now = 0.03
            yield TextMessageChunkEvent(message_id="non-assistant", role="user", delta="user")
            clock.now = 0.04
            yield TextMessageChunkEvent(message_id="answer", role="assistant", delta="")
            clock.now = 0.05
            yield TextMessageChunkEvent(delta="first delta")

    monkeypatch.setattr(AraAGUIAdapter, "run_stream", run_stream)
    async for _ in runtime.stream_run("hello"):
        pass
    sample = runtime.perf.recent(1)[0]
    assert sample.first_event_ms == pytest.approx(20)
    assert sample.ttft_ms == (pytest.approx(50) if text else None)
    assert sample.tool_calls_count == 1
    await runtime.aclose()


@pytest.mark.anyio
async def test_ask_user_uses_explicit_thread_and_unions_overlapping_waits(tmp_path) -> None:
    clock = _Clock()
    runtime = _make_runtime(tmp_path, clock)
    caller = runtime.perf.start_turn("caller", "one", "agent", "model")
    owner = runtime.perf.start_turn("owner", "two", "agent", "model")

    async def ask(request_id, thread_id):
        return await runtime._answer_ask_user(
            AskUserRequest(id=request_id, questions=[]), thread_id=thread_id,
        )

    try:
        with caller.activate():
            clock.now = 0.01
            tasks = [
                asyncio.create_task(ask("unowned", None)),
                asyncio.create_task(ask("owned-1", "owner")),
            ]
            await asyncio.sleep(0)
            clock.now = 0.02
            tasks.append(asyncio.create_task(ask("owned-2", "owner")))
            await asyncio.sleep(0)
            clock.now = 0.04
            runtime.answer_ask_user("owned-1", {}, cancelled=True)
            await tasks[1]
            clock.now = 0.06
            runtime.answer_ask_user("unowned", {}, cancelled=True)
            runtime.answer_ask_user("owned-2", {}, cancelled=True)
            await asyncio.gather(*tasks)
        assert runtime.perf.finish_turn(caller, "ok").approval_wait_ms == 0
        assert runtime.perf.finish_turn(owner, "ok").approval_wait_ms == pytest.approx(50)
    finally:
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("resume_id", ["expected", "unrelated"])
async def test_deferred_approval_is_attributed_only_to_matching_resume(tmp_path, monkeypatch, resume_id) -> None:
    clock = _Clock()
    monkeypatch.setattr("ara.core.session.time", SimpleNamespace(monotonic=clock))
    runtime = _make_runtime(tmp_path, clock)

    async def interrupt(adapter, **kwargs):
        run_input: RunAgentInput = adapter.run_input
        if not run_input.resume:
            yield RunFinishedEvent(
                run_id=run_input.run_id, thread_id=run_input.thread_id,
                outcome=RunFinishedInterruptOutcome(
                    interrupts=[Interrupt(id="expected", reason="approval")],
                ),
            )

    monkeypatch.setattr(AraAGUIAdapter, "run_stream", interrupt)
    async for _ in runtime.stream_run("interrupt"):
        pass
    assert runtime.perf.snapshot().last_turn.outcome == "interrupt"
    assert runtime.thread_status(runtime.thread_id) == "needs_approval"
    clock.now = 1.0
    async for _ in runtime.stream_run(resume=[InterruptDecision(interrupt_id=resume_id, approved=True)]):
        pass
    wait = runtime.perf.snapshot().last_turn.deferred_approval_wait_ms
    if resume_id == "expected":
        assert wait == 1000
    else:
        assert wait is None
    assert not runtime._thread_interrupt_ended_at
    await runtime.aclose()


@pytest.mark.anyio
async def test_runtime_close_finishes_foreground_turn_before_closing_collection(tmp_path, monkeypatch) -> None:
    from ag_ui.core import RunFinishedCancelledOutcome

    runtime = _make_runtime(tmp_path, _Clock())
    entered = asyncio.Event()

    async def run_stream(adapter, **kwargs):
        entered.set()
        await asyncio.Event().wait()
        yield TextMessageChunkEvent(delta="unreachable")

    async def run():
        return [event async for event in runtime.stream_run("cancel me")]

    monkeypatch.setattr(AraAGUIAdapter, "run_stream", run_stream)
    task = asyncio.create_task(run())
    await asyncio.wait_for(entered.wait(), timeout=5)
    await runtime.aclose()
    cancelled, = await task
    assert isinstance(cancelled.outcome, RunFinishedCancelledOutcome)
    assert runtime.perf.snapshot().last_turn.outcome == "cancelled"
    assert runtime.perf.snapshot().active_turns == 0
    assert runtime.thread_status(runtime.thread_id) == "idle"
