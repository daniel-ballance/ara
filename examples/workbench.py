"""Run a deterministic Pydantic AI turn against an in-memory FastMCP server."""

import asyncio
import json
from collections.abc import AsyncIterator

from pydantic_ai import Agent, ModelMessage, ToolReturnPart
from pydantic_ai.capabilities import IncludeToolReturnSchemas
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai_harness import CodeMode

from ara.mcp.workbench import WorkbenchSettings, build_workbench_server

# A real model would generate this program. Keeping it fixed makes the example reproducible.
PROGRAM = """
await upsert_note(note_id="draft", title="Release notes", body="Ready for review", tags=["demo"])
notes = await list_notes(tag="demo")
preview = await preview_note_delete(note_id=notes["items"][0]["id"])
preview["summary"]
"""


async def scripted_turn(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[DeltaToolCalls | str]:
    if len(messages) == 1:
        yield DeltaToolCalls({0: DeltaToolCall(name="run_code", json_args=json.dumps({"code": PROGRAM}))})
        return
    part = messages[-1].parts[-1]
    if not isinstance(part, ToolReturnPart):
        raise RuntimeError(f"Unexpected response from CodeMode: {part!r}")
    yield str(part.content)


async def main() -> None:
    server = build_workbench_server(WorkbenchSettings(database=":memory:"))
    agent = Agent(
        FunctionModel(stream_function=scripted_turn),
        toolsets=[MCPToolset(server, id="workbench")],
        capabilities=[CodeMode(tools="all", eager=True, speculate="declared"), IncludeToolReturnSchemas()],
    )
    async with agent:
        result = await agent.run("Save a draft and preview its deletion.")
    if "Release notes" not in result.output or "permanently" not in result.output:
        raise RuntimeError(result.output)
    print("Workbench returned this deletion preview")
    print(result.output)
    print("The server closed without a delete request.")


if __name__ == "__main__":
    asyncio.run(main())
