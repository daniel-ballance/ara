import asyncio
from datetime import UTC, datetime

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.step_persistence import ContinuableSnapshot, RunRecord, ToolEffectRecord

from ara.core.server import create_agui_app
from ara.core.session import AraRuntime, InterruptDecision
from ara.core.sessions import SessionStore


@pytest.fixture
async def runtime(tmp_path):
    model = TestModel()
    agent = Agent(model, name="test")
    runtime = AraRuntime(
        agent, workspace_dir=tmp_path, state_dir=tmp_path / "state",
        session_store=SessionStore(tmp_path / "sessions"), allow_extensions=False,
        enable_permissions=False, enable_ask_user=False, enable_a2ui=False,
    )
    yield runtime
    await runtime.aclose()


def interrupted(runtime, thread_id, step_id):
    return runtime.session_store.save(
        session_id=thread_id, workspace_dir=runtime.workspace_dir, model="test:test",
        agent_name="test", active_step=(step_id, "dead-runtime", datetime.now(UTC)),
        messages=[ModelRequest(parts=[UserPromptPart("Save the file")])],
    )


@pytest.mark.anyio
async def test_recovery_closes_unresolved_effect_without_replay(runtime):
    interrupted(runtime, "crashed", "step-crashed")
    store = runtime._new_step_store("crashed")
    await store.register_run(RunRecord(run_id="step-crashed", conversation_id="crashed"))
    meta, history = runtime.session_store.load("crashed", sanitize=False)
    await store.save_snapshot(ContinuableSnapshot(
        run_id="step-crashed", step_index=1, state="interrupted",
        messages=[*history, ModelResponse(parts=[ToolCallPart("write_file", {"path": "a"}, "write-1")])],
    ))
    await store.record_tool_effect(ToolEffectRecord(
        run_id="step-crashed", tool_name="write_file", tool_call_id="write-1", status="started",
    ))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_agui_app(runtime, serve_web=False)),
        base_url="http://ara.local",
    ) as client:
        response = await client.get("/threads/crashed/snapshot")
        assert response.status_code == 200
        summary = response.json()["summary"]
        assert summary["recovery_notice"] and summary["last_run_status"] == "failed"
        assert summary["active_step_run_id"] is None

    _, messages = runtime.session_store.load("crashed", sanitize=False)
    result = messages[-1].parts[-1]
    assert isinstance(result, ToolReturnPart)
    assert "side effects unknown" in result.content
    assert "Do not re-run automatically" in result.content
    assert not (runtime.workspace_dir / "a").exists()
    assert runtime.session_store.commit_recovery(
        "crashed", expected_active_step_run_id=meta.active_step_run_id, messages=[],
        run_outcome="failed", recovery_notice="stale",
    ) is None


@pytest.mark.anyio
async def test_unregistered_run_recovery_skips_live_turns_and_preserves_prompt(runtime):
    interrupted(runtime, "early", "step-absent")
    hold = asyncio.create_task(asyncio.Event().wait())
    runtime._detached_run_tasks["early"] = hold
    try:
        await runtime.ensure_thread_reconciled("early")
        assert runtime.session_store.load_meta("early").active_step_run_id == "step-absent"
    finally:
        hold.cancel()
        await asyncio.gather(hold, return_exceptions=True)
        del runtime._detached_run_tasks["early"]
    await runtime.ensure_thread_reconciled("early")
    summary, messages = runtime.session_store.load("early")
    assert summary.active_step_run_id is None
    assert summary.recovery_notice
    assert messages[0].parts[0].content == "Save the file"


@pytest.mark.anyio
async def test_paused_run_resumes_with_fresh_step_id(runtime):
    executed = []

    @runtime._agent.tool_plain(requires_approval=True)
    def record() -> str:
        executed.append("recorded")
        return "done"

    paused = [event async for event in runtime.stream_run("Call record")]
    terminal = next(ev for ev in paused if ev.type == "RUN_FINISHED")
    interrupt, = terminal.outcome.interrupts
    meta, raw = runtime.session_store.load(runtime.thread_id, sanitize=False)
    assert meta.active_step_run_id is None and meta.last_run_status is None
    assert isinstance(raw[-1].parts[-1], ToolCallPart)
    assert not executed
    before = await runtime._new_step_store(runtime.thread_id).list_runs()
    resumed = [
        event async for event in runtime.stream_run(
            resume=[InterruptDecision(interrupt_id=interrupt.id, approved=True)],
        )
    ]
    after = await runtime._new_step_store(runtime.thread_id).list_runs()
    assert any(event.type == "RUN_FINISHED" for event in resumed)
    assert executed == ["recorded"]
    assert len(before) == 1 and len(after) == 2
    assert {run.conversation_id for run in after} == {runtime.thread_id}
    assert all(run.run_id.startswith("step-") for run in after)


@pytest.mark.anyio
async def test_run_level_step_persistence_supersedes_spec_capability(tmp_path):
    from pydantic_ai_harness.step_persistence import SqliteStepStore, StepPersistence

    layout = tmp_path / "state"
    layout.mkdir()
    spec_store = SqliteStepStore(database=layout / "spec.db")
    agent = Agent(TestModel(), capabilities=[StepPersistence(store=spec_store)], name="test")
    runtime = AraRuntime(
        agent, workspace_dir=tmp_path, state_dir=layout,
        session_store=SessionStore(tmp_path / "sessions"), allow_extensions=False,
        enable_permissions=False, enable_ask_user=False, enable_a2ui=False,
    )
    try:
        events = [ev async for ev in runtime.stream_run("Hello")]
        assert events[-1].type == "RUN_FINISHED"
        assert await spec_store.list_runs() == []
        runs = await runtime._new_step_store(runtime.thread_id).list_runs()
        assert len(runs) == 1 and runs[0].run_id.startswith("step-")
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_cross_process_live_turn_lock_blocks_false_recovery(tmp_path):
    """P1-1 regression: a second runtime must not recover a thread whose turn lock is still held."""
    from datetime import UTC, datetime
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    store = SessionStore(tmp_path / "sessions")
    rt_tui = AraRuntime(
        Agent(TestModel(), name="test"), workspace_dir=tmp_path, state_dir=tmp_path / "state",
        session_store=store, allow_extensions=False, enable_permissions=False,
        enable_ask_user=False, enable_a2ui=False,
    )
    rt_web = AraRuntime(
        Agent(TestModel(), name="test"), workspace_dir=tmp_path, state_dir=tmp_path / "state",
        session_store=store, allow_extensions=False, enable_permissions=False,
        enable_ask_user=False, enable_a2ui=False,
    )
    tid = "shared-live-thread"
    lock_fd = None
    try:
        lock_fd = rt_tui._try_acquire_session_run_lock(tid)
        assert lock_fd is not None
        store.save(
            session_id=tid,
            workspace_dir=tmp_path,
            agent_name="test",
            model="test",
            messages=[ModelRequest(parts=[UserPromptPart(content="Working in TUI")])],
            active_step=("step-live-1", rt_tui._runtime_id, datetime.now(UTC)),
        )
        # While TUI holds the per-session lock, Web reconciliation must leave the live turn alone.
        await rt_web.ensure_thread_reconciled(tid)
        meta_during = store.load_meta(tid, exact=True)
        assert meta_during.active_step_run_id == "step-live-1"
        assert meta_during.last_run_status is None
        assert meta_during.recovery_notice is None

        # Once the lock is released (simulating TUI crash without clearing active_step_run_id),
        # Web reconciles cleanly.
        rt_tui._release_session_run_lock(lock_fd)
        lock_fd = None
        await rt_web.ensure_thread_reconciled(tid)
        meta_after = store.load_meta(tid, exact=True)
        assert meta_after.active_step_run_id is None
        assert meta_after.last_run_status == "failed"
        assert meta_after.recovery_notice is not None
    finally:
        rt_tui._release_session_run_lock(lock_fd)
        await rt_tui.aclose()
        await rt_web.aclose()
