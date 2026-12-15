"""Run the Ara web client and Workbench with a local, deterministic Pydantic AI model."""

import json
import os
import shutil
import socket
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


class _ReadyUvicornServer(uvicorn.Server):
    """Write a JSON ready file once Uvicorn has bound its listening socket and run lifespan."""

    def __init__(self, config: uvicorn.Config, ready_file: Path | None, bound_port: int) -> None:
        super().__init__(config)
        self._ready_file = ready_file
        self._bound_port = bound_port

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self._ready_file is not None:
            payload = json.dumps({
                "url": f"http://127.0.0.1:{self._bound_port}",
                "port": self._bound_port,
            })
            self._ready_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._ready_file.with_name(f".{self._ready_file.name}.tmp.{os.getpid()}")
            tmp.write_text(payload + "\n", encoding="utf-8")
            tmp.replace(self._ready_file)


def _parse_cli_args(argv: list[str]) -> tuple[int, Path | None]:
    port = 8765
    ready_file: Path | None = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--port":
            if i + 1 >= len(argv) or not argv[i + 1].isdecimal():
                raise SystemExit("--port requires a non-negative integer (0 for ephemeral).")
            port = int(argv[i + 1])
            i += 2
        elif arg == "--ready-file":
            if i + 1 >= len(argv):
                raise SystemExit("--ready-file requires a path.")
            ready_file = Path(argv[i + 1]).resolve()
            i += 2
        elif arg.isdecimal() and i == 0:
            port = int(arg)
            i += 1
        else:
            raise SystemExit(f"Usage: {Path(__file__).name} [PORT | --port PORT] [--ready-file PATH]")
    if not 0 <= port <= 65535:
        raise SystemExit("Set DEMO_PORT / --port to a port between 0 and 65535.")
    return port, ready_file


def main(port: int, *, ready_file: Path | None = None) -> None:
    if not 0 <= port <= 65535:
        raise SystemExit("Set DEMO_PORT to a port between 0 and 65535.")
    with TemporaryDirectory(prefix="ara-demo-") as temp, chdir(temp):
        # The demo is a separate process. Keep trust, settings and user extensions disposable.
        os.environ.clear()
        os.environ.update(HOME=temp, ARA_CONFIG_DIR=str(Path(temp) / "config"), PYDANTIC_AI_NO_BANNER="1")
        runtime = demo_runtime(Path(temp) / "Workbench")
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
        bound_port = int(sock.getsockname()[1])
        print(
            f"Open http://127.0.0.1:{bound_port}/ and send catalog, show donut, show ticker or workbench.",
            flush=True,
        )
        config = uvicorn.Config(create_agui_app(runtime), host="127.0.0.1", port=bound_port, access_log=False)
        server = _ReadyUvicornServer(config, ready_file=ready_file, bound_port=bound_port)
        try:
            server.run(sockets=[sock])
        finally:
            sock.close()


if __name__ == "__main__":
    cli_port, cli_ready = _parse_cli_args(sys.argv[1:])
    main(cli_port, ready_file=cli_ready)
