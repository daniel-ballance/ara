"""Minimal Starlette AG-UI 1.0 HTTP SSE server exposing `AraRuntime` (`ara serve`).

Any AG-UI 1.0 client — including `ara tui --url http://127.0.0.1:8000/ag-ui` or
a future React/T3-style web UI — can connect over HTTP SSE, execute core plugin
commands, hot-reload plugins, and render A2UI surfaces and status chips.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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
from ara.telemetry import (
    OTelASGIMiddleware,
    configure_telemetry,
    flush_telemetry,
    shutdown_telemetry,
)


class CommandRequest(BaseModel):
    command: str


class ModelSwitchRequest(BaseModel):
    model: str


def create_agui_app(runtime: AraRuntime) -> Any:
    """Create a Starlette ASGI app wrapped in pure ASGI OTel middleware serving `runtime`."""

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "threadId": runtime.thread_id,
                "model": runtime.model_label,
                "contextWindow": runtime.context_window,
                "permissionMode": runtime.permission_mode,
                "plugins": [p.model_dump(mode="json") for p in runtime.describe_plugins()],
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            }
        )

    async def list_sessions_endpoint(request: Request) -> JSONResponse:
        all_ws = request.query_params.get("all", "").lower() in ("1", "true", "yes")
        sessions = runtime.list_sessions(all_workspaces=all_ws)
        return JSONResponse(
            {"sessions": [s.model_dump(mode="json") for s in sessions]}
        )

    async def resume_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        try:
            summary, snapshot = runtime.resume_session(session_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "summary": summary.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
            }
        )

    async def list_models_endpoint(_request: Request) -> JSONResponse:
        models = await runtime.discover_models()
        return JSONResponse(
            {
                "active": runtime.model_label,
                "models": [m.model_dump(mode="json") for m in models],
            }
        )

    async def switch_model_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        try:
            req = ModelSwitchRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            label = runtime.set_model(req.model)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "model": label,
                "contextWindow": runtime.context_window,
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
            stream = runtime.stream_run(run_input=run_input)
            try:
                async for ev in stream:
                    yield encoder.encode(ev)
            finally:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()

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
            stream = runtime.execute_command(cmd_req.command)
            try:
                async for ev in stream:
                    yield encoder.encode(ev)
            finally:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()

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

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await runtime.aclose()
            flush_telemetry()

    starlette_app = Starlette(
        lifespan=_lifespan,
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/ag-ui", agui_run, methods=["POST"]),
            Route("/commands", run_command, methods=["POST"]),
            Route("/reload", reload_plugins, methods=["POST"]),
            Route("/sessions", list_sessions_endpoint, methods=["GET"]),
            Route("/sessions/{session_id}/resume", resume_session_endpoint, methods=["POST"]),
            Route("/models", list_models_endpoint, methods=["GET"]),
            Route("/model", switch_model_endpoint, methods=["POST"]),
        ],
    )
    return OTelASGIMiddleware(starlette_app)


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

    configure_telemetry(service_name="ara-core", settings=settings.telemetry)
    try:
        selected_model = model_override or settings.model
        agent = load_agent(spec_path, model=selected_model)
        runtime = AraRuntime(
            agent,
            model=selected_model,
            workspace_dir=Path.cwd().resolve(),
            permission_mode=cast(PermissionMode, raw_mode),
            enable_persistence=True,
        )
        app = create_agui_app(runtime)
        uvicorn.run(app, host=host, port=port)
    finally:
        shutdown_telemetry()
