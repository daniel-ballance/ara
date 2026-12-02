"""Minimal Starlette AG-UI 1.0 HTTP SSE server exposing `AraRuntime` (`ara serve`).

Any AG-UI 1.0 client — including `ara tui --url http://127.0.0.1:8000/ag-ui` or
a future React/T3-style web UI — can connect over HTTP SSE, execute core plugin
commands, hot-reload plugins, and render A2UI surfaces and status chips.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from ag_ui.core import BaseEvent, RunAgentInput
from ag_ui.encoder import EventEncoder
from pydantic import BaseModel, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ara.core.session import AraRuntime


class CommandRequest(BaseModel):
    command: str


def create_agui_app(runtime: AraRuntime) -> Starlette:
    """Create a Starlette ASGI app serving `runtime` over AG-UI 1.0 SSE."""

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "model": runtime.model_label,
                "contextWindow": runtime.context_window,
                "permissionMode": runtime.permission_mode,
                "plugins": [p.model_dump(mode="json") for p in runtime.describe_plugins()],
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            }
        )

    async def agui_run(request: Request) -> Response:
        raw = await request.body()
        try:
            run_input = RunAgentInput.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)

        async def _sse() -> AsyncIterator[str]:
            async for ev in runtime.stream_run(run_input=run_input):
                yield encoder.encode(ev)

        return StreamingResponse(_sse(), media_type=encoder.get_content_type())

    async def run_command(request: Request) -> Response:
        raw = await request.body()
        try:
            cmd_req = CommandRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)

        async def _sse() -> AsyncIterator[str]:
            async for ev in runtime.execute_command(cmd_req.command):
                yield encoder.encode(ev)

        try:
            # Validate command existence eagerly so unknown commands return 404.
            cmd_name = cmd_req.command.strip().split(maxsplit=1)[0].lower()
            if cmd_name not in runtime.plugins.commands():
                return JSONResponse({"detail": f"Unknown command: {cmd_name}"}, status_code=404)
        except IndexError:
            return JSONResponse({"detail": "Empty command"}, status_code=400)

        return StreamingResponse(_sse(), media_type=encoder.get_content_type())

    async def reload_plugins(_request: Request) -> JSONResponse:
        result = runtime.reload_plugins()
        return JSONResponse(
            {
                **result.model_dump(mode="json"),
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            }
        )

    return Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/ag-ui", agui_run, methods=["POST"]),
            Route("/commands", run_command, methods=["POST"]),
            Route("/reload", reload_plugins, methods=["POST"]),
        ]
    )


def serve_agui(
    *,
    agent_name: str | None = None,
    model_override: str | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    permission_mode: str | None = None,
) -> None:
    """Load an Ara agent into `AraRuntime` and serve it via Uvicorn on `http://host:port/ag-ui`."""
    import os
    import uvicorn
    from typing import cast
    from pydantic_ai_harness.permissions import PermissionMode

    from ara._shims.main._spec import AGENTS_DIR
    from ara.main import load_agent
    from ara.settings import get_settings, load_dotenv_into_environ

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    settings = get_settings()
    resolved_agent = agent_name or settings.agent
    raw_mode = permission_mode or settings.tui.permission_mode
    if raw_mode not in ("full", "auto", "read-only"):
        raise ValueError(f"Invalid permission mode {raw_mode!r}; expected full, auto, or read-only.")

    spec_path = AGENTS_DIR / f"{resolved_agent}.yaml"
    if not spec_path.is_file():
        raise FileNotFoundError(f"Agent spec not found: {spec_path}")

    selected_model = model_override or settings.model
    agent = load_agent(spec_path, model=selected_model)
    runtime = AraRuntime(
        agent,
        model=selected_model,
        workspace_dir=Path.cwd().resolve(),
        permission_mode=cast(PermissionMode, raw_mode),
    )
    app = create_agui_app(runtime)
    uvicorn.run(app, host=host, port=port)
