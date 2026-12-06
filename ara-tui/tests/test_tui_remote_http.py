"""TUI remote/core parity over HTTP: `HttpAGUITransport` against a real `ara serve` app.

Covers AskUser over HTTP, background SSE events, session fork/search/show/delete across
store + HTTP + TUI `/fork` + CLI, transcript replay, remote welcome metadata, stale/early
AskUser answers, and HTTP cancellation reaching running tools. Pure server behavior lives in
`ara-core/tests/test_server_threads_and_cache.py`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from ag_ui.core import CustomEvent
from conftest import serve_asgi
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai_harness.ask_user import AskUserRequest, Question, QuestionOption
from typer.testing import CliRunner

from ara.cli import app as cli_app
from ara.core.plugins import PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import ASK_USER_EVENT_NAME, NOTICE_EVENT_NAME, WAKEUP_EVENT_NAME, AraRuntime
from ara.core.sessions import SessionStore
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.models import AssistantMessageItem, ToolCallItem, UserPromptItem
from ara.tui.state import TranscriptState
from ara.tui.transport import HttpAGUITransport, InProcessAGUITransport


def _echo_history_model() -> FunctionModel:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        yield f"turn={len(messages)}"

    return FunctionModel(
        lambda messages, _info: ModelResponse(parts=[TextPart(f"turn={len(messages)}")]),
        stream_function=_stream,
    )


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


async def _collect_run(transport: HttpAGUITransport, prompt: str) -> list[Any]:
    return [event async for event in transport.stream_run(prompt)]


def test_remote_ask_user_roundtrip_and_404(tmp_path: Path) -> None:
    """Verify `POST /ask-user/{request_id}` resolves a mid-stream `AskUser` over HTTP."""

    async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
        yield "done"

    agent = Agent(FunctionModel(stream_function=_stream), name="py")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=True,
    )
    asgi_app = create_agui_app(runtime, auth_token="tok-ask")

    async def _run() -> None:
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi_app),
            base_url="http://testserver",
        )
        transport = HttpAGUITransport("http://testserver/ag-ui", token="tok-ask", client=client)
        try:
            # Unknown request_id returns (False, 404, ...)
            ok_missing, status_missing, _ = await transport.submit_ask_user_answer(
                "nonexistent", {"Q": ["A"]}
            )
            assert ok_missing is False and status_missing == 404

            # Simulate an active AskUser request waiting on the server runtime
            ask_req = AskUserRequest(
                id="req-remote-1",
                questions=(
                    Question(
                        header="Env",
                        question="Which target?",
                        options=(QuestionOption(label="staging"), QuestionOption(label="prod")),
                    ),
                ),
            )
            events = []
            runtime.add_event_listener(events.append)
            waiter = asyncio.create_task(runtime._answer_ask_user(ask_req))
            await asyncio.sleep(0.02)

            resolved, status_ok, _ = await transport.submit_ask_user_answer(
                "req-remote-1", {"Env": ["staging"]}, {"Env": "fast"}
            )
            assert resolved is True and status_ok == 200
            answer = await asyncio.wait_for(waiter, timeout=2.0)
            assert [(e.name, e.value["request_id"]) for e in events] == [
                (ASK_USER_EVENT_NAME, ask_req.id), ("ara.ask_user_resolved", ask_req.id),
            ]
            assert answer.cancelled is False
            assert answer.answers[0].header == "Env"
            assert answer.answers[0].selected == ("staging",)
            assert answer.answers[0].custom_answer == "fast"
        finally:
            await transport.aclose()
            await client.aclose()
            await runtime.aclose()

    asyncio.run(_run())


def test_remote_background_events_sse_and_cleanup(tmp_path: Path) -> None:
    """Verify `GET /events` streams live SSE notices & wakeups over TCP and cleans up listeners."""
    runtime = AraRuntime(
        Agent(FunctionModel(lambda _m, _i: None), name="py"),
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    asgi_app = create_agui_app(runtime, auth_token="evt-tok", events_keepalive_seconds=0.05)

    async def _wait_until(predicate: Any) -> None:
        async with asyncio.timeout(2.0):
            while not predicate():
                await asyncio.sleep(0.01)

    async def _run() -> None:
        async with serve_asgi(asgi_app) as base_url:
            transport = HttpAGUITransport(f"{base_url}/ag-ui", token="evt-tok", thread_id="thread-a")
            other_transport = HttpAGUITransport(f"{base_url}/ag-ui", token="evt-tok", thread_id="thread-b")
            received: list[Any] = []
            other_received: list[Any] = []

            async def _consumer() -> None:
                async for ev in transport.stream_background_events():
                    received.append(ev)
                    if len(received) >= 2:
                        break

            async def _other_consumer() -> None:
                async for ev in other_transport.stream_background_events():
                    other_received.append(ev)

            try:
                task = asyncio.create_task(_consumer())
                other_task = asyncio.create_task(_other_consumer())
                await _wait_until(lambda: len(runtime._event_listeners) >= 2)
                assert len(runtime._event_listeners) == 2
                assert len(runtime._wakeup_listeners) == 2

                runtime.publish_event(
                    CustomEvent(name=NOTICE_EVENT_NAME, value={"text": "Job #7 finished", "level": "info"})
                )
                # Wakeup scoped to thread-a must NOT route to thread-b.
                runtime.trigger_wakeup("Summarize job #7", thread_id="thread-a")
                await asyncio.wait_for(task, timeout=3.0)

                assert [ev.name for ev in received] == [NOTICE_EVENT_NAME, WAKEUP_EVENT_NAME]
                assert received[0].value["text"] == "Job #7 finished"
                assert received[1].value["prompt"] == "Summarize job #7"

                # Server shutdown while `other_consumer` is still open must close it promptly.
                asgi_app.shutdown_event.set()
                await asyncio.wait_for(other_task, timeout=2.0)
                assert not any(getattr(e, "name", None) == WAKEUP_EVENT_NAME for e in other_received)

                # Both SSE streams unsubscribed cleanly.
                await _wait_until(lambda: not runtime._event_listeners and not runtime._wakeup_listeners)
            finally:
                await transport.aclose()
                await other_transport.aclose()
                await runtime.aclose()

    asyncio.run(_run())


def test_session_fork_search_show_delete_cli_http_and_tui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover session fork, search, show, and delete across SessionStore, HTTP, TUI `/fork`, and CLI."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))

    async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
        yield "alpha reply"

    agent = Agent(FunctionModel(stream_function=_stream), name="py")
    store = SessionStore(tmp_path / "cfg" / "sessions")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_persistence=True,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    async def _run_in_process() -> tuple[str, str]:
        # Produce one persisted turn
        _ = [ev async for ev in runtime.stream_run("Inspect alpha widgets")]
        orig_id = runtime.thread_id

        # Fork via TUI `/fork`
        transport = InProcessAGUITransport(runtime=runtime)
        app = AraTuiApp(transport, workspace_dir=tmp_path, customizations=TuiCustomizations())
        async with app.run_test(size=(100, 24)) as pilot:
            await pilot.pause()
            await app.execute_slash_command("/fork beta branch")
            await pilot.pause()
        fork_id = runtime.thread_id
        assert fork_id != orig_id

        # Also test HTTP `/sessions?query=...`, `/sessions/fork`, and `DELETE /sessions/{id}`
        asgi_app = create_agui_app(runtime)
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi_app),
            base_url="http://testserver",
        )
        http_transport = HttpAGUITransport(
            "http://testserver/ag-ui", thread_id=orig_id, client=client
        )
        try:
            found = await http_transport.list_sessions(query="beta")
            assert len(found) == 1 and found[0].session_id == fork_id

            http_fork, snap = await http_transport.fork_session(title="remote branch")
            assert http_fork.session_id not in (orig_id, fork_id)
            assert len(snap.messages) >= 2
            # Stateless HTTP fork must NOT mutate server-side runtime.thread_id
            assert runtime.thread_id == fork_id

            # Forking an unsaved/missing thread over HTTP returns 404 (never falls back to shared history)
            missing_fork = await client.post(
                "/sessions/fork", json={"session_id": "nonexistent-thread-id"}
            )
            assert missing_fork.status_code == 404

            # HTTP DELETE requires exact ID (prefix rejected) and refuses a running session (409),
            # while allowing deletion of an idle session cleanly.
            assert await http_transport.delete_session(http_fork.session_id[:6]) is False
            running_lock = runtime._lock_for_thread(fork_id)
            async with running_lock:
                running_del = await client.delete(f"/sessions/{fork_id}")
                assert running_del.status_code == 409

            assert await http_transport.delete_session(http_fork.session_id) is True
            assert await http_transport.delete_session(http_fork.session_id) is False
        finally:
            await http_transport.aclose()
            await client.aclose()
            await runtime.aclose()
        return orig_id, fork_id

    orig_id, fork_id = asyncio.run(_run_in_process())

    runner = CliRunner()
    res_search = runner.invoke(cli_app, ["sessions", "-q", "beta"])
    assert res_search.exit_code == 0, res_search.output
    assert fork_id[:8] in res_search.output
    assert orig_id[:8] not in res_search.output

    res_show = runner.invoke(cli_app, ["sessions", "show", orig_id[:8]])
    assert res_show.exit_code == 0, res_show.output
    assert "Inspect alpha widgets" in res_show.output
    assert "alpha reply" in res_show.output

    res_fork = runner.invoke(cli_app, ["sessions", "fork", orig_id[:8], "--title", "cli [/bold] branch"])
    assert res_fork.exit_code == 0, res_fork.output
    assert "Forked" in res_fork.output

    # Rich markup in session IDs must never crash with MarkupError
    assert runner.invoke(cli_app, ["sessions", "delete", "[/x]"]).exit_code == 1
    assert runner.invoke(cli_app, ["sessions", "show", "[/x]"]).exit_code == 1

    res_del = runner.invoke(cli_app, ["sessions", "delete", fork_id[:8]])
    assert res_del.exit_code == 0, res_del.output
    assert not store.list(query="beta")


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


@pytest.mark.anyio
@pytest.mark.parametrize("ara_server", [True, False])
async def test_remote_welcome_uses_health_metadata(tmp_path: Path, ara_server: bool) -> None:
    from textual.widgets import Static

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/health" and ara_server:
            return httpx2.Response(200, json={
                "agentName": "py",
                "model": "chatgpt:gpt-6-luna",
                "modelDisplayName": "GPT-6 Luna (ChatGPT)",
            })
        return httpx2.Response(404)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        transport = HttpAGUITransport("http://testserver/ag-ui", client=client)
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            title = str(app.query_one(".welcome-title", Static).content)
            if ara_server:
                assert "[bold]py[/bold]" in title and "GPT-6 Luna (ChatGPT)" in title
            else:
                assert "http://testserver/ag-ui" in title


@pytest.mark.anyio
async def test_stale_answer_404_preserves_replacement_card(tmp_path: Path) -> None:
    from ara.tui.widgets.interrupts import ApprovalCard, AskUserSubmitted

    started, release = asyncio.Event(), asyncio.Event()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ask-user/first":
            started.set()
            await release.wait()
        return httpx2.Response(404)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        app = AraTuiApp(HttpAGUITransport("http://test/ag-ui", client=client), workspace_dir=tmp_path)
        async with app.run_test():
            async def show(request_id: str) -> None:
                await app._apply_actions(app.state.apply(CustomEvent(name=ASK_USER_EVENT_NAME, value={
                    "request_id": request_id, "approval_tool": "shell",
                    "questions": [{"header": "Approval", "question": request_id}],
                })))

            await show("first")
            post = asyncio.create_task(app.on_ask_user_submitted(AskUserSubmitted(
                request_id="first", answers={}, custom_answers={}, cancelled=True,
            )))
            await asyncio.wait_for(started.wait(), 2)
            await show("second")
            release.set()
            await post
            assert app.state.pending_ask_user.request_id == "second"
            assert len(app.query(ApprovalCard)) == 1


@pytest.mark.anyio
async def test_in_process_welcome_uses_agent_name(tmp_path: Path) -> None:
    from textual.widgets import Static

    agent = Agent("test", name="py")
    app = AraTuiApp(InProcessAGUITransport(agent, workspace_dir=tmp_path), workspace_dir=tmp_path)
    async with app.run_test():
        assert "[bold]py[/bold]" in str(app.query_one(".welcome-title", Static).content)


@pytest.mark.anyio
async def test_resolution_before_http_success_keeps_receipt(tmp_path: Path, monkeypatch) -> None:
    from unittest.mock import AsyncMock
    from ara.tui.widgets.composer import Composer
    from ara.tui.widgets.interrupts import AskUserSubmitted

    started, release = asyncio.Event(), asyncio.Event()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ask-user/one":
            started.set()
            await release.wait()
            return httpx2.Response(200, json={"ok": True})
        return httpx2.Response(404)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        app = AraTuiApp(HttpAGUITransport("http://test/ag-ui", client=client), workspace_dir=tmp_path)
        async with app.run_test() as pilot:
            await app._apply_actions(app.state.apply(CustomEvent(name=ASK_USER_EVENT_NAME, value={
                "request_id": "one", "approval_tool": "shell", "questions": [],
            })))
            post = asyncio.create_task(app.on_ask_user_submitted(AskUserSubmitted(
                request_id="one", answers={}, custom_answers={}, cancelled=True, receipt="cancelled · shell",
            )))
            await asyncio.wait_for(started.wait(), 2)
            await app._apply_actions(app.state.apply(CustomEvent(
                name="ara.ask_user_resolved", value={"request_id": "one"},
            )))
            await pilot.pause()
            assert app.query_one(Composer).editor.has_focus
            drain = AsyncMock()
            monkeypatch.setattr(app, "_drain_queue_if_ready", drain)
            release.set()
            await post
            drain.assert_awaited_once()
            assert app.query_one(Composer).editor.has_focus
            assert any(getattr(item, "text", "") == "cancelled · shell" for item in app.state.items)


@pytest.mark.anyio
async def test_http_cancel_reaches_running_tool_and_drops_local_cancelled_prompt(tmp_path):
    from ag_ui.core import RunFinishedCancelledOutcome, RunFinishedEvent

    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def stream(messages, _info):
        if any(getattr(part, "content", "") == "cancel me" for part in messages[-1].parts):
            yield {0: DeltaToolCall(name="wait_for_cancel", json_args="{}", tool_call_id="wait")}
        else:
            yield "next turn"

    agent = Agent(FunctionModel(stream_function=stream))

    @agent.tool_plain
    async def wait_for_cancel() -> str:
        entered.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()
        return "completed"

    runtime = AraRuntime(agent, workspace_dir=tmp_path, enable_permissions=False)
    async with serve_asgi(create_agui_app(runtime)) as base_url:
        transport = HttpAGUITransport(f"{base_url}/ag-ui")
        try:
            async with asyncio.timeout(10):
                active = asyncio.create_task(_collect_run(transport, "cancel me"))
                await entered.wait()
                transport.cancel()
                await stopped.wait()
                finish = next(ev for ev in await active if isinstance(ev, RunFinishedEvent))
                assert isinstance(finish.outcome, RunFinishedCancelledOutcome)
                assert not transport._messages
        finally:
            await transport.aclose()
            await runtime.aclose()
