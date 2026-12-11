"""A Pydantic AI agent with a single typed tool and a deterministic model."""

from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel


def scripted_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    last = messages[-1].parts[-1]
    if isinstance(last, ToolReturnPart):
        return ModelResponse(parts=[TextPart(str(last.content))])
    return ModelResponse(parts=[ToolCallPart(info.function_tools[0].name, {"title": "Release notes"})])


agent = Agent(FunctionModel(scripted_model))


@agent.tool_plain
def draft_title(title: str) -> str:
    """Format the heading for a draft note."""
    return f"Draft — {title}"


if __name__ == "__main__":
    result = agent.run_sync("Format a heading for the release notes.")
    if result.output != "Draft — Release notes":
        raise RuntimeError(result.output)
    print(result.output)
