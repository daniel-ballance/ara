"""Multi-Project Hub routes (`/projects*`, `/fs/dirs`, `/p/{project_id}/*` reverse proxy).

Only mounted when `create_agui_app(..., hub=ProjectHub(...))` runs the primary workspace.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp

from ara.core.http.common import ApiError, ServerContext, api_endpoint, map_errors, parse_json_body
from ara.core.http.mcp_admin import validate_mcp_admin_request
from ara.core.http.models import AddProjectRequest, PatchProjectRequest
from ara.core.http.routes_runtime import agent_choices


def _authorize_bot_proxy(request: Request, project_id: str, bot_service: Any | None) -> None:
    if not project_id.startswith("bot-") or bot_service is None:
        return
    from ara.core.http.routes_bots import resolve_http_identity

    bot = bot_service.bots.get_by_project_id(project_id)
    if bot is not None and not bot_service.bots.can_user_access(
        resolve_http_identity(request, bot_service), bot
    ):
        raise ApiError.detail(403, "You do not have access to this bot.")


def build_project_routes(ctx: ServerContext) -> list[Route]:
    """Return Hub project registry, directory browser, and per-project proxy routes."""
    from ara.core.context_routes import context_response
    from ara.core.context_store import resolve_context_location
    from ara.core.projects import ProjectModeConflict, browse_directories, create_project
    from ara.core.sessions import SessionStore
    from ara.packages import discover_agent_specs

    hub = ctx.hub
    assert hub is not None

    async def list_projects_endpoint(_request: Request) -> JSONResponse:
        return JSONResponse({"primaryProjectId": hub.primary_id, "projects": hub.list_projects()})

    @api_endpoint
    async def add_project_endpoint(request: Request) -> JSONResponse:
        req = await parse_json_body(request, AddProjectRequest)
        with map_errors((ProjectModeConflict, 409), ((ValueError, OSError, TimeoutError), 400)):
            proj = await create_project(hub.registry, **req.model_dump())
        return JSONResponse(
            {
                "project": {
                    **proj.model_dump(mode="json"),
                    "baseUrl": f"/p/{proj.id}",
                    "workerStatus": "in-process" if proj.id == hub.primary_id else "stopped",
                },
                "projects": hub.list_projects(),
            },
            status_code=201,
        )

    @api_endpoint
    async def patch_project_endpoint(request: Request) -> JSONResponse:
        project_id = request.path_params["project_id"]
        req = await parse_json_body(request, PatchProjectRequest)
        previous = hub.registry.get(project_id)
        if previous is None:
            raise ApiError.detail(404, "Project not found.")
        if req.agent is not None and req.agent not in discover_agent_specs(Path(previous.path)):
            raise ApiError.detail(400, f"Unknown or untrusted agent: {req.agent}")
        with map_errors():
            proj = hub.registry.update(project_id, name=req.name, agent=req.agent, color=req.color)
        pending = (
            previous.agent != proj.agent and project_id != hub.primary_id
            and not await hub.drain_worker(project_id)
        )
        return JSONResponse({
            "project": proj.model_dump(mode="json"), "projects": hub.list_projects(),
            **({"workerRestartPending": True} if pending else {}),
        })

    @api_endpoint
    async def delete_project_endpoint(request: Request) -> JSONResponse:
        project_id = request.path_params["project_id"]
        with map_errors((ValueError, 409)):
            removed = hub.registry.remove(project_id, primary_id=hub.primary_id)
        if not removed:
            raise ApiError.detail(404, f"Project not found: {project_id}")
        await hub.stop_worker(project_id)
        return JSONResponse({"deleted": True, "projectId": project_id, "projects": hub.list_projects()})

    @api_endpoint
    async def wake_project_endpoint(request: Request) -> ASGIApp:
        project_id = request.path_params["project_id"]
        if project_id == hub.primary_id:
            return JSONResponse({"projectId": project_id, "workerStatus": "in-process"})
        with map_errors((FileNotFoundError, 404), (Exception, 502)):
            worker = await hub.ensure_worker(project_id, lease=True)

        async def respond(scope, receive, send):
            # Hold the worker lease until the response is fully sent.
            try:
                await JSONResponse({"projectId": project_id, "workerStatus": "running"})(scope, receive, send)
            finally:
                hub.release_worker_lease(worker)

        return respond

    @api_endpoint
    async def browse_dirs_endpoint(request: Request) -> JSONResponse:
        with map_errors((FileNotFoundError, 404), (PermissionError, 403)):
            listing = browse_directories(request.query_params.get("path") or None)
        return JSONResponse(listing)

    @api_endpoint
    async def hub_proxy_endpoint(request: Request) -> ASGIApp:
        project_id = request.path_params["project_id"]
        subpath = request.path_params.get("subpath") or ""
        _authorize_bot_proxy(request, project_id, ctx.bot_service)
        # The relay attaches its own worker bearer, so check the original caller.
        if request.method == "DELETE" and subpath.startswith("mcp/"):
            validate_mcp_admin_request(request, has_server_token=ctx.has_server_token)
        if subpath == "agents" or subpath == "context" or subpath.startswith("context/"):
            project = hub.registry.get(project_id) or (
                ctx.bot_service.lookup_hub_project(project_id) if ctx.bot_service else None
            )
            if project is None:
                return JSONResponse({"detail": "Project not found."}, status_code=404)
            workspace = Path(project.path)
            if subpath == "agents":
                return await asyncio.to_thread(agent_choices, None if project.is_scratch else workspace)
            return await context_response(
                request, subpath.removeprefix("context").lstrip("/"),
                lambda thread_id, create: resolve_context_location(
                    workspace, store=SessionStore(), mode=project.mode, scratch=project.is_scratch,
                    thread_id=thread_id, create=create,
                ),
            )
        return await hub.proxy_request(request, project_id=project_id, subpath=subpath)

    return [
        Route("/projects", list_projects_endpoint, methods=["GET"]),
        Route("/projects", add_project_endpoint, methods=["POST"]),
        Route("/projects/{project_id}", patch_project_endpoint, methods=["PATCH"]),
        Route("/projects/{project_id}", delete_project_endpoint, methods=["DELETE"]),
        Route("/projects/{project_id}/wake", wake_project_endpoint, methods=["POST"]),
        Route("/fs/dirs", browse_dirs_endpoint, methods=["GET"]),
        Route("/p/{project_id}/{subpath:path}", hub_proxy_endpoint, methods=["GET", "POST", "PATCH", "DELETE", "HEAD"]),
    ]
