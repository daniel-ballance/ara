"""Run the shipped review script with real Harness fan-out, schemas and Canvas storage."""

from pathlib import Path

import pytest
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from ara.agent_spec import construct_agent_from_spec
from ara.core.canvas import ThreadSurfaceState


@pytest.mark.anyio
async def test_review_skill_merges_prioritizes_and_renders():
    skill = Path(__file__).parents[1] / "src/ara/skills/parallel-review/SKILL.md"
    code = skill.read_text().split("```python\n")[1].split("```")[0]
    responses = []

    def respond(messages, info):
        if info.output_tools:
            name = info.output_tools[0].name
            first = "Correctness" in str(messages)
            item = {"file": "main.py", "line": 8, "finding": "Missing return", "priority": "P2", "test": "empty input"}
            if first:
                findings = [dict(item, line=2, priority="P3"), item]
            else:
                findings = [dict(item, finding="missing  RETURN", priority="P1", test="one row")]
            responses.append(first)
            return ModelResponse(parts=[ToolCallPart(name, {"findings": findings})])
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("run_workflow", {"code": code})])
        result = messages[-1].parts[0].content
        assert isinstance(result, dict), result
        assert result["reviews"] == 2
        components = result["components"]
        rows = components[1]["rows"]
        assert [r["priority"] for r in rows] == ["P1", "P3"]
        assert rows[0]["reviewers"] == 2 and rows[0]["tests"] == "empty input / one row"
        ThreadSurfaceState(thread_id="review").render_surface(
            surface_id="issues", owner_kind="model", actor="model", target="canvas", components=components,
        )
        return ModelResponse(parts=[TextPart("Done")])

    child = {"name": "reviewer", "description": "Review", "read_only": True, "allow_output_schema": True}
    spec = AgentSpec.from_dict({"capabilities": [{"DynamicWorkflow": {"inherit_model": True, "agents": [child]}}]})
    result = await construct_agent_from_spec(spec, model=FunctionModel(respond)).run("Review")
    assert result.output == "Done"
    assert sorted(responses) == [False, True]
