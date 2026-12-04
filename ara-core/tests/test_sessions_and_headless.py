"""Tests for persistent JSONL sessions, resume replay, HTTP endpoints, and headless `ara run`."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from ara.core.headless import stream_headless_runtime
from ara.core.plugins import PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore
from ara.tui.models import AssistantMessageItem, ToolCallItem, UserPromptItem
from ara.tui.state import TranscriptState
from ara.tui.transport import HttpAGUITransport


def _echo_history_model() -> FunctionModel:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        yield f"turn={len(messages)}"

    def _sync(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(f"turn={len(messages)}")])

    return FunctionModel(_sync, stream_function=_stream)


def _tool_and_reply_model() -> FunctionModel:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        if len(messages) == 1:
            yield DeltaToolCalls({0: DeltaToolCall(name="ping", json_args='{"msg": "hi"}')})
            return
        yield "ponged cleanly"

    def _sync(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="ping", args={"msg": "hi"})])
        return ModelResponse(parts=[TextPart("ponged cleanly")])

    return FunctionModel(_sync, stream_function=_stream)


def test_session_store_save_load_prefix_filter_and_delete(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    ws_a = tmp_path / "proj-a"
    ws_b = tmp_path / "proj-b"
    ws_a.mkdir()
    ws_b.mkdir()

    agent = Agent(_echo_history_model(), name="py")
    rt_a = AraRuntime(
        agent,
        workspace_dir=ws_a,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        thread_id="aaaa1111-0000-0000-0000-000000000001",
    )
    rt_b = AraRuntime(
        agent,
        workspace_dir=ws_b,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        thread_id="bbbb2222-0000-0000-0000-000000000002",
    )

    async def _run() -> None:
        async for _ in rt_a.stream_run("First prompt in A"):
            pass
        async for _ in rt_b.stream_run("Prompt in B"):
            pass

    asyncio.run(_run())

    only_a = store.list(workspace_dir=ws_a)
    assert [s.session_id for s in only_a] == ["aaaa1111-0000-0000-0000-000000000001"]
    assert only_a[0].title == "First prompt in A"
    assert only_a[0].message_count == 2

    all_sessions = store.list()
    assert len(all_sessions) == 2
    assert all_sessions[0].session_id == "bbbb2222-0000-0000-0000-000000000002"

    # Prefix lookup works
    meta, msgs = store.load("aaaa1111")
    assert meta.session_id == "aaaa1111-0000-0000-0000-000000000001"
    assert len(msgs) == 2

    # Resume into a brand-new runtime preserves full message history
    rt_resumed = AraRuntime(
        agent,
        workspace_dir=ws_a,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    resumed = rt_resumed.resume_latest()
    assert resumed is not None
    summary, snapshot = resumed
    assert summary.session_id == "aaaa1111-0000-0000-0000-000000000001"
    assert len(snapshot.messages) == 2

    # Follow-up turn sees prior history (len=3: req1, resp1, req2)
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    code = asyncio.run(
        stream_headless_runtime(rt_resumed, "Follow-up", stdout=out_buf, stderr=err_buf)
    )
    assert code == 0
    assert out_buf.getvalue().strip() == "turn=3"

    assert store.delete("bbbb2222") is True
    assert store.delete("missing") is False


def test_resume_snapshot_replays_tool_calls_and_replies_into_transcript_state(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "sessions")
    agent = Agent(_tool_and_reply_model(), name="ara")

    @agent.tool_plain
    def ping(msg: str) -> str:
        return f"echo:{msg}"

    rt = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    async def _run() -> None:
        async for _ in rt.stream_run("Say ping"):
            pass

    asyncio.run(_run())

    _, snapshot = rt.resume_session(rt.thread_id)
    state = TranscriptState()
    state.apply(snapshot)

    users = [it for it in state.items if isinstance(it, UserPromptItem)]
    tools = [it for it in state.items if isinstance(it, ToolCallItem)]
    assts = [it for it in state.items if isinstance(it, AssistantMessageItem)]
    assert [u.text for u in users] == ["Say ping"]
    assert len(tools) == 1
    assert tools[0].name == "ping"
    assert tools[0].result == "echo:hi"
    assert tools[0].status == "done"
    assert [a.text for a in assts] == ["ponged cleanly"]


def test_headless_json_mode_emits_valid_agui_ndjson(tmp_path: Path) -> None:
    agent = Agent(_echo_history_model(), name="py")
    rt = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    out = io.StringIO()
    err = io.StringIO()
    code = asyncio.run(
        stream_headless_runtime(rt, "hello headless", json_events=True, stdout=out, stderr=err)
    )
    assert code == 0
    lines = [ln for ln in out.getvalue().splitlines() if ln.strip()]
    parsed = [json.loads(ln) for ln in lines]
    types = [ev["type"] for ev in parsed]
    assert "RUN_STARTED" in types
    assert "TEXT_MESSAGE_CONTENT" in types or "TEXT_MESSAGE_CHUNK" in types
    assert "RUN_FINISHED" in types


def test_http_server_sessions_and_models_endpoints_roundtrip(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    agent = Agent(_echo_history_model(), name="ara")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    asgi_app = create_agui_app(runtime)

    async def _run() -> None:
        async for _ in runtime.stream_run("Saved over core"):
            pass

        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi_app),
            base_url="http://testserver",
        )
        transport = HttpAGUITransport("http://testserver/ag-ui", client=client)
        try:
            sessions = await transport.list_sessions()
            assert len(sessions) == 1
            assert sessions[0].title == "Saved over core"

            summary, snapshot = await transport.resume_session(sessions[0].session_id)
            assert summary.session_id == runtime.thread_id
            assert len(snapshot.messages) == 2

            models = await transport.discover_models()
            assert len(models) >= 1

            # Switching model over HTTP updates active label & clears null context_window.
            def fake_set(ref: str) -> str:
                runtime._model_label = ref
                runtime._context_window = None
                return ref

            runtime.set_model = fake_set  # type: ignore[method-assign]
            transport._remote_context_window = 128_000
            switched = await transport.switch_model("chatgpt:gpt-6.2-sol")
            assert switched == "chatgpt:gpt-6.2-sol"
            assert transport.context_window is None
        finally:
            await transport.aclose()
            await client.aclose()

    asyncio.run(_run())


def test_session_id_sanitization_and_dangling_tool_call_recovery(tmp_path: Path) -> None:
    """Reject traversal/glob IDs and repair trailing unprocessed tool calls on resume."""
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    store = SessionStore(tmp_path / "sessions")
    for bad_id in ("../escape", "**/x", "abc*", "a[0]", "a/b", ""):
        with pytest.raises(ValueError, match="Invalid session id"):
            store.load(bad_id)
        assert store.delete(bad_id) is False

    # Persist a broken history ending with an unanswered ToolCallPart (mid-tool crash/cancel)
    dangling = [
        ModelRequest(parts=[UserPromptPart(content="Run tool")]),
        ModelResponse(parts=[ToolCallPart(tool_name="ping", args={"msg": "x"}, tool_call_id="tc-1")]),
    ]
    store.save(
        session_id="dangling-1",
        workspace_dir=tmp_path,
        agent_name="ara",
        model="function:test",
        messages=dangling,
    )

    agent = Agent(_echo_history_model(), name="ara")
    rt = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    rt.resume_session("dangling-1")
    # Resumed session accepts a brand-new user prompt cleanly without UserError!
    out = io.StringIO()
    err = io.StringIO()
    code = asyncio.run(stream_headless_runtime(rt, "Continue anyway", stdout=out, stderr=err))
    assert code == 0
    assert out.getvalue().strip().startswith("turn=")


def test_headless_never_hangs_on_ask_user(tmp_path: Path) -> None:
    """When `enable_ask_user=False` or an `ara.ask_user` event arrives, headless exits promptly."""
    from pydantic_ai_harness.ask_user import AskUserRequest, Question, QuestionOption

    agent = Agent(_echo_history_model(), name="ara")
    rt = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    async def _check() -> None:
        resp = await rt._answer_ask_user(
            AskUserRequest(
                id="q1",
                questions=(
                    Question(
                        header="Confirm",
                        question="Proceed?",
                        options=(QuestionOption(label="Yes"), QuestionOption(label="No")),
                    ),
                ),
            )
        )
        assert resp.cancelled is True

    asyncio.run(_check())


@pytest.mark.anyio
async def test_session_byte_counts_cold_load_parent_and_warm_cache(tmp_path, monkeypatch) -> None:
    from ag_ui.core import RunAgentInput, UserMessage

    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, shutdown_telemetry

    store = SessionStore(tmp_path / "sessions")
    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=tmp_path / "ara.jsonl", log_level="DEBUG"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    sizes = []
    runtime = AraRuntime(
        Agent(_echo_history_model()), workspace_dir=tmp_path, session_store=store,
        enable_workspace=False, enable_a2ui=False,
    )

    async def turn(number):
        inp = RunAgentInput(
            thread_id="stored", run_id=f"run-{number}",
            messages=[UserMessage(id=f"user-{number}", role="user", content="día ☀")],
        )
        async for _ in runtime.stream_run(run_input=inp):
            pass
        sample = runtime.perf.snapshot().last_turn
        sizes.append(store._path_for("stored").stat().st_size)
        assert sample.session_bytes == sizes[-1]
        assert sample.session_messages_count == number * 2
        assert sample.session_save_ms > 0
        return sample

    try:
        await turn(1)
        runtime._thread_histories.clear()
        assert (await turn(2)).session_load_ms > 0
        assert (await turn(3)).session_load_ms == 0
        spans = exporter.get_finished_spans()
        turn_spans = {
            span.attributes["ara.run_id"]: span for span in spans if span.name == "ara.core.turn"
        }
        load, = [span for span in spans if span.name == "ara.session.load"]
        assert load.parent.span_id == turn_spans["run-2"].context.span_id
        assert load.attributes["ara.session.bytes"] == sizes[0]
        assert [s.attributes["ara.session.bytes"] for s in spans if s.name == "ara.session.save"] == sizes
        assert turn_spans["run-2"].attributes["ara.session.bytes"] == sizes[1]

        def fail_replace(*args):
            raise OSError("replacement failed")

        monkeypatch.setattr("ara.core.sessions.os.replace", fail_replace)
        with pytest.raises(OSError, match="replacement failed"):
            store.save(
                session_id="stored", workspace_dir=tmp_path, agent_name="agent",
                model="model", messages=[],
            )
        failed = exporter.get_finished_spans()[-1]
        assert failed.name == "ara.session.save"
        assert failed.attributes["ara.outcome"] == "error"
        assert "ara.session.bytes" not in failed.attributes
        assert store._path_for("stored").stat().st_size == sizes[-1]
    finally:
        await runtime.aclose()
        shutdown_telemetry()


@pytest.mark.anyio
async def test_cancel_during_first_model_request_withdraws_prompt_before_next_turn(tmp_path):
    from ag_ui.core import RunFinishedCancelledOutcome, RunFinishedEvent
    from pydantic_ai.messages import UserPromptPart

    entered = asyncio.Event()
    seen = []

    async def stream(messages, _info):
        seen.append([
            part.content for msg in messages for part in msg.parts
            if isinstance(part, UserPromptPart)
        ])
        if len(seen) == 1:
            entered.set()
            await asyncio.Future()
        yield "ok"

    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=stream)),
        workspace_dir=tmp_path,
        session_store=SessionStore(tmp_path / "sessions"),
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    async def run(prompt):
        return [event async for event in runtime.stream_run(prompt)]

    async with asyncio.timeout(10):
        try:
            first = asyncio.create_task(run("Do the discarded task"))
            await entered.wait()
            runtime.cancel(thread_id=runtime.thread_id)
            assert any(
                isinstance(event, RunFinishedEvent)
                and isinstance(event.outcome, RunFinishedCancelledOutcome)
                for event in await first
            )
            await run("Unrelated prompt")
            assert seen[-1] == ["[Prompt withdrawn by the user]", "Unrelated prompt"]
        finally:
            await runtime.aclose()


@pytest.mark.anyio
async def test_cancelling_second_turn_keeps_first_turn_prompt_and_reply(tmp_path):
    """Withdrawing a cancelled prompt must only touch the cancelled turn, never earlier history."""
    from pydantic_ai.messages import TextPart, UserPromptPart

    entered = asyncio.Event()
    seen = []

    async def stream(messages, _info):
        seen.append([
            part.content for msg in messages for part in msg.parts
            if isinstance(part, (UserPromptPart, TextPart))
        ])
        if len(seen) == 2:
            entered.set()
            await asyncio.Future()
        yield f"reply-{len(seen)}"

    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=stream)),
        workspace_dir=tmp_path,
        session_store=SessionStore(tmp_path / "sessions"),
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    async def run(prompt):
        return [event async for event in runtime.stream_run(prompt)]

    async with asyncio.timeout(10):
        try:
            await run("First kept prompt")
            second = asyncio.create_task(run("Second discarded prompt"))
            await entered.wait()
            runtime.cancel(thread_id=runtime.thread_id)
            await second
            await run("Third prompt")
            assert seen[-1] == [
                "First kept prompt", "reply-1", "[Prompt withdrawn by the user]", "Third prompt",
            ]
        finally:
            await runtime.aclose()


@pytest.mark.anyio
async def test_failed_turn_persists_user_prompt_and_logs_safe_error_diagnostics(tmp_path):
    """A mid-turn error must keep the submitted prompt on disk and log HTTP/error metadata without content capture."""
    from ag_ui.core import RunErrorEvent
    from pydantic_ai.messages import UserPromptPart

    from ara.settings import TelemetrySettings
    from ara.telemetry import LogEntry, configure_telemetry, shutdown_telemetry

    log_path = tmp_path / "ara-test-err.jsonl"
    configure_telemetry(
        settings=TelemetrySettings(
            enabled=False,
            log_file=log_path,
            log_level="INFO",
            capture_content=False,
        ),
    )

    async def failing_stream(messages, _info):
        if False:  # pragma: no cover - keep async generator signature
            yield ""
        raise RuntimeError("ModelHTTPError: status_code: 502 Bad Gateway upstream")

    store = SessionStore(tmp_path / "sessions")
    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=failing_stream)),
        workspace_dir=tmp_path,
        session_store=store,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    try:
        events = [ev async for ev in runtime.stream_run("Build my budget tracker")]
        assert any(isinstance(ev, RunErrorEvent) for ev in events)

        # Prompt must survive both on disk (across server restart) and in thread snapshot.
        _meta, persisted = store.load(runtime.thread_id)
        prompts = [
            part.content
            for msg in persisted
            for part in msg.parts
            if isinstance(part, UserPromptPart)
        ]
        assert prompts == ["Build my budget tracker"]

        snap = runtime.get_thread_snapshot(runtime.thread_id)
        snap_user_msgs = [
            m for m in snap["snapshot"]["messages"] if m.get("role") == "user"
        ]
        assert len(snap_user_msgs) == 1
        assert snap_user_msgs[0]["content"] == "Build my budget tracker"

        # Structured log must include safe error metadata even with capture_content=False.
        entries = [
            LogEntry.model_validate_json(line)
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        err_entries = [e for e in entries if e.fields.get("event") == "turn.error"]
        assert err_entries, f"Expected turn.error entry in {entries!r}"
        assert err_entries[-1].fields.get("http_status") == 502
        assert err_entries[-1].fields.get("error_type") == "ModelHTTPError"
        assert "Build my budget tracker" not in err_entries[-1].msg
    finally:
        await runtime.aclose()
        shutdown_telemetry()
