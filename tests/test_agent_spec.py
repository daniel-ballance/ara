"""End-to-end tests for `src/ara/agents/ara.yaml` and `_shims/main/` YAML adapters."""

from __future__ import annotations

import asyncio
import warnings
from pathlib import Path

import pytest
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from ara._shims.cli import extract_agent_metadata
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
    assert extract_agent_metadata(agent) == {
        "pax_plugins": ["persistence", "mcp", "hooks", "notifications", "ask_user"]
    }

    by_type = {
        (c.get_serialization_name() or type(c).__name__): c
        for c in agent._root_capability.capabilities
    }

    # Core & Harness capabilities
    assert "RequireVerification" in by_type
    assert "PruneToolResults" in by_type
    assert "CompactOnRequest" in by_type
    assert "Citations" in by_type
    assert "Instrumentation" in by_type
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
