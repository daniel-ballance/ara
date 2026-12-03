"""End-to-end tests for `src/ara/agents/ara.yaml` and `_shims/main/` YAML adapters."""

from __future__ import annotations

import asyncio
import json
import re
import warnings
from pathlib import Path

import pytest
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from ara._shims.main._spec import AGENTS_DIR
from ara.main import load_agent


def test_ara_yaml_loads_all_capabilities_without_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        agent = load_agent(AGENTS_DIR / "ara.yaml")

    assert not caught, f"Unexpected warnings loading ara.yaml: {[str(w.message) for w in caught]}"
    assert agent.name == "ara"

    by_type = {
        (c.get_serialization_name() or type(c).__name__): c
        for c in agent._root_capability.capabilities
    }

    # Core & Harness capabilities
    assert "RequireVerification" in by_type
    assert "PruneToolResults" in by_type
    assert "CompactOnRequest" in by_type
    assert "Citations" in by_type
    assert "Instrumentation" not in by_type  # Owned centrally by `ara.telemetry`
    assert "IncludeToolReturnSchemas" in by_type
    assert "BackgroundTools" in by_type
    assert "DynamicWorkflow" in by_type

    # SubAgents + TaskControl + ~ expansion
    sub = by_type["SubAgents"]
    assert sub.task_control is not None
    assert sub.agent_folders and not any(str(f).startswith("~") for f in sub.agent_folders)

    # ArtifactScanner on Memory & Skills
    assert by_type["Memory"].scanner is not None
    assert by_type["Skills"].scanner is not None
    assert by_type["Skills"].read_files is True

    # Tuned Planning, FileSystem, RepoContext, CodeMode
    assert by_type["Planning"].enable_subtasks is True
    assert "Sqlite" in type(by_type["Planning"].store).__name__
    assert by_type["FileSystem"].max_image_side == 1024
    assert {"file_info", "create_directory"}.issubset(set(by_type["FileSystem"].tools))
    assert {"AGENTS.md", "CLAUDE.md"}.issubset(set(by_type["RepoContext"].filenames))
    assert by_type["CodeMode"].resource_limits == {
        "max_duration_seconds": 300,
        "max_memory": 1073741824,
        "max_suspensions": 2000,
    }

    # Resilience (Sonnet 5.5 medium), Safety, Deferred, Persistence
    assert by_type["ModelFallback"].models[0].model_name == "claude-sonnet-5-5"
    assert by_type["ModelFallback"].models[0].settings == {"thinking": "medium"}
    assert by_type["FileUnderstanding"].fallback_subagent_model.model_name == "claude-sonnet-5-5"
    assert by_type["FileUnderstanding"].fallback_subagent_model.settings == {"thinking": "medium"}
    assert by_type["Advisor"].model.model_name == "claude-sonnet-5-5"
    assert by_type["Advisor"].model.settings == {"thinking": "medium"}
    assert by_type["PromptInjectionDefender"].block_high_risk is True
    assert by_type["CDPBrowser"].defer_loading is True
    assert by_type["ConversationSearch"].defer_loading is True
    assert "Sqlite" in type(by_type["StepPersistence"].store).__name__


def test_ara_streaming_run_workflow_background_tools_and_lazy_cdp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify streaming CodeMode + DynamicWorkflow workspace forwarding + lazy CDPBrowser + BackgroundTools."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    (tmp_path / "hello.txt").write_text("hello from workspace!", encoding="utf-8")

    top_tools: dict[str, list[str]] = {}
    sub_tools_seen: list[list[str]] = []

    async def fake_stream(messages: list[object], info: AgentInfo):
        tool_map = {t.name: t for t in info.function_tools}
        if "run_workflow" in tool_map:
            if not top_tools:
                for name, td in tool_map.items():
                    top_tools[name] = list(
                        (td.parameters_json_schema or {}).get("properties", {}).keys()
                    )
                yield {
                    0: DeltaToolCall(
                        name="run_workflow",
                        json_args='{"code": "res = await researcher(task=\'check workspace\')\\nres"}',
                        tool_call_id="wf_1",
                    )
                }
            else:
                assert "Found: hello from workspace!" in str(messages[-1])
                yield "Workflow completed cleanly!"
        else:
            yield "unused"

    def fake_sync(messages: list[object], info: AgentInfo) -> ModelResponse:
        tool_map = {t.name: t for t in info.function_tools}
        sub_tools_seen.append(sorted(tool_map.keys()))
        if len(sub_tools_seen) == 1:
            return ModelResponse(
                parts=[ToolCallPart("read_file", {"path": "hello.txt"}, tool_call_id="rf_1")]
            )
        assert "hello from workspace!" in str(messages[-1])
        return ModelResponse(parts=[TextPart("Found: hello from workspace!")])

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        agent = load_agent(AGENTS_DIR / "ara.yaml")
        result = asyncio.run(
            agent.run(
                "Run researcher workflow",
                model=FunctionModel(function=fake_sync, stream_function=fake_stream),
                capabilities=[LocalWorkspace(tmp_path)],
            )
        )

    assert not caught, f"Unexpected warnings during run: {[str(w.message) for w in caught]}"
    assert result.output == "Workflow completed cleanly!"
    assert (tmp_path / ".agent-steps.db").is_file()

    # Top-level tool surface: run_code, run_workflow, advisor (+ run_in_background), load_capability
    assert "run_code" in top_tools
    assert "run_workflow" in top_tools
    assert "load_capability" in top_tools
    assert "advisor" in top_tools and "run_in_background" in top_tools["advisor"]
    # Deferred tools remain hidden at turn 0 (and CDPBrowser never launched Chrome!)
    assert "browser_cdp" not in top_tools
    assert "search_conversation_history" not in top_tools

    # Researcher sub-agent ran with read-only FileSystem and forwarded workspace
    assert len(sub_tools_seen) == 2
    assert "read_file" in sub_tools_seen[0]
    assert "write_file" not in sub_tools_seen[0]


def test_py_yaml_loads_minimal_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        agent = load_agent(AGENTS_DIR / "py.yaml")

    assert not caught, f"Unexpected warnings loading py.yaml: {[str(w.message) for w in caught]}"
    assert agent.name == "py"

    by_type = {
        (c.get_serialization_name() or type(c).__name__): c
        for c in agent._root_capability.capabilities
    }

    assert tuple(by_type["FileSystem"].tools) == ("read_file", "write_file", "edit_file")
    assert tuple(by_type["Shell"].tools) == ("shell",)
    assert by_type["Skills"].read_files is False
    assert not any(str(d).startswith("~") for d in by_type["Skills"].directories)

    for expected in (
        "CodeMode",
        "IncludeToolReturnSchemas",
        "ToolOutputLimits",
        "ClampOversizedMessages",
        "ClearToolResults",
        "NativeCompaction",
        "SummarizingCompaction",
        "RepoContext",
        "Caching",
    ):
        assert expected in by_type

    for omitted in (
        "SubAgents",
        "DynamicWorkflow",
        "Advisor",
        "Planning",
        "Memory",
        "StepPersistence",
        "ConversationSearch",
        "CDPBrowser",
        "WebSearch",
        "WebFetch",
        "BackgroundTools",
    ):
        assert omitted not in by_type


def test_py_yaml_code_mode_drops_superseded_tools_and_spills_to_read_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify py.yaml exposes only the 4 core tools in CodeMode and spills oversized output to read_file."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")

    skill_dir = tmp_path / ".agents" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill\n---\nDemo instructions.\n",
        encoding="utf-8",
    )

    state: dict[str, object] = {"turn": 0, "top_tools": [], "instructions": "", "spill_text": ""}

    async def fake_stream(messages: list[object], info: AgentInfo):
        state["turn"] = int(state["turn"]) + 1
        if state["turn"] == 1:
            state["top_tools"] = sorted(t.name for t in info.function_tools)
            state["instructions"] = info.instructions or ""
            code = "out = await shell(command=\"python3 -c 'print(chr(120)*20000)'\")\nout"
            yield {
                0: DeltaToolCall(
                    name="run_code",
                    json_args=json.dumps({"code": code}),
                    tool_call_id="py_spill_1",
                )
            }
        elif state["turn"] == 2:
            for part in messages[-1].parts:  # type: ignore[attr-defined]
                if isinstance(part, ToolReturnPart):
                    state["spill_text"] = str(part.content)
            match = re.search(r"read_file\(path='([^']+)'\)", str(state["spill_text"]))
            assert match is not None, f"Expected read_file spill hint, got: {state['spill_text']}"
            spill_path = match.group(1)
            code = f"chunk = await read_file(path={spill_path!r}, offset=1, limit=5)\nchunk"
            yield {
                0: DeltaToolCall(
                    name="run_code",
                    json_args=json.dumps({"code": code}),
                    tool_call_id="py_read_spill_2",
                )
            }
        else:
            last_return = ""
            for part in messages[-1].parts:  # type: ignore[attr-defined]
                if isinstance(part, ToolReturnPart):
                    last_return = str(part.content)
            assert "xxxxxx" in last_return
            yield "Read spilled output cleanly!"

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        agent = load_agent(AGENTS_DIR / "py.yaml")
        result = asyncio.run(
            agent.run(
                "Generate large output and read it back",
                model=FunctionModel(stream_function=fake_stream),
                capabilities=[LocalWorkspace(tmp_path)],
            )
        )

    assert not caught, f"Unexpected warnings during py.yaml run: {[str(w.message) for w in caught]}"
    assert result.output == "Read spilled output cleanly!"
    assert state["top_tools"] == ["load_capability", "run_code"]

    instructions = str(state["instructions"])
    for present in ("def read_file(", "def write_file(", "def edit_file(", "def shell("):
        assert present in instructions
    for absent in (
        "def read_tool_result(",
        "def grep_tool_result(",
        "def read_skill_file(",
        "def list_directory(",
        "def list_files(",
        "def grep(",
    ):
        assert absent not in instructions

    # No workspace-local SQLite state files created by py.yaml
    assert not list(tmp_path.glob(".agent-*.db"))


def test_review_yaml_enforces_hard_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify review.yaml omits Shell and restricts FileSystem to strictly read-only tools."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        agent = load_agent(AGENTS_DIR / "review.yaml")

    assert not caught, f"Unexpected warnings loading review.yaml: {[str(w.message) for w in caught]}"
    assert agent.name == "review"

    by_type = {
        (c.get_serialization_name() or type(c).__name__): c
        for c in agent._root_capability.capabilities
    }
    assert "Shell" not in by_type
    fs = by_type["FileSystem"]
    assert fs.read_only is True
    assert set(fs.tools) == {"read_file", "list_directory", "search_files", "find_files", "file_info"}
    assert not ({"write_file", "edit_file", "create_directory"} & set(fs.tools))
    assert "CodeMode" in by_type
    assert "PromptInjectionDefender" in by_type


@pytest.mark.anyio
@pytest.mark.parametrize(("spec", "decision"), [
    ("py", "Approve"), ("py", "Deny"), ("py", "timeout"), ("py", "cancel"), ("ara", "Deny"),
])
async def test_code_mode_shell_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spec: str, decision: str
) -> None:
    from ara.core.session import ASK_USER_EVENT_NAME, AraRuntime

    monkeypatch.chdir(tmp_path)
    marker = tmp_path / "build"
    marker.mkdir()
    command = "rm -rf build"

    async def stream(messages, info):
        if len(messages) == 1:
            yield {
                0: DeltaToolCall(
                    name="run_code",
                    tool_call_id="sandbox",
                    json_args=json.dumps({"code": f"await shell(command={command!r})"}),
                )
            }
        else:
            yield "Finished"

    runtime = AraRuntime(
        load_agent(AGENTS_DIR / f"{spec}.yaml"),
        model=FunctionModel(stream_function=stream),
        workspace_dir=tmp_path,
        ask_user_timeout=0.02 if decision == "timeout" else 300,
    )
    prompts = []
    resolved = []
    completed = False
    try:
        async with asyncio.timeout(15):
            async for event in runtime.stream_run("Remove the build directory"):
                if getattr(event, "delta", None) == "Finished":
                    completed = True
                if getattr(event, "name", None) == ASK_USER_EVENT_NAME:
                    prompts.append(event.value)
                    assert runtime.thread_status(runtime.thread_id) == "needs_approval"
                    assert event.value["approval_tool"] == "shell"
                    assert marker.is_dir()
                    assert command in event.value["questions"][0]["question"]
                    if decision == "cancel":
                        runtime.cancel(thread_id=runtime.thread_id)
                    elif decision != "timeout":
                        assert runtime.answer_ask_user(event.value["request_id"], {"Approval": [decision]})
                if getattr(event, "name", None) == "ara.ask_user_resolved":
                    resolved.append(event.value)
        assert completed or decision == "cancel"
        assert len(prompts) == 1
        assert resolved == [{"request_id": prompts[0]["request_id"]}]
        records, gap = runtime.journal_since(thread_id=runtime.thread_id)
        assert not gap
        assert [r.event["value"] for r in records if r.event.get("name") == "ara.ask_user_resolved"] == resolved
        assert runtime.get_thread_snapshot(runtime.thread_id)["pendingAskUser"] is None
        assert marker.exists() == (decision != "Approve")
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_top_level_shell_approval_remains_resumable(tmp_path: Path) -> None:
    from ag_ui.core import RunFinishedEvent, RunFinishedInterruptOutcome
    from pydantic_ai import Agent
    from pydantic_ai_harness import Shell

    from ara.core.session import AraRuntime

    async def stream(messages, info):
        yield {0: DeltaToolCall(name="shell", json_args='{"command":"rm -rf build"}', tool_call_id="cmd")}

    agent = Agent(FunctionModel(stream_function=stream), capabilities=[Shell(denied_commands=[], tools=["shell"])])
    runtime = AraRuntime(agent, workspace_dir=tmp_path)
    try:
        async with asyncio.timeout(5):
            events = [event async for event in runtime.stream_run("Clean build")]
        finished = next(event for event in events if isinstance(event, RunFinishedEvent))
        assert isinstance(finished.outcome, RunFinishedInterruptOutcome)
        assert finished.outcome.interrupts[0].tool_call_id == "cmd"
    finally:
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("json_events", [False, True])
async def test_headless_nested_approval_reports_denial(tmp_path: Path, json_events: bool) -> None:
    from io import StringIO
    from ara.core.headless import stream_headless_runtime
    from ara.core.session import AraRuntime

    async def stream(messages, info):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="run_code", json_args=json.dumps({
                "code": "write_file(path='out', content='example')"
            }))}
        else:
            yield "Finished"

    runtime = AraRuntime(load_agent(AGENTS_DIR / "py.yaml"), model=FunctionModel(stream_function=stream),
                         workspace_dir=tmp_path, permission_mode="read-only", enable_ask_user=False)
    out, err = StringIO(), StringIO()
    try:
        code = await stream_headless_runtime(runtime, "Write file", json_events=json_events, stdout=out, stderr=err)
        assert code == 2
        assert "Denied write_file: approval requires an interactive session" in (out if json_events else err).getvalue()
        assert not (tmp_path / "out").exists()
    finally:
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("enable_permissions", [True, False])
async def test_nested_non_permissions_approval_denied(tmp_path: Path, enable_permissions: bool) -> None:
    from pydantic_ai import Agent, ApprovalRequired
    from pydantic_ai_harness import CodeMode
    from ara.core.session import AraRuntime

    async def stream(messages, info):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="run_code", json_args='{"code":"await restricted()"}')}
        else:
            yield "Finished"

    agent = Agent(FunctionModel(stream_function=stream), capabilities=[CodeMode()])

    @agent.tool_plain
    def restricted() -> str:
        raise ApprovalRequired()

    runtime = AraRuntime(agent, workspace_dir=tmp_path, enable_permissions=enable_permissions)
    try:
        events = [event async for event in runtime.stream_run("Run restricted")]
        assert any("nested approval is outside Ara Permissions" in str(getattr(e, "content", "")) for e in events), events
        assert any(getattr(e, "delta", None) == "Finished" for e in events)
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_cancelled_shell_call_is_closed_as_user_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled Code Mode shell command is killed and the next turn is told not to re-run it."""
    from pydantic_ai.messages import ToolReturnPart

    from ara.core.session import USER_CANCELLED_TOOL_RETURN_CONTENT, AraRuntime

    monkeypatch.chdir(tmp_path)
    marker = tmp_path / "marker.log"
    returns: list[object] = []

    async def stream(messages, info):
        returns.extend(p.content for m in messages for p in m.parts if isinstance(p, ToolReturnPart))
        if len(messages) == 1:
            code = f"await shell(command='sleep 1.5; echo done >> {marker}')"
            yield {0: DeltaToolCall(name="run_code", tool_call_id="slow", json_args=json.dumps({"code": code}))}
        else:
            yield "ok"

    runtime = AraRuntime(
        load_agent(AGENTS_DIR / "py.yaml"), model=FunctionModel(stream_function=stream), workspace_dir=tmp_path
    )
    try:
        async with asyncio.timeout(15):
            async for event in runtime.stream_run("Run the slow command"):
                if getattr(event, "type", None) == "TOOL_CALL_END":
                    asyncio.get_running_loop().call_later(0.3, lambda: runtime.cancel(thread_id=runtime.thread_id))
            await asyncio.sleep(2)
            assert not marker.exists()
            async for _ in runtime.stream_run("Something unrelated"):
                pass
        assert returns == [USER_CANCELLED_TOOL_RETURN_CONTENT]
    finally:
        await runtime.aclose()


def test_file_and_in_memory_agent_load_each_emit_one_span(tmp_path) -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from pydantic_ai.agent.spec import AgentSpec

    from ara._shims.main._spec import build_agent_from_spec
    from ara.perf import TurnTiming
    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, read_recent_logs, shutdown_telemetry

    exporter = InMemorySpanExporter()
    log_file = tmp_path / "ara.jsonl"
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=log_file, log_level="DEBUG"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    path = AGENTS_DIR / "py.yaml"
    try:
        load_agent(path)
        turn = TurnTiming("thread", "run", "agent", "model")
        with turn.activate():
            build_agent_from_spec(AgentSpec.from_file(path))
        spans = exporter.get_finished_spans()
        assert [span.name for span in spans] == ["ara.agent.load", "ara.agent.load"]
        assert spans[0].attributes["ara.agent.parse_ms"] >= 0
        assert spans[0].attributes["ara.agent.build_ms"] > 0
        assert "ara.agent.parse_ms" not in spans[1].attributes
        assert spans[1].attributes["ara.agent.build_ms"] > 0
        assert turn.finish("ok").agent_load_ms == spans[1].attributes["ara.duration_ms"]
        logs = [row for row in read_recent_logs(log_file=log_file) if row.fields.get("event") == "agent.load"]
        assert sorted(row.level for row in logs) == ["DEBUG", "INFO"]
    finally:
        shutdown_telemetry()
