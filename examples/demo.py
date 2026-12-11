"""Run the Ara web client and Workbench with a local, deterministic Pydantic AI model."""

import json
import os
import shutil
import sys
from collections.abc import AsyncIterator
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import uvicorn
from pydantic_ai import Agent, ModelMessage, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from ara.core.mcp_plugin import MCPServerConfig, create_mcp_extension
from ara.core.plugins import PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server
from ara.trust import trust_workspace

ROOT = Path(__file__).resolve().parents[1]
GUIDE = """## Try Ara locally

This session uses a scripted model and sample data. Send one of these prompts.

- **catalog** — List the components this browser advertised.
- **show donut** — Find a component by intent and render its example.
- **show ticker** — Try the web extension in `examples/stock-ticker.mjs`.
- **workbench** — Open the Notes and Jobs tools on Canvas. Save a draft and preview deletion.

Watch the terminal for the tool calls. Stopping the demo clears its notes and conversations."""


def call(name: str, /, **args: object) -> DeltaToolCalls:
    print(f"  → {name}", flush=True)
    return DeltaToolCalls({0: DeltaToolCall(name=name, json_args=json.dumps(args))})


def current_command(messages: list[ModelMessage]) -> str:
    """Skip extra Canvas context attached to tool results."""
    for message in reversed(messages):
        if any(isinstance(part, ToolReturnPart) for part in message.parts):
            continue
        for part in message.parts:
            if isinstance(part, UserPromptPart):
                return str(part.content).strip().lower()
    return ""


async def scripted_model(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[DeltaToolCalls | str]:
    """Use the current prompt and tool output. Every component name and property comes from discovery."""
    result = next((p for p in messages[-1].parts if isinstance(p, ToolReturnPart)), None)
    command = current_command(messages)
    query = command.removeprefix("show ").removeprefix("a ")
    listing = command in ("catalog", "list components")
    if result is None:
        if command in ("workbench", "open workbench"):
            yield call("apply_canvas_template", name="workbench-console")
        elif listing or command.startswith("show "):
            yield call("search_ui_components", query="" if listing else query)
        else:
            yield GUIDE
        return

    data = result.content
    if hasattr(data, "model_dump"):
        data = data.model_dump()
    if not data["ok"]:
        yield f"Tool failed: {data.get('message', result.tool_name)}"
    elif result.tool_name == "search_ui_components":
        names = [item["name"] for item in data["matches"]]
        if listing:
            yield f"**{len(names)} components available**\n\n" + ", ".join(f"`{name}`" for name in names)
        elif names:
            yield call("describe_ui_components", names=names[:1])
        else:
            yield "No matching component. Send **catalog** for the available names."
    elif result.tool_name == "describe_ui_components":
        detail = data["components"][0]
        sample = detail.get("example")
        # A single example cannot supply a layout's children, action handler or external media.
        if not sample or detail["category"] == "layout" or "action" in sample or "url" in sample:
            yield detail["summary"]
            return
        # Use an exact advertised enum choice when the user asks for a variant.
        words = query.split()
        overrides = {
            prop: value for prop, schema in detail["props"].items()
            for value in schema.get("enum", []) if str(value).lower() in words
        }
        yield call(
            "render_surface",
            surface_id=f"demo_{uuid4().hex[:8]}",
            target="inline",
            title=detail["name"],
            components=[{**sample, **overrides, "id": "root"}],
        )
    elif result.tool_name == "apply_canvas_template":
        yield "Open **Notes** on Canvas. Enter an ID, title and body, save the note, then preview its deletion."
    else:
        yield "The browser supplied this example. Try another keyword with **show** or send **workbench**."


def demo_runtime(workspace: Path) -> AraRuntime:
    """Copy just the example assets into a fresh workspace and connect one in-process MCP server."""
    for source, target in (
        (ROOT / ".ara/canvases/workbench-console.yaml", "canvases"),
        (ROOT / "examples/stock-ticker.mjs", "web"),
        (ROOT / "examples/demo-prompts.mjs", "web"),
    ):
        directory = workspace / ".ara" / target
        directory.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, directory / source.name)
    trust_workspace(workspace)
    server = build_workbench_server(WorkbenchSettings(database=str(workspace / "notes.db")))
    mcp = create_mcp_extension([MCPServerConfig(name="workbench", server=server)])
    plugins = PluginRegistry(
        workspace_dir=workspace, builtins=[mcp], load_entry_points=False, allow_project_code=False,
    )
    model = FunctionModel(stream_function=scripted_model, model_name="scripted-demo")
    return AraRuntime(
        Agent(model), workspace_dir=workspace, plugins=plugins, enable_workspace=False,
        session_store=SessionStore(workspace / "sessions"), enable_ask_user=False,
    )


def main(port: int) -> None:
    if not 1 <= port <= 65535:
        raise SystemExit("Set DEMO_PORT to a port between 1 and 65535.")
    with TemporaryDirectory(prefix="ara-demo-") as temp, chdir(temp):
        # The demo is a separate process. Keep trust, settings and user extensions disposable.
        os.environ.clear()
        os.environ.update(HOME=temp, ARA_CONFIG_DIR=str(Path(temp) / "config"), PYDANTIC_AI_NO_BANNER="1")
        runtime = demo_runtime(Path(temp) / "Workbench")
        print(f"Open http://127.0.0.1:{port}/ and send catalog, show donut, show ticker or workbench.", flush=True)
        uvicorn.run(create_agui_app(runtime), host="127.0.0.1", port=port, access_log=False)


if __name__ == "__main__":
    port = sys.argv[1] if len(sys.argv) > 1 else "8765"
    if not port.isdecimal():
        raise SystemExit("DEMO_PORT must be a number.")
    main(int(port))
