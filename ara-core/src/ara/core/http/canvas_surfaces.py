"""Canvas surfaces HTTP handlers."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING


from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.http.common import (
    ServerContext,
    api_endpoint,
    canvas_errors,
    parse_json_body,
    surface_commit_wire,
    thread_id_param,
)
from ara.core.http.models import (
    SurfaceArrangeRequest,
    SurfacePromoteRequest,
    SurfaceRestoreRequest,
)
from ara.core.http.responses import (
    ThreadSurfacesProjectionResponse,
    model_json_response,
)


if TYPE_CHECKING:
    from ara.core.session import AraRuntime


async def get_thread_surfaces(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request)
    projection = runtime.get_surface_state(thread_id, create_cache=False).to_client_projection()
    return model_json_response(ThreadSurfacesProjectionResponse.model_validate(projection))

async def promote_thread_surface(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    instance_id = request.path_params["instance_id"]
    req = await parse_json_body(request, SurfacePromoteRequest, optional=True) or SurfacePromoteRequest()
    with canvas_errors():
        commit, rec = await runtime.user_promote_surface(
            thread_id,
            instance_id,
            expected_layout_rev=req.expected_layout_rev,
            size=req.size,
            page_id=req.page_id,
            page_title=req.page_title,
        )
    return JSONResponse(
        {"ok": True, "instanceId": rec.instance_id, "commit": surface_commit_wire(commit)}
    )

async def arrange_thread_surfaces(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    req = await parse_json_body(request, SurfaceArrangeRequest)
    with canvas_errors():
        commit = await runtime.user_arrange_canvas(
            thread_id,
            expected_layout_rev=req.expected_layout_rev,
            order=req.order,
            sizes=req.sizes,
            page_id=req.page_id,
            move_tiles=req.move_tiles,
        )
    return JSONResponse({"ok": True, "commit": surface_commit_wire(commit)})

async def reset_thread_surfaces_layout(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    with canvas_errors(default=404):
        commit = await runtime.user_reset_layout(thread_id)
    return JSONResponse({"ok": True, "commit": commit.to_wire_value()})

async def dismiss_thread_surface(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request)
    instance_id = request.path_params["instance_id"]
    with canvas_errors():
        commit, undo_token = await runtime.user_dismiss_surface(thread_id, instance_id)
    return JSONResponse(
        {"ok": True, "undoToken": undo_token, "commit": surface_commit_wire(commit)}
    )

async def restore_thread_surface(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    instance_id = request.path_params["instance_id"]
    req = await parse_json_body(request, SurfaceRestoreRequest)
    with canvas_errors():
        commit, rec = await runtime.user_restore_surface(thread_id, instance_id, req.undo_token)
    return JSONResponse(
        {"ok": True, "instanceId": rec.instance_id, "commit": commit.to_wire_value()}
    )

# ── Canvas Templates ─────────────────────────────────────────────────────


def canvas_surfaces_routes(ctx: ServerContext) -> tuple[list[Route], list[Route]]:
    surfaces = "/threads/{thread_id}/surfaces"
    return [
        Route(surfaces, api_endpoint(partial(get_thread_surfaces, runtime=ctx.runtime)), methods=["GET"]),
        Route(f"{surfaces}/arrange", api_endpoint(partial(arrange_thread_surfaces, runtime=ctx.runtime)), methods=["POST"]),
        Route(f"{surfaces}/reset-layout", api_endpoint(partial(reset_thread_surfaces_layout, runtime=ctx.runtime)), methods=["POST"]),
    ], [
        Route(f"{surfaces}/{{instance_id}}/promote", api_endpoint(partial(promote_thread_surface, runtime=ctx.runtime)), methods=["POST"]),
        Route(f"{surfaces}/{{instance_id}}/restore", api_endpoint(partial(restore_thread_surface, runtime=ctx.runtime)), methods=["POST"]),
        Route(f"{surfaces}/{{instance_id}}", api_endpoint(partial(dismiss_thread_surface, runtime=ctx.runtime)), methods=["DELETE"]),
    ]
