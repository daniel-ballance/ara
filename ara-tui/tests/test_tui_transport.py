"""Offline tests for InProcessAGUITransport and HttpAGUITransport."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from ag_ui.core import (
    CustomEvent,
    Interrupt,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunFinishedSuccessOutcome,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from ara.tui.models import InterruptDecision
from ara.tui.state import ASK_USER_EVENT_NAME, TranscriptState
from ara.tui.transport import HttpAGUITransport, InProcessAGUITransport


def test_inprocess_streaming_and_interrupt_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")

    agent: Agent[None, str] = Agent()

    @agent.tool_plain(requires_approval=True)
    def dangerous_op(target: str) -> str:
        return f"executed:{target}"

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        has_result = any(
            getattr(part, "part_kind", None) == "tool-return"
            for msg in messages
            for part in msg.parts
        )
        if has_result:
            yield "Done! "
            yield "Tool succeeded."
            return
        yield {0: DeltaToolCall(name="dangerous_op", json_args='{"target":"prod"}', tool_call_id="tc-danger")}

    model = FunctionModel(stream_function=stream_fn)
    transport = InProcessAGUITransport(
        agent,
        model=model,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    state = TranscriptState()

    async def _run() -> None:
        async for ev in transport.stream_run("Please run it"):
            state.apply(ev)

        assert len(state.pending_interrupts) == 1
        intr = state.pending_interrupts[0]
        assert intr.tool_call_id == "tc-danger"

        state.clear_pending_interrupts()
        async for ev in transport.stream_run(
            None,
            resume=[InterruptDecision(interrupt_id=intr.id, approved=True)],
        ):
            state.apply(ev)

        assert state.is_running is False
        assert state.last_assistant_text == "Done! Tool succeeded."
        await transport.aclose()

    asyncio.run(_run())


def test_inprocess_ask_user_custom_event_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    agent: Agent[None, str] = Agent()

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        for msg in messages:
            for part in msg.parts:
                if getattr(part, "part_kind", None) == "tool-return":
                    yield f"User picked: {part.content}"
                    return
        payload = json.dumps(
            {
                "questions": [
                    {
                        "header": "Mode",
                        "question": "Which mode?",
                        "options": [
                            {"label": "Fast", "description": "Quick run"},
                            {"label": "Thorough", "description": "Deep run"},
                        ],
                    }
                ]
            }
        )
        yield {0: DeltaToolCall(name="ask_user_question", json_args=payload, tool_call_id="tc-ask")}

    model = FunctionModel(stream_function=stream_fn)
    transport = InProcessAGUITransport(
        agent,
        model=model,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=True,
    )
    state = TranscriptState()

    async def _run() -> None:
        saw_ask = False
        async for ev in transport.stream_run("Ask me"):
            state.apply(ev)
            if isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME:
                saw_ask = True
                assert state.pending_ask_user is not None
                transport.answer_ask_user(
                    state.pending_ask_user.request_id,
                    {"Mode": ["Fast"]},
                )
        assert saw_ask is True
        assert state.last_assistant_text is not None
        assert "Fast" in state.last_assistant_text
        await transport.aclose()

    asyncio.run(_run())


def test_http_agui_transport_sse_stream_and_resume() -> None:
    captured_bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        if body.get("resume"):
            # Verify the stateless HTTP client replayed the pending assistant tool call in `messages`.
            tool_calls = [
                tc
                for msg in body["messages"]
                if msg.get("role") == "assistant"
                for tc in (msg.get("toolCalls") or [])
            ]
            assert any(tc["id"] == "tc1" and tc["function"]["name"] == "shell" for tc in tool_calls)
            events = [
                RunStartedEvent(thread_id=body["threadId"], run_id=body["runId"]),
                ToolCallResultEvent(message_id="tr1", tool_call_id="tc1", content="ok", role="tool"),
                TextMessageStartEvent(message_id="m2", role="assistant"),
                TextMessageContentEvent(message_id="m2", delta="Resumed ok"),
                TextMessageEndEvent(message_id="m2"),
                RunFinishedEvent(
                    thread_id=body["threadId"],
                    run_id=body["runId"],
                    outcome=RunFinishedSuccessOutcome(),
                ),
            ]
        else:
            events = [
                RunStartedEvent(thread_id=body["threadId"], run_id=body["runId"]),
                TextMessageStartEvent(message_id="m1", role="assistant"),
                TextMessageContentEvent(message_id="m1", delta="Hi from remote"),
                TextMessageEndEvent(message_id="m1"),
                ToolCallStartEvent(tool_call_id="tc1", tool_call_name="shell", parent_message_id="m1"),
                ToolCallArgsEvent(tool_call_id="tc1", delta='{"command":"ls"}'),
                ToolCallEndEvent(tool_call_id="tc1"),
                RunFinishedEvent(
                    thread_id=body["threadId"],
                    run_id=body["runId"],
                    outcome=RunFinishedInterruptOutcome(
                        interrupts=[
                            Interrupt(
                                id="int-tc1",
                                reason="tool_call",
                                tool_call_id="tc1",
                                message="Approve?",
                            )
                        ]
                    ),
                ),
            ]
        sse = "".join(
            f"data: {ev.model_dump_json(by_alias=True, exclude_none=True)}\n\n"
            for ev in events
        )
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode())

    async def _run() -> None:
        client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        transport = HttpAGUITransport("http://agui.local/run", client=client)
        state = TranscriptState()

        async for ev in transport.stream_run("Hello remote"):
            state.apply(ev)
        assert state.last_assistant_text == "Hi from remote"

        async for ev in transport.stream_run(
            None,
            resume=[InterruptDecision(interrupt_id="approval:tc1", approved=True)],
        ):
            state.apply(ev)
        assert state.last_assistant_text == "Resumed ok"
        assert len(captured_bodies) == 2
        assert captured_bodies[1]["resume"][0]["interruptId"] == "approval:tc1"
        assert captured_bodies[1]["resume"][0]["payload"]["approved"] is True
        await client.aclose()

    asyncio.run(_run())
