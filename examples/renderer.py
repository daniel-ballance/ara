"""A client teaches an agent a new display component, then receives it over AG-UI."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2
from pydantic_ai import Agent, ModelMessage, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from ara.core.protocol import BASIC_CATALOG_ID, CANVAS_COMMIT_EVENT_NAME
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime

# Only the renderer knows this component in advance.
CATALOG = {
    "catalogId": "urn:example:readings",
    "protocolVersion": "1.0",
    "components": {
        "Reading": {
            "description": "Display a temperature reading in degrees Celsius.",
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "component": {"const": "Reading"},
                "celsius": {"type": "number"},
            },
            "required": ["id", "component", "celsius"],
            "additionalProperties": False,
            "examples": [{"id": "root", "component": "Reading", "celsius": 21.5}],
        },
    },
}


async def scripted_model(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[DeltaToolCalls | str]:
    """Discover the name and example by intent, just as a model would."""
    # Canvas can add context alongside the tool result.
    last = next((p for m in reversed(messages) for p in reversed(m.parts) if isinstance(p, ToolReturnPart)), None)
    if last is None:
        name, args = "search_ui_components", {"query": "temperature"}
    else:
        result = last.content
        if hasattr(result, "model_dump"):
            result = result.model_dump()
        if last.tool_name == "search_ui_components":
            name, args = "describe_ui_components", {"names": [result["matches"][0]["name"]]}
        elif last.tool_name == "describe_ui_components":
            name, args = "render_surface", {
                "surface_id": "sample", "target": "canvas", "components": [result["components"][0]["example"]],
            }
        else:
            if not result["ok"]:
                raise RuntimeError(result)
            yield "Rendered the example."
            return
    yield DeltaToolCalls({0: DeltaToolCall(name=name, json_args=json.dumps(args))})


async def render(client: httpx2.AsyncClient, thread: str) -> None:
    capabilities = (await client.get("/ui/capabilities")).json()["a2uiAgentCapabilities"]["1.0"]
    if not capabilities["acceptsInlineCatalogs"] or BASIC_CATALOG_ID not in capabilities["supportedCatalogIds"]:
        raise RuntimeError("The agent cannot use this renderer.")
    response = await client.put("/ui/capabilities", json={
        "clientId": "thermometer",
        "a2uiRendererCapabilities": {"1.0": {"supportedCatalogIds": [BASIC_CATALOG_ID], "inlineCatalogs": [CATALOG]}},
    })
    response.raise_for_status()
    print("Negotiated", response.json()["activeCatalogIds"])

    turn = await client.post("/ag-ui", headers={"Accept": "text/event-stream"}, json={
        "threadId": thread, "runId": "demo", "state": {}, "tools": [], "context": [],
        "messages": [{"id": "question", "role": "user", "content": "Show a sample temperature."}],
        "forwardedProps": {"ara": {"clientId": "thermometer"}},
    })
    turn.raise_for_status()
    events = [json.loads(line[5:]) for line in turn.text.splitlines() if line.startswith("data:")]
    print("AG-UI events", [e.get("toolCallName", e.get("name", e["type"])) for e in events
                           if e["type"] in {"RUN_STARTED", "TOOL_CALL_START", "CUSTOM", "RUN_FINISHED"}])
    for event in events:
        if event["type"] == "RUN_ERROR":
            raise RuntimeError(event["message"])
    commit = next(e["value"] for e in events if e.get("name") == CANVAS_COMMIT_EVENT_NAME)
    component = commit["surface"]["payload"]["components"][0]
    if component["component"] != "Reading" or events[-1]["type"] != "RUN_FINISHED":
        raise RuntimeError("Unexpected Canvas event or unfinished run.")
    print(f"Temperature {component['celsius']} °C")


async def main() -> None:
    with TemporaryDirectory() as workspace:
        runtime = AraRuntime(
            Agent(FunctionModel(stream_function=scripted_model)), workspace_dir=Path(workspace),
            allow_extensions=False, enable_workspace=False, enable_permissions=False, enable_ask_user=False,
        )
        await runtime.start()
        try:
            app = create_agui_app(runtime, serve_web=False)
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://demo") as client:
                await render(client, runtime.thread_id)
        finally:
            await runtime.aclose()


if __name__ == "__main__":
    asyncio.run(main())
