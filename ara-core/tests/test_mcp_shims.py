"""Ara client/host bridges over the pure `ara-mcp` Workbench server.

Covers `MCPToolset` + `CodeMode` integration and the `ara._shims.mcp` adapters (SEP-3415 task
events, `ctx.elicit()` -> `AskUser`, MCP skills and resources/prompts capabilities).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from fastmcp import Client
from fastmcp.skills.client import SkillsClientExtension
from fastmcp_events import EventsClientExtension
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.capabilities import IncludeToolReturnSchemas
from pydantic_ai.in_flight import InFlightRegistry
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai_harness import CodeMode
from pydantic_ai_harness.ask_user import AskUserAnswer, AskUserRequest, AskUserResponse

from ara._shims.mcp import (
    MCPEventSubscriber,
    MCPResourcesAndPromptsCapability,
    MCPSkillsCapability,
    MCPTaskEventBridge,
    make_ask_user_elicitation_handler,
)
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


def _fresh_server():
    return build_workbench_server(WorkbenchSettings(database=":memory:"))


def _single_tool_call_model(tool_name: str, args: dict[str, Any]) -> FunctionModel:
    """Deterministic streaming + non-streaming `FunctionModel` invoking `tool_name(args)` once."""

    def _fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=args)])
        last_part = messages[-1].parts[-1]
        content = getattr(last_part, "content", last_part)
        return ModelResponse(
            parts=[TextPart(content=content if isinstance(content, str) else json.dumps(content))]
        )

    async def _stream_fn(messages: list[ModelMessage], _info: AgentInfo):
        if len(messages) == 1:
            yield DeltaToolCalls({0: DeltaToolCall(name=tool_name, json_args=json.dumps(args))})
            return
        last_part = messages[-1].parts[-1]
        content = getattr(last_part, "content", last_part)
        yield content if isinstance(content, str) else json.dumps(content)

    return FunctionModel(_fn, stream_function=_stream_fn)


def test_workbench_integrates_with_pydantic_ai_codemode_and_return_schemas() -> None:
    """Verify `MCPToolset(mcp)` feeds `output_schema` and `readOnlyHint` into `CodeMode`."""

    async def _run() -> None:
        mcp = _fresh_server()
        toolset = MCPToolset(mcp, id="workbench", max_retries=1, include_return_schema=True)

        async with toolset:
            tools = await toolset.get_tools(ctx=None)  # type: ignore[arg-type]
            list_def = tools["list_notes"].tool_def
            assert list_def.return_schema is not None
            assert list_def.metadata is not None
            assert list_def.metadata["annotations"]["readOnlyHint"] is True

        # Execute Workbench tools through `CodeMode` inside `run_code`.
        code = (
            "await upsert_note(note_id='cm1', title='From CodeMode', body='Typed!', tags=['py'])\n"
            "res = await list_notes(tag='py')\n"
            "res['items'][0]['title']"
        )
        agent = Agent(
            _single_tool_call_model("run_code", {"code": code}),
            toolsets=[MCPToolset(mcp, id="workbench")],
            capabilities=[
                CodeMode(tools="all", eager=True, speculate="declared"),
                IncludeToolReturnSchemas(),
            ],
        )
        async with agent:
            result = await agent.run("Create and read back a note via run_code.")
        assert "From CodeMode" in result.output

    asyncio.run(_run())


@pytest.fixture
def mcp_work(monkeypatch):
    """Capture the real run's handles without keeping a second registry in production."""
    handles = []
    register = InFlightRegistry.register

    def record(registry, **kwargs):
        handle = register(registry, **kwargs)
        if handle.kind == "mcp_task":
            handles.append(handle)
        return handle

    monkeypatch.setattr(InFlightRegistry, "register", record)
    return handles


def test_shim_tasks_plus_events_zero_poll_wait_and_failure(mcp_work) -> None:
    """Verify `MCPTaskEventBridge(mode='wait')` resolves via SEP-3415 push with zero polling."""
    from ara.core.mcp_toolset import make_direct_run_ctx

    async def _run() -> None:
        mcp = _fresh_server()
        async with Client(mcp, extensions=[EventsClientExtension()]) as client, MCPEventSubscriber(
            client, event_name="job.completed", delivery="push"
        ) as subscriber:
            raw_toolset = MCPToolset(client, id="wb_wait")
            bridged = MCPTaskEventBridge(
                wrapped=raw_toolset,
                client=client,
                subscriber=subscriber,
                task_tools=frozenset({"run_job"}),
                mode="wait",
            )

            async with bridged:
                tools = await bridged.get_tools(make_direct_run_ctx())
                hints = tools["run_job"].tool_def.annotations
                assert hints.long_running is True
                assert hints.read_only is False and hints.destructive is False
                assert tools["list_notes"].tool_def.annotations.long_running is None

            # Happy path: task completes and push event resolves `wait_for_external_event`.
            agent = Agent(
                _single_tool_call_model(
                    "run_job",
                    {
                        "name": "index-repo",
                        "steps": 2,
                        "step_delay_seconds": 0.01,
                        "job_id": "wait-ok-1",
                    },
                ),
                toolsets=[bridged],
            )
            async with agent:
                res = await agent.run("Run index-repo job")
            payload = json.loads(res.output)
            assert payload["job_id"] == "wait-ok-1"
            assert payload["status"] == "completed"
            assert payload["steps_completed"] == 2
            assert bridged.pending_tasks == []

            # Failure path: simulated failure emits terminal `status='failed'` push event.
            fail_agent = Agent(
                _single_tool_call_model(
                    "run_job",
                    {
                        "name": "flaky-build",
                        "steps": 3,
                        "step_delay_seconds": 0.01,
                        "job_id": "wait-fail-1",
                        "fail_at_step": 2,
                    },
                ),
                toolsets=[bridged],
            )
            async with fail_agent:
                fail_res = await fail_agent.run("Run flaky build")
            fail_payload = json.loads(fail_res.output)
            assert fail_payload["job_id"] == "wait-fail-1"
            assert fail_payload["status"] == "failed"
            assert fail_payload["steps_completed"] == 1
            assert [(work.on_end, work.state) for work in mcp_work] == [
                ("cancel", "succeeded"), ("cancel", "failed"),
            ]
            assert not bridged.pending_tasks

    asyncio.run(_run())


def test_shim_tasks_plus_events_fire_and_wake(mcp_work) -> None:
    """Verify `MCPTaskEventBridge(mode='fire_and_wake')` returns immediately & wakes via push."""

    async def _run() -> None:
        mcp = _fresh_server()
        woken: list[dict[str, Any]] = []
        wake_signal = asyncio.Event()

        def _on_wake(occ: Any) -> None:
            woken.append(dict(occ.data))
            wake_signal.set()

        async with Client(mcp, extensions=[EventsClientExtension()]) as client, MCPEventSubscriber(
            client, event_name="job.completed", delivery="push"
        ) as subscriber:
            bridged = MCPTaskEventBridge(
                wrapped=MCPToolset(client, id="wb_fire"),
                client=client,
                subscriber=subscriber,
                task_tools=frozenset({"run_job"}),
                mode="fire_and_wake",
                on_wake=_on_wake,
            )

            agent = Agent(
                _single_tool_call_model(
                    "run_job",
                    {
                        "name": "nightly-audit",
                        "steps": 3,
                        "step_delay_seconds": 0.03,
                        "job_id": "fire-1",
                    },
                ),
                toolsets=[bridged],
            )
            async with agent:
                res = await agent.run("Start nightly-audit asynchronously")

            handle = json.loads(res.output)
            assert handle["submitted"] is True
            assert handle["mode"] == "fire_and_wake"
            assert handle["correlation_id"] == "fire-1"
            assert handle["status"] == "running"

            # Wait for the push wakeup callback (no polling!).
            await asyncio.wait_for(wake_signal.wait(), timeout=5.0)
            assert len(woken) == 1
            assert woken[0]["job_id"] == "fire-1"
            assert woken[0]["status"] == "completed"
            work, = mcp_work
            assert (work.on_end, work.state) == ("detach", "succeeded")
            assert bridged.pending_tasks == []

    asyncio.run(_run())


def test_shim_elicitation_bridges_to_ask_user_accept_and_decline() -> None:
    """Verify `make_ask_user_elicitation_handler` bridges `ctx.elicit()` <-> `AskUser`."""

    async def _run() -> None:
        mcp = _fresh_server()
        seen_questions: list[str] = []

        def _make_answerer(choice: str, *, cancelled: bool = False):
            def _answer(req: AskUserRequest) -> AskUserResponse:
                seen_questions.extend(q.question for q in req.questions)
                if cancelled:
                    return AskUserResponse(cancelled=True)
                return AskUserResponse(
                    answers=tuple(
                        AskUserAnswer(header=q.header, selected=(choice,)) for q in req.questions
                    )
                )

            return _answer

        # 1. User declines ("No") -> note survives.
        async with Client(
            mcp,
            elicitation_handler=make_ask_user_elicitation_handler(_make_answerer("No")),
            mode="legacy",
        ) as client:
            await client.call_tool(
                "upsert_note", {"note_id": "keep-me", "title": "Keep", "body": "Safe"}
            )
            declined = await client.call_tool("delete_note", {"note_id": "keep-me"})
            assert declined.structured_content is not None
            assert declined.structured_content["deleted"] is False
            still_there = await client.call_tool("get_note", {"note_id": "keep-me"})
            assert still_there.structured_content is not None
            assert still_there.structured_content["id"] == "keep-me"

        # 2. User cancels -> note survives.
        async with Client(
            mcp,
            elicitation_handler=make_ask_user_elicitation_handler(
                _make_answerer("Yes", cancelled=True)
            ),
            mode="legacy",
        ) as client:
            await client.call_tool(
                "upsert_note", {"note_id": "cancel-me", "title": "Cancel", "body": "Safe"}
            )
            cancelled = await client.call_tool("delete_note", {"note_id": "cancel-me"})
            assert cancelled.structured_content is not None
            assert cancelled.structured_content["deleted"] is False

        # 3. User accepts ("Yes") -> note is deleted.
        async with Client(
            mcp,
            elicitation_handler=make_ask_user_elicitation_handler(_make_answerer("Yes")),
            mode="legacy",
        ) as client:
            await client.call_tool(
                "upsert_note", {"note_id": "drop-me", "title": "Drop", "body": "Bye"}
            )
            accepted = await client.call_tool("delete_note", {"note_id": "drop-me"})
            assert accepted.structured_content is not None
            assert accepted.structured_content["deleted"] is True

        assert any("drop-me" in q for q in seen_questions)

    asyncio.run(_run())


def test_shim_mcp_skills_and_resources_prompts_capabilities() -> None:
    """Verify `MCPSkillsCapability` and `MCPResourcesAndPromptsCapability` work inside `CodeMode`."""

    async def _run() -> None:
        mcp = _fresh_server()
        async with Client(mcp, extensions=[SkillsClientExtension()]) as client:
            await client.call_tool(
                "upsert_note", {"note_id": "r1", "title": "Roadmap", "body": "Ship MCP 2.0"}
            )

            skills_cap = MCPSkillsCapability(server_name="workbench", client=client)
            res_cap = MCPResourcesAndPromptsCapability(server_name="workbench", client=client)

            # Native annotations and Harness's speculation metadata must agree.
            for cap in (skills_cap, res_cap):
                toolset = cap.get_toolset()
                assert toolset.tools
                for tool in toolset.tools.values():
                    assert tool.annotations.read_only is True
                    assert tool.metadata["read_only"] is True

            # Drive all tools through `CodeMode` in a single turn.
            code = (
                "skills = await list_mcp_skills()\n"
                "sk = await load_mcp_skill(name='workbench-ops')\n"
                "ref = await load_mcp_skill(name='workbench-ops', file_path='references/patterns.md')\n"
                "cat = await list_mcp_resources()\n"
                "stats = await read_mcp_resource(uri='workbench://stats')\n"
                "note = await read_mcp_resource(uri='workbench://notes/r1')\n"
                "prompts = await list_mcp_prompts()\n"
                "rendered = await get_mcp_prompt(name='triage_notes')\n"
                "{"
                "'skill_names': [s['name'] for s in skills],"
                "'has_patterns': 'Event filtering' in ref['content'],"
                "'has_body': 'Ara Workbench Operations' in sk['content'],"
                "'resource_uris': [r['uri'] for r in cat['resources']],"
                "'has_stats': 'notes_count' in stats['content'],"
                "'has_note': 'Ship MCP 2.0' in note['content'],"
                "'prompt_names': [p['name'] for p in prompts],"
                "'rendered_has_roadmap': 'Roadmap' in rendered['messages'][0]['text']"
                "}"
            )
            agent = Agent(
                _single_tool_call_model("run_code", {"code": code}),
                capabilities=[
                    skills_cap,
                    res_cap,
                    CodeMode(tools="all", eager=True, speculate="declared"),
                    IncludeToolReturnSchemas(),
                ],
            )
            async with agent:
                result = await agent.run("Inspect skills, resources, and prompts.")

            summary = json.loads(result.output)
            assert summary["skill_names"] == ["workbench-ops"]
            assert summary["has_body"] is True
            assert summary["has_patterns"] is True
            assert "workbench://stats" in summary["resource_uris"]
            assert summary["has_stats"] is True
            assert summary["has_note"] is True
            assert summary["prompt_names"] == ["triage_notes"]
            assert summary["rendered_has_roadmap"] is True

    asyncio.run(_run())


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["wait", "fire_and_wake"])
async def test_mcp_run_end_and_late_push(monkeypatch, mcp_work, mode):
    from ara._shims.mcp import events

    submitted, cancelled = asyncio.Event(), asyncio.Event()
    wakes = []

    async def cancel():
        cancelled.set()

    async def submit(client, name, args):
        submitted.set()
        return SimpleNamespace(task_id="remote", cancel=cancel)

    monkeypatch.setattr(events, "call_tool_task", submit)
    async with Client(_fresh_server(), extensions=[EventsClientExtension()]) as client, MCPEventSubscriber(
        client, event_name="job.completed",
    ) as subscriber:
        bridge = MCPTaskEventBridge(
            wrapped=MCPToolset(client, id="test"), client=client, subscriber=subscriber,
            mode=mode, on_wake=wakes.append,
        )
        agent = Agent(
            _single_tool_call_model("run_job", {"name": "slow", "job_id": "gate"}), toolsets=[bridge],
        )
        async with asyncio.timeout(5), agent:
            runner = asyncio.create_task(agent.run("Start"))
            await submitted.wait()
            work, = mcp_work
            assert work.state == "running"
            if mode == "wait":
                runner.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await runner
                assert cancelled.is_set()
                assert work.state == "cancelled"
            else:
                await runner
                assert work.state == "running"
                assert not cancelled.is_set()

            event = SimpleNamespace(data={"job_id": "gate", "status": "completed"})
            await bridge._handle_event(event)
            await bridge._handle_event(event)
            assert wakes == ([event] if mode == "fire_and_wake" else [])
            assert work.state == ("succeeded" if mode == "fire_and_wake" else "cancelled")
            assert bridge.pending_tasks == []


@pytest.mark.anyio
async def test_direct_mcp_wait_ignores_foreign_events_and_cleans_up_on_timeout(monkeypatch):
    from pydantic_ai.external_events import ExternalEventError

    from ara._shims.mcp import events
    from ara.core.mcp_toolset import make_direct_run_ctx

    cancelled = asyncio.Event()

    async def cancel():
        cancelled.set()

    async def submit(client, name, args):
        if args["job_id"] == "immediate":
            await bridge._handle_event(SimpleNamespace(data={"job_id": "immediate", "status": "completed"}))
        return SimpleNamespace(task_id="remote", cancel=cancel)

    monkeypatch.setattr(events, "call_tool_task", submit)
    async with Client(_fresh_server(), extensions=[EventsClientExtension()]) as client, MCPEventSubscriber(
        client, event_name="job.completed",
    ) as subscriber:
        bridge = MCPTaskEventBridge(wrapped=MCPToolset(client), client=client, subscriber=subscriber)
        ctx = make_direct_run_ctx()
        async with bridge:
            tool = (await bridge.get_tools(ctx))["run_job"]
            result = await bridge.call_tool("run_job", {"job_id": "immediate"}, ctx, tool)
            assert result == {"job_id": "immediate", "status": "completed"}
            assert not bridge.pending_tasks and not cancelled.is_set()
            # Stale completions must never resolve a later wait using the same correlation ID.
            await bridge._handle_event(SimpleNamespace(data={"job_id": "stale", "status": "completed"}))
            bridge.wait_timeout = 0.02
            with pytest.raises(ExternalEventError, match="No resolution"):
                await bridge.call_tool("run_job", {"job_id": "stale"}, ctx, tool)
            assert cancelled.is_set()
            assert not bridge.pending_tasks
