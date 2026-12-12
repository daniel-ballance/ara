"""Profile construction, native capability registration and per-run concurrency controls."""

import asyncio

import pytest
from pydantic import ValidationError
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.capabilities import PrefixTools
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel

from ara.agent_spec import (
    WorkspaceSpecBinding,
    bind_agent_spec,
    construct_agent_from_spec,
    spec_is_hard_read_only,
)
from ara.core.runtime.profiles import _collect_agent_tool_names, _is_hard_read_only_agent
from ara.main import load_agent


def test_nested_harness_capabilities_keep_workspace_policy(tmp_path):
    spec = AgentSpec(capabilities=[{"PrefixTools": {"prefix": "project", "capability": "FileSystem"}}])
    binding = WorkspaceSpecBinding("chat", tmp_path, tmp_path / "state")
    bound = bind_agent_spec(spec, binding=binding)
    agent = construct_agent_from_spec(bound, model=TestModel(), binding=binding)
    prefixed = next(c for c in agent.root_capability.capabilities if isinstance(c, PrefixTools))
    assert "uploads/**" in prefixed.wrapped.read_only_patterns
    names = _collect_agent_tool_names(agent)
    assert "project_read_file" in names and "read_file" not in names
    assert spec.capabilities[0].kwargs["capability"] == "FileSystem"


@pytest.mark.parametrize(
    "tools, shell, expected",
    [
        ({}, False, True),
        ({"tools": ["read_file"]}, False, True),
        ({"tools": ["read_file", "write_file"]}, False, False),
        ({}, True, False),
    ],
)
def test_nested_capabilities_agree_on_read_only_policy(tools, shell, expected):
    entries = [{"FileSystem": {"read_only": True, **tools}}]
    if shell:
        entries.append("Shell")
    spec = AgentSpec(capabilities=[{"PrefixTools": {"prefix": "project", "capability": c}} for c in entries])
    agent = construct_agent_from_spec(spec, model=TestModel())
    assert spec_is_hard_read_only(spec) is expected
    assert _is_hard_read_only_agent(agent) is expected


def test_spec_cannot_request_import_targets():
    with pytest.raises(ValueError, match="os:system"):
        construct_agent_from_spec(AgentSpec(capabilities=["os:system"]), model=TestModel())


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5, "2"])
def test_invalid_tool_concurrency_fails_at_load(invalid):
    with pytest.raises(ValidationError, match="max_tool_concurrency"):
        construct_agent_from_spec(AgentSpec(metadata={"max_tool_concurrency": invalid}), model=TestModel())


@pytest.mark.anyio
@pytest.mark.parametrize(
    "environment, profile, override, peak",
    [
        (None, None, None, 4),
        ("1", None, None, 1),
        ("1", 2, None, 2),
        ("1", 2, 3, 3),
    ],
)
async def test_tool_concurrency_on_actual_parallel_calls(
    tmp_path, monkeypatch, environment, profile, override, peak
):
    if environment is None:
        monkeypatch.delenv("ARA_MAX_TOOL_CONCURRENCY", raising=False)
    else:
        monkeypatch.setenv("ARA_MAX_TOOL_CONCURRENCY", environment)
    path = tmp_path / "agent.yaml"
    path.write_text(f"metadata:\n  max_tool_concurrency: {profile}\n" if profile else "{}")

    def respond(messages, info):
        if isinstance(messages[-1].parts[0], ToolReturnPart):
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(parts=[ToolCallPart("probe", {"n": n}) for n in range(4)])

    agent = load_agent(path, model=FunctionModel(respond), max_tool_concurrency=override)
    active = high_water = 0
    completed = set()

    @agent.tool_plain
    async def probe(n: int) -> int:
        nonlocal active, high_water
        active += 1
        high_water = max(high_water, active)
        await asyncio.sleep(0)
        active -= 1
        completed.add(n)
        return n

    assert (await agent.run("probe")).output == "done"
    assert high_water == peak
    assert completed == set(range(4))
