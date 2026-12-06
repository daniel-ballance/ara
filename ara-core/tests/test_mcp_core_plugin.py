"""End-to-end offline tests for `AraMCPPlugin` (MCP 2.0 Core Plugin in `ara-core`)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import BaseEvent, CustomEvent
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from ara.core.mcp_plugin import (
    AraMCPPlugin,
    MCPServerConfig,
    has_untrusted_project_mcp,
    load_mcp_server_configs,
    trust_project_mcp,
)
from ara.core.plugins import PluginRegistry
from ara.core.session import ASK_USER_EVENT_NAME, AraRuntime
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


def _single_tool_model(tool_name: str, args: dict[str, Any]) -> FunctionModel:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        if len(messages) == 1:
            yield DeltaToolCalls({0: DeltaToolCall(name=tool_name, json_args=json.dumps(args))})
            return
        last_part = messages[-1].parts[-1]
        content = getattr(last_part, "content", last_part)
        yield content if isinstance(content, str) else json.dumps(content)

    def _sync(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=args)])
        last_part = messages[-1].parts[-1]
        content = getattr(last_part, "content", last_part)
        return ModelResponse(
            parts=[TextPart(content if isinstance(content, str) else json.dumps(content))]
        )

    return FunctionModel(_sync, stream_function=_stream)


def test_load_mcp_server_configs_layers_user_and_project_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "global_srv": {"url": "http://127.0.0.1:9000/mcp"},
                    "drop_me": {"command": "echo"},
                }
            }
        ),
        encoding="utf-8",
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "drop_me": {"disabled": True},
                    "workbench": {
                        "command": "uv",
                        "args": ["run", "ara-mcp-workbench"],
                        "events": ["job.completed"],
                        "task_tools": ["run_job"],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.delenv("ARA_TRUST_PROJECT_MCP", raising=False)

    # Untrusted project `.mcp.json` is gated off by default (user mcp.json still loads).
    assert has_untrusted_project_mcp(proj) is True
    untrusted_configs = load_mcp_server_configs(proj)
    assert {c.name for c in untrusted_configs} == {"global_srv", "drop_me"}

    # Approving the workspace persists trust and layers project `.mcp.json` over user config.
    trust_project_mcp(proj)
    assert has_untrusted_project_mcp(proj) is False
    configs = load_mcp_server_configs(proj)
    by_name = {c.name: c for c in configs}
    assert set(by_name) == {"global_srv", "workbench"}
    assert by_name["workbench"].events == ["job.completed"]
    assert by_name["workbench"].task_tools == ["run_job"]


def test_mcp_core_plugin_fire_and_wake_a2ui_commands_and_elicitation(tmp_path: Path) -> None:
    """Exercise `AraMCPPlugin` end-to-end with in-memory `ara-mcp-workbench`."""

    async def _run() -> None:
        workbench = build_workbench_server(WorkbenchSettings(database=":memory:"))
        plugin = AraMCPPlugin(
            [
                MCPServerConfig(
                    name="workbench",
                    server=workbench,
                    events=["job.completed"],
                    task_tools=["run_job"],
                    task_mode="fire_and_wake",
                    auto_wake=True,
                )
            ]
        )

        agent = Agent(
            _single_tool_model(
                "run_job",
                {
                    "name": "index-codebase",
                    "steps": 2,
                    "step_delay_seconds": 0.02,
                    "job_id": "core-job-1",
                },
            ),
            name="ara",
        )
        runtime = AraRuntime(
            agent,
            workspace_dir=tmp_path,
            plugins=PluginRegistry(builtins=[plugin], load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=True,
        )

        bg_events: list[BaseEvent] = []
        wakeups: list[str] = []
        wake_signal = asyncio.Event()

        runtime.add_event_listener(lambda ev: bg_events.append(ev))

        def _on_wake(prompt: str) -> None:
            wakeups.append(prompt)
            wake_signal.set()

        runtime.add_wakeup_listener(_on_wake)

        try:
            turn_events: list[BaseEvent] = []
            async for ev in runtime.stream_run("Start index-codebase job"):
                turn_events.append(ev)

            # Initial live Canvas A2UI v1.0 progress tile emitted when fire-and-wake task starts
            from ag_ui.core import CustomEvent
            from ara.core import CANVAS_COMMIT_EVENT_NAME

            all_commits = [
                ev.value
                for ev in (*turn_events, *bg_events)
                if isinstance(ev, CustomEvent) and ev.name == CANVAS_COMMIT_EVENT_NAME
            ]
            assert any(
                c.get("surface", {}).get("surfaceId") == "mcp:task-workbench-core-job-1"
                and c.get("surface", {}).get("placement") == "canvas"
                for c in all_commits
            )

            # SEP-3415 push completion arrives automatically -> updates Canvas tile in place & wakes runtime
            await asyncio.wait_for(wake_signal.wait(), timeout=5.0)
            assert len(wakeups) == 1
            assert "core-job-1" in wakeups[0]
            assert "completed" in wakeups[0]

            completed_cards = [
                ev.value
                for ev in bg_events
                if isinstance(ev, CustomEvent)
                and ev.name == CANVAS_COMMIT_EVENT_NAME
                and ev.value.get("surface", {}).get("surfaceId") == "mcp:task-workbench-core-job-1"
                and "completed" in str(ev.value.get("surface", {}).get("payload", {}).get("title", ""))
            ]
            assert completed_cards, "Expected updated Canvas tile on push completion"

            # `/mcp` command emits a live Canvas status table (`revealHint="user"`)
            cmd_events = [ev async for ev in runtime.execute_command("/mcp")]
            assert any(
                isinstance(ev, CustomEvent)
                and ev.name == CANVAS_COMMIT_EVENT_NAME
                and ev.value.get("surface", {}).get("surfaceId") == "mcp:status"
                and ev.value.get("surface", {}).get("placement") == "canvas"
                and ev.value.get("revealHint") == "user"
                for ev in cmd_events
            )
        finally:
            await runtime.aclose()

    asyncio.run(_run())


def test_mcp_core_plugin_elicitation_routes_to_runtime_ask_user(tmp_path: Path) -> None:
    """Verify `ctx.elicit()` on an MCP server triggers `AraRuntime` AskUser flow."""

    async def _run() -> None:
        workbench = build_workbench_server(WorkbenchSettings(database=":memory:"))
        plugin = AraMCPPlugin(
            [
                MCPServerConfig(
                    name="workbench",
                    server=workbench,
                    enable_elicitation=True,
                    legacy_mode=True,
                )
            ]
        )

        # First seed a note, then delete it without confirm=True so workbench calls ctx.elicit().
        turn = {"n": 0}

        async def _stream(messages: list[ModelMessage], _info: AgentInfo):
            turn["n"] += 1
            if turn["n"] == 1:
                yield DeltaToolCalls(
                    {
                        0: DeltaToolCall(
                            name="upsert_note",
                            json_args='{"note_id":"elicit-1","title":"Temp","body":"Delete me"}',
                        )
                    }
                )
            elif turn["n"] == 2:
                yield DeltaToolCalls(
                    {0: DeltaToolCall(name="delete_note", json_args='{"note_id":"elicit-1"}')}
                )
            else:
                last_part = messages[-1].parts[-1]
                yield str(getattr(last_part, "content", last_part))

        agent = Agent(FunctionModel(stream_function=_stream), name="ara")
        runtime = AraRuntime(
            agent,
            workspace_dir=tmp_path,
            plugins=PluginRegistry(builtins=[plugin], load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=True,
        )

        saw_ask_user = False
        collected: list[BaseEvent] = []
        try:
            async for ev in runtime.stream_run("Create and delete note"):
                collected.append(ev)
                if isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME:
                    saw_ask_user = True
                    assert ev.value["threadId"] == runtime.thread_id
                    req_id = ev.value["request_id"]
                    header = ev.value["questions"][0]["header"]
                    runtime.answer_ask_user(req_id, {header: ["Yes"]})
        finally:
            await runtime.aclose()

        assert saw_ask_user is True
        assert [ev.value["threadId"] for ev in collected
                if isinstance(ev, CustomEvent) and ev.name == "ara.ask_user_resolved"] == [runtime.thread_id]
        text_out = "".join(
            getattr(ev, "delta", "") for ev in collected if hasattr(ev, "delta")
        )
        assert '"deleted": true' in text_out or "deleted" in text_out

    asyncio.run(_run())


def test_mcp_core_plugin_isolates_broken_server_and_prefixes_multi_server_tools(
    tmp_path: Path,
) -> None:
    """Verify one broken server never bricks turns and two servers don't collide on tool names."""

    async def _run() -> None:
        # 1. Broken server fails softly and sets error chip without crashing the run.
        broken_plugin = AraMCPPlugin(
            [MCPServerConfig(name="broken", command="/nonexistent/binary/ara-test")]
        )
        seen_tools: list[list[str]] = []

        async def _stream_ok(_msgs: list[ModelMessage], info: AgentInfo):
            seen_tools.append(sorted(t.name for t in info.function_tools))
            yield "still works"

        rt_broken = AraRuntime(
            Agent(FunctionModel(stream_function=_stream_ok), name="ara"),
            workspace_dir=tmp_path,
            plugins=PluginRegistry(builtins=[broken_plugin], load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        try:
            events = [ev async for ev in rt_broken.stream_run("hello")]
            text = "".join(getattr(ev, "delta", "") for ev in events if hasattr(ev, "delta"))
            assert text == "still works"
            assert any(c.tone == "error" for c in rt_broken.status_chips())
        finally:
            await rt_broken.aclose()

        # 2. Two workbench servers coexist cleanly with prefixed tools (including skills/resources).
        wb1 = build_workbench_server(WorkbenchSettings(database=":memory:"))
        wb2 = build_workbench_server(WorkbenchSettings(database=":memory:"))
        multi_plugin = AraMCPPlugin(
            [
                MCPServerConfig(name="wb1", server=wb1),
                MCPServerConfig(name="wb2", server=wb2),
            ]
        )
        seen_tools.clear()
        rt_multi = AraRuntime(
            Agent(FunctionModel(stream_function=_stream_ok), name="ara"),
            workspace_dir=tmp_path,
            plugins=PluginRegistry(builtins=[multi_plugin], load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        try:
            events = [ev async for ev in rt_multi.stream_run("list tools")]
            assert seen_tools
            tool_names = set(seen_tools[0])
            assert "wb1_list_notes" in tool_names
            assert "wb2_list_notes" in tool_names
            assert "wb1_list_mcp_skills" in tool_names
            assert "wb2_list_mcp_skills" in tool_names
        finally:
            await rt_multi.aclose()

    asyncio.run(_run())


@pytest.mark.anyio
async def test_mcp_connect_and_active_tool_span_annotations(tmp_path: Path) -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, shutdown_telemetry

    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=tmp_path / "ara.jsonl"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    workbench = build_workbench_server(WorkbenchSettings(database=":memory:"))
    runtime = AraRuntime(
        Agent(_single_tool_model("list_notes", {})), workspace_dir=tmp_path,
        enable_workspace=False, enable_a2ui=False, enable_permissions=False,
        mcp_servers=[MCPServerConfig(name="workbench", server=workbench)],
    )
    try:
        for _ in range(2):
            runtime.reset()
            async for event in runtime.stream_run("list notes"):
                assert event.type != "RUN_ERROR", event
        spans = exporter.get_finished_spans()
        connect, = [span for span in spans if span.name == "ara.mcp.connect"]
        assert connect.attributes["ara.mcp.transport"] == "in_process"
        tools = [span for span in spans if span.attributes.get("ara.mcp.task_mode") == "direct"]
        assert len(tools) == 2
        assert all(span.attributes["ara.mcp.transport"] == "in_process" for span in tools)
        assert not any(span.name == "ara.mcp.call" for span in spans)
    finally:
        await runtime.aclose()
        shutdown_telemetry()
