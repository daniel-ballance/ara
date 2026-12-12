"""Model-request policy and optional workflow schemas, exercised without credentials."""

import pytest
from ag_ui.core import RunErrorEvent
from pydantic import ValidationError
from pydantic_ai import Agent, ModelRetry
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from pydantic_ai.profiles import ModelProfile

from ara._shims.main.dynamic_workflow import _build_workflow_agent
from ara.agent_spec import construct_agent_from_spec
from ara.core.session import AraRuntime


@pytest.mark.anyio
async def test_adaptive_effort_and_fixed_turn_override(tmp_path):
    efforts = []

    async def stream(messages, info):
        efforts.append(info.model_request_parameters.thinking)
        step = len(efforts) % 3
        if step:
            yield {0: DeltaToolCall(name="check", json_args="{}" if step == 1 else '{"retry":true}')}
        else:
            yield "Done"

    agent = Agent(FunctionModel(stream_function=stream, profile=ModelProfile(supports_thinking=True)))

    @agent.tool_plain
    def check(retry: bool = False) -> str:
        if retry:
            raise ModelRetry("Try a different check")
        return "OK"

    runtime = AraRuntime(agent, workspace_dir=tmp_path, enable_permissions=False)
    try:
        runtime.set_reasoning_effort("adaptive")
        for props in ({}, {"ara": {"reasoningEffort": "medium"}}):
            events = [e async for e in runtime.stream_run("Check", forwarded_props=props)]
            assert not [e for e in events if isinstance(e, RunErrorEvent)]
        assert runtime.reasoning_effort == "adaptive"
        assert efforts == ["high", "low", "high", "medium", "medium", "medium"]
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_native_model_instructions_and_profile_effort():
    seen = []

    def reply(messages, info):
        seen.append((info.model_request_parameters.thinking, info.instructions))
        return ModelResponse(parts=[TextPart("Done")])

    spec = AgentSpec.from_dict(
        {
            "capabilities": [
                {"AdaptiveReasoning": {"deliberate": "high", "routine": "low"}},
                {"ModelInstructions": {"instructions": {"gpt-*": "Use tables.", "*": "Use lists."}}},
            ]
        }
    )
    agent = construct_agent_from_spec(spec)
    await agent.run(
        "Check",
        model=FunctionModel(reply, profile=ModelProfile(supports_thinking=True), model_name="gpt-example"),
    )
    await agent.run(
        "Check",
        model=FunctionModel(reply, profile=ModelProfile(supports_thinking=True), model_name="other"),
        model_settings={"thinking": "low"},
    )
    assert [effort for effort, _ in seen] == ["high", "low"]
    assert "Use tables." in seen[0][1] and "Use lists." not in seen[0][1]
    assert "Use lists." in seen[1][1] and "Use tables." not in seen[1][1]


@pytest.mark.anyio
async def test_workflow_validates_schema_results_before_returning_to_script():
    calls = []
    code = """result = await reviewer(task='Check', output_schema={
    'type': 'object',
    'properties': {'count': {'type': 'integer'}},
    'required': ['count']
})
result['count'] + 1"""

    def reply(messages, info):
        if info.output_tools:
            calls.append("child")
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        info.output_tools[0].name,
                        {"count": "invalid" if len(calls) == 1 else 41},
                    )
                ]
            )
        if not calls:
            return ModelResponse(parts=[ToolCallPart("run_workflow", {"code": code})])
        assert messages[-1].parts[0].content == 42
        return ModelResponse(parts=[TextPart("Done")])

    spec = AgentSpec.from_dict(
        {
            "capabilities": [
                {
                    "DynamicWorkflow": {
                        "inherit_model": True,
                        "agents": [
                            {"name": "reviewer", "description": "Review", "allow_output_schema": True}
                        ],
                    }
                }
            ]
        }
    )
    agent = construct_agent_from_spec(spec, model=FunctionModel(reply))
    result = await agent.run("Review")
    assert result.output == "Done"
    assert calls == ["child", "child"]


def test_workflow_schema_override_is_opt_in():
    child = {"name": "reviewer", "description": "Review"}
    assert not _build_workflow_agent(child).allow_output_schema
    assert not _build_workflow_agent({**child, "allow_output_schema": "false"}).allow_output_schema
    with pytest.raises(ValidationError, match="allow_output_schema"):
        _build_workflow_agent({**child, "allow_output_schema": "maybe"})
