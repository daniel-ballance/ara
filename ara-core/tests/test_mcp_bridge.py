"""Exercise the agentic tool rendezvous at its HTTP and provider entry points."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import copy_context
from types import SimpleNamespace

import pytest
from pydantic_ai.exceptions import ModelHTTPError, UserError
from pydantic_ai.messages import ModelRequest, ToolReturnPart, UserPromptPart
from pydantic_ai.models import ModelProfile, ModelRequestParameters, override_allow_model_requests
from pydantic_ai.native_tools import WebSearchTool
from pydantic_ai.tools import ToolDefinition

from ara.providers._common import extract_latest_tool_returns

pytest.importorskip("fastmcp")

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

from ara.providers._mcp_bridge import FastMCPToolBridge, ToolResultPayload

pytestmark = pytest.mark.anyio

TOOL = ToolDefinition(name="run", parameters_json_schema={"type": "object"})
PARAMETERS = ModelRequestParameters(function_tools=[TOOL])


def _client(bridge):
    return Client(StreamableHttpTransport(bridge.url, headers=bridge.headers))


@pytest.mark.parametrize("antigravity", [False, True])
async def test_same_name_results_match_id_and_arguments_in_both_arrival_orders(monkeypatch, antigravity):
    bridge = FastMCPToolBridge(ignore_tool_summary=antigravity)
    second_args = {"n": 2, "toolSummary": "synthetic"} if antigravity else {"n": 2}
    bridge.sync_tools([TOOL])
    first_waiting = asyncio.Event()
    original = bridge._await_tool_result

    async def observed(name, arguments):
        if arguments == second_args:
            first_waiting.set()
        return await original(name, arguments)

    monkeypatch.setattr(bridge, "_await_tool_result", observed)
    async with asyncio.timeout(5), bridge, _client(bridge) as client:
        bridge.begin_turn()
        bridge.expect_call("a", "run", {"n": 1, "other": "value"})
        bridge.expect_call("b", "run", {"n": 2})
        waiting = asyncio.create_task(client.call_tool("run", second_args))
        await first_waiting.wait()

        assert not bridge.deliver_tool_results([ToolResultPayload("run", "stale", tool_call_id="old")])
        returns = ModelRequest(parts=[
            ToolReturnPart("run", "first", "a"),
            ToolReturnPart("run", "second", "b", outcome="retried"),
        ])
        assert bridge.deliver_tool_results(extract_latest_tool_returns([returns]))
        assert bridge.deliver_tool_results([ToolResultPayload("run", "duplicate", tool_call_id="a")])
        # The first HTTP request was for b and the first result was for a.
        with pytest.raises(ToolError, match="second"):
            await waiting
        result = await client.call_tool("run", {"other": "value", "n": 1})
        assert result.content[0].text == "first"
        assert bridge.finish_turn()


async def test_cancel_overrides_result_before_waiting_http_handler_resumes(monkeypatch):
    bridge = FastMCPToolBridge()
    bridge.sync_tools([TOOL])
    arrived = asyncio.Event()
    original = bridge._await_tool_result

    async def observed(name, arguments):
        arrived.set()
        return await original(name, arguments)

    monkeypatch.setattr(bridge, "_await_tool_result", observed)
    async with asyncio.timeout(5), bridge, _client(bridge) as client:
        bridge.begin_turn()
        bridge.expect_call("a", "run", {})
        waiting = asyncio.create_task(client.call_tool("run", {}))
        await arrived.wait()
        assert bridge.deliver_tool_results([ToolResultPayload("run", "success", tool_call_id="a")])
        bridge.cancel_pending("Test reset.")
        with pytest.raises(ToolError, match="Test reset"):
            await waiting


async def test_identical_overlapping_calls_fail_explicitly(monkeypatch):
    bridge = FastMCPToolBridge()
    bridge.sync_tools([TOOL])
    arrived = asyncio.Event()
    original = bridge._await_tool_result

    async def observed(name, arguments):
        arrived.set()
        return await original(name, arguments)

    monkeypatch.setattr(bridge, "_await_tool_result", observed)
    async with asyncio.timeout(5), bridge, _client(bridge) as client:
        bridge.begin_turn()
        bridge.expect_call("a", "run", {})
        waiting = asyncio.create_task(client.call_tool("run", {}))
        await arrived.wait()
        with pytest.raises(RuntimeError, match="Cannot correlate"):
            bridge.expect_call("b", "run", {})
        with pytest.raises(ToolError, match="Cannot correlate"):
            await waiting
        assert not bridge.finish_turn()


@pytest.mark.parametrize("stop", [False, True])
async def test_late_http_handler_cannot_join_a_retired_prompt(monkeypatch, stop):
    bridge = FastMCPToolBridge()
    bridge.sync_tools([TOOL])
    entered, release = asyncio.Event(), asyncio.Event()
    admitted = None
    original = bridge._await_tool_result

    async def delay(name, arguments):
        nonlocal admitted
        admitted = copy_context()
        entered.set()
        await release.wait()
        return await original(name, arguments)

    monkeypatch.setattr(bridge, "_await_tool_result", delay)
    async with asyncio.timeout(5), bridge, _client(bridge) as client:
        bridge.begin_turn()
        bridge.expect_call("a", "run", {})
        late = asyncio.create_task(client.call_tool("run", {}))
        await entered.wait()
        if stop:
            shutdown = asyncio.create_task(bridge.stop())
            await asyncio.sleep(0)  # stop has revoked admission before awaiting Uvicorn.
        else:
            bridge.cancel_pending("Test reset.")
            bridge.begin_turn()
            bridge.expect_call("b", "run", {})
            assert bridge.deliver_tool_results([ToolResultPayload("run", "next", tool_call_id="b")])

        release.set()
        with pytest.raises(ToolError, match="Ara session closed|Test reset"):
            await late
        if stop:
            await shutdown
            assert bridge._serve_task is None
            # If a decoder survives the server's bounded shutdown, it still owns
            # the old HTTP context and cannot create a new waiter.
            result = await asyncio.create_task(original("run", {}), context=admitted)
            assert result.is_error and result.content == "Ara session closed."
        else:
            assert (await client.call_tool("run", {})).content[0].text == "next"
            assert bridge.finish_turn()


def _provider(name):
    return SimpleNamespace(
        name=name, canonical_system=None, base_url=None, effort=None, disable_telemetry=False,
        binary=SimpleNamespace(path="/test/backend"),
        _configured_model_profile=lambda _: {},
    )


def _mock_claude_backend(
    monkeypatch,
    events,
    callbacks,
    *,
    block_start=False,
    complete_prompt=False,
    cancel_gate=None,
    http_error_status: int | None = None,
):
    started, closed, prompt, reply, failed = events
    sdk = pytest.importorskip("claude_agent_sdk")
    from ara.providers.claude import model, session as claude_session

    class Backend:
        def __init__(self, **kwargs):
            self.options = kwargs.get("options")
            self.interrupted = False
            self._prompt_text = ""

        async def connect(self):
            started.set()
            if block_start:
                await asyncio.Future()

        async def disconnect(self):
            closed.set()

        async def interrupt(self):
            self.interrupted = True

        async def query(self, text):
            self._prompt_text = text if isinstance(text, str) else ""
            prompt.set()

        async def receive_response(self):
            try:
                await reply.wait()
            except asyncio.CancelledError:
                if cancel_gate is not None:
                    entered, release = cancel_gate
                    entered.set()
                    await release.wait()
                raise
            if http_error_status is not None:
                yield sdk.ResultMessage(
                    subtype="success",
                    duration_ms=1,
                    duration_api_ms=1,
                    is_error=True,
                    num_turns=1,
                    session_id="s",
                    result="rate limited",
                    api_error_status=http_error_status,
                )
                return
            if complete_prompt:
                yield sdk.AssistantMessage([sdk.TextBlock(self._prompt_text)], "test")
                yield sdk.ResultMessage(
                    subtype="success",
                    duration_ms=1,
                    duration_api_ms=1,
                    is_error=False,
                    num_turns=1,
                    session_id="s",
                )
                return
            yield sdk.AssistantMessage(
                [sdk.ToolUseBlock("a", "mcp__ara__run", {"n": 1})], "test"
            )
            await failed.wait()
            raise RuntimeError("backend prompt failed")

    def _make_client(**kwargs):
        client = Backend(**kwargs)
        callbacks.append(client)
        return client

    monkeypatch.setattr(claude_session, "ClaudeSDKClient", _make_client)
    return model.ClaudeModel(
        "test",
        provider=_provider("claude"),
        profile=ModelProfile(supports_tools=True, supports_thinking=True),
    )


def _mock_acp_backend(
    monkeypatch,
    events,
    callbacks,
    *,
    block_start=False,
    complete_prompt=False,
    cancel_gate=None,
):
    started, closed, prompt, reply, failed = events
    schema = pytest.importorskip("acp").schema
    from ara.providers.google_ai import model

    class Backend:
        def __init__(self):
            self.cancelled = False

        async def initialize(self, **kwargs):
            started.set()
            if block_start:
                await asyncio.Future()

        async def new_session(self, **kwargs):
            return SimpleNamespace(session_id="session", config_options=[SimpleNamespace(id="thought_level")])

        async def set_config_option(self, *, config_id, session_id, value):
            self.efforts = [*getattr(self, "efforts", []), value]

        async def cancel(self, *, session_id):
            self.cancelled = True

        async def prompt(self, **kwargs):
            prompt.set()
            try:
                await reply.wait()
            except asyncio.CancelledError:
                if cancel_gate is not None:
                    entered, release = cancel_gate
                    entered.set()
                    await release.wait()
                raise
            if complete_prompt:
                await callbacks[-1].session_update(
                    "session", schema.AgentMessageChunk(content=kwargs["prompt"][-1]),
                )
                return SimpleNamespace(usage=None)
            await callbacks[-1].session_update(
                "session",
                schema.ToolCallStart(
                    toolCallId="a", title="run", rawInput={"n": 1, "toolSummary": "synthetic"}
                ),
            )
            await failed.wait()
            raise RuntimeError("backend prompt failed")

    @asynccontextmanager
    async def spawn(client, *args, **kwargs):
        callbacks.append(client)
        try:
            yield Backend(), None
        finally:
            closed.set()

    monkeypatch.setattr(model.acp, "spawn_agent_process", spawn)
    return model.GoogleAIModel(
        "test",
        provider=_provider("google-ai"),
        profile=ModelProfile(supports_tools=True, supports_thinking=True),
    )


def _mock_backend(
    monkeypatch,
    name,
    *,
    block_start=False,
    complete_prompt=False,
    cancel_gate=None,
    http_error_status: int | None = None,
):
    """Replace the subprocess transport while keeping the real session, queue and bridge."""
    events = tuple(asyncio.Event() for _ in range(5))
    callbacks = []
    if name == "claude":
        instance = _mock_claude_backend(
            monkeypatch,
            events,
            callbacks,
            block_start=block_start,
            complete_prompt=complete_prompt,
            cancel_gate=cancel_gate,
            http_error_status=http_error_status,
        )
    else:
        instance = _mock_acp_backend(
            monkeypatch,
            events,
            callbacks,
            block_start=block_start,
            complete_prompt=complete_prompt,
            cancel_gate=cancel_gate,
        )
    return instance, *events, callbacks


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_failed_provider_prompt_drops_buffered_result_and_reconnects(monkeypatch, name):
    model, _, closed, _, reply, failed, callbacks = _mock_backend(monkeypatch, name)
    session = model._session
    messages = [ModelRequest(parts=[UserPromptPart("first")])]
    kwargs = {"model_settings": None, "model_request_parameters": PARAMETERS}

    async with asyncio.timeout(5):
        try:
            reply.set()
            result = await model.request(messages, **kwargs)
            assert result.parts[0].tool_call_id == "a"
            assert result.parts[0].args_as_dict() == {"n": 1}
            messages.extend([result, ModelRequest(parts=[ToolReturnPart("run", "old result", "a")])])
            await session.start_or_resume_step(messages=messages, **kwargs)
            failed.set()
            assert isinstance(await session.next_event(), RuntimeError)
            assert session.bridge._turn is None
            old_headers = session.bridge.headers
            messages.append(ModelRequest(parts=[UserPromptPart("next")]))
            await session.start_or_resume_step(messages=messages, **kwargs)
            assert closed.is_set()
            assert old_headers != session.bridge.headers
            if name == "google-ai" and callbacks:
                # A callback from the detached connection reuses the same ACP session ID.
                from acp import schema

                await callbacks[0].session_update(
                    "session", schema.ToolCallStart(toolCallId="stale", title="run", rawInput={})
                )
                assert session._queue.empty()
        finally:
            await session.reset()


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_cancelled_provider_connect_cleans_up_bridge_and_connection(monkeypatch, name):
    model, started, closed, *_ = _mock_backend(monkeypatch, name, block_start=True)
    session = model._session
    kwargs = {"messages": [], "instructions": "", "model_request_parameters": PARAMETERS}
    if name == "claude":
        kwargs["model_settings"] = None
    async with asyncio.timeout(5):
        starting = asyncio.create_task(session.ensure_connected(**kwargs))
        await started.wait()
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
    assert closed.is_set()
    assert session.bridge._serve_task is None
    assert session.bridge._socket is None


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_abandoned_stream_resets_running_provider(monkeypatch, name):
    model, _, closed, prompt, *_ = _mock_backend(monkeypatch, name)
    async with asyncio.timeout(5):
        async with model.request_stream(
            [ModelRequest(parts=[UserPromptPart("first")])], None, PARAMETERS
        ):
            await prompt.wait()
    assert closed.is_set()
    assert model._session.bridge._serve_task is None


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_bridged_reset_propagates_caller_cancellation_after_cleanup(monkeypatch, name):
    pending, release = asyncio.Event(), asyncio.Event()
    model, _, closed, prompt, *_ = _mock_backend(monkeypatch, name, cancel_gate=(pending, release))
    session = model._session
    async with asyncio.timeout(5):
        await session.start_or_resume_step(
            messages=[ModelRequest(parts=[UserPromptPart("first")])],
            model_settings=None,
            model_request_parameters=PARAMETERS,
        )
        await prompt.wait()
        reset = asyncio.create_task(session.reset())
        await pending.wait()
        reset.cancel()
        await asyncio.sleep(0)
        assert not closed.is_set()
        reset.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await reset
    assert closed.is_set()
    assert session.bridge._serve_task is None
    assert not session.prompt_pending
    assert session._queue.empty()


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_bridged_model_serializes_concurrent_conversation_streams(monkeypatch, name):
    model, _, _, prompt, reply, _, callbacks = _mock_backend(monkeypatch, name, complete_prompt=True)
    second_entered = asyncio.Event()

    async def run(text, entered=None):
        if entered is not None:
            entered.set()
        request = ModelRequest(parts=[UserPromptPart(text)], conversation_id=text, run_id=text)
        return await model.request([request], None, PARAMETERS)

    async with asyncio.timeout(5):
        try:
            first = asyncio.create_task(run("first"))
            await prompt.wait()
            second = asyncio.create_task(run("second", second_entered))
            await second_entered.wait()
            assert len(callbacks) == 1
            reply.set()
            first_result, second_result = await asyncio.gather(first, second)
            assert "first" in first_result.parts[0].content
            assert "second" in second_result.parts[0].content
            assert len(callbacks) == 2
        finally:
            await model.__aexit__()


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_bridged_model_keeps_suspended_tool_call_with_its_run(monkeypatch, name):
    model, _, closed, _, reply, _, callbacks = _mock_backend(monkeypatch, name)
    first = ModelRequest(parts=[UserPromptPart("first")], conversation_id="first", run_id="first")
    second = ModelRequest(parts=[UserPromptPart("second")], conversation_id="second", run_id="second")
    async with asyncio.timeout(5):
        try:
            reply.set()
            response = await model.request([first], None, PARAMETERS)
            assert response.parts[0].tool_call_id == "a"
            competing = asyncio.create_task(model.request([second], None, PARAMETERS))
            with pytest.raises(UserError, match="waiting for tools from another run"):
                await competing
            assert len(callbacks) == 1 and not closed.is_set()
            assert model._session.prompt_pending
        finally:
            await model.__aexit__()


async def test_claude_eof_publishes_error_instead_of_leaving_the_stream_waiting():
    pytest.importorskip("claude_agent_sdk")
    from ara.providers.claude.session import ClaudeSession

    class Backend:
        async def receive_response(self):
            for item in ():
                yield item

    session = ClaudeSession(model_name="test", provider=_provider("claude"))
    session._client = Backend()
    session._turn_in_progress = True
    session.bridge.begin_turn()
    async with asyncio.timeout(1):
        await session._pump_response()
        error = await session.next_event()
    assert isinstance(error, RuntimeError)
    assert "before a result message" in str(error)
    assert session.bridge._turn is None


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_bridged_stream_cancel_interrupts_and_resets_cleanly(monkeypatch, name):
    model, _, closed, prompt, *_ = _mock_backend(monkeypatch, name)
    session = model._session
    async with asyncio.timeout(5):
        async with model.request_stream(
            [ModelRequest(parts=[UserPromptPart("first")])], None, PARAMETERS
        ) as stream:
            await prompt.wait()
            backend = session._client if name == "claude" else session._conn

            async def _consume():
                return [event async for event in stream]

            consumer = asyncio.create_task(_consume())
            await asyncio.sleep(0)
            await stream.cancel()
            events = await consumer
            assert events == []
            assert stream.cancelled
            assert not getattr(stream, "_step_complete", False)
            if name == "claude":
                assert backend.interrupted
            else:
                assert backend.cancelled
    assert closed.is_set()
    assert session.bridge._serve_task is None


async def test_claude_http_error_status_and_bridged_model_guards(monkeypatch):
    model, _, _, _, reply, *_ = _mock_backend(monkeypatch, "claude", http_error_status=429)
    reply.set()
    with override_allow_model_requests(False), pytest.raises(RuntimeError, match="ALLOW_MODEL_REQUESTS"):
        await model.request([ModelRequest(parts=[UserPromptPart("hi")])], None, PARAMETERS)
    assert model.unsupported_native_tool_settings(WebSearchTool(allowed_domains=["example.com"])) == {
        "allowed_domains"
    }
    try:
        with pytest.raises(ModelHTTPError) as exc_info:
            await model.request([ModelRequest(parts=[UserPromptPart("hi")])], None, PARAMETERS)
        assert exc_info.value.status_code == 429
    finally:
        await model.__aexit__()


@pytest.mark.parametrize("name", ["claude", "google-ai"])
async def test_effort_change_preserves_suspended_tool_call(monkeypatch, name):
    model, _, closed, _, reply, *_ = _mock_backend(monkeypatch, name)
    session = model._session
    messages = [ModelRequest(parts=[UserPromptPart("first")])]
    async with asyncio.timeout(5):
        try:
            reply.set()
            result = await model.request(messages, {"thinking": "high"}, PARAMETERS)
            assert result.parts[0].tool_call_id == "a"
            if name == "claude":
                assert session._active_effort == "high"
            else:
                assert session._conn.efforts == ["high"]
            messages.extend([result, ModelRequest(parts=[ToolReturnPart("run", "returned", "a")])])
            async with _client(session.bridge) as client:
                waiting = asyncio.Event()
                original = session.bridge._await_tool_result

                async def observed(tool, arguments):
                    waiting.set()
                    return await original(tool, arguments)

                monkeypatch.setattr(session.bridge, "_await_tool_result", observed)
                task = asyncio.create_task(client.call_tool("run", {"n": 1}))
                await waiting.wait()
                async with model.request_stream(messages, {"thinking": "low"}, PARAMETERS):
                    assert not closed.is_set()
                    assert (await task).content[0].text == "returned"
                    if name == "google-ai":
                        assert session._conn.efforts == ["high"]
        finally:
            await session.reset()
