"""Canvas pages HTTP handlers."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from typing import Any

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
    CreateCanvasPageRequest,
    MoveTileToPageRequest,
    RenameCanvasPageRequest,
    ReorderCanvasPagesRequest,
)


def _page_wire(page: Any) -> dict[str, Any]:
    return {"id": page.id, "title": page.title, "order": list(page.order)}


if TYPE_CHECKING:
    from ara.core.session import AraRuntime


async def create_thread_canvas_page(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    req = await parse_json_body(request, CreateCanvasPageRequest)
    # Creating a page never reports `not_found`; conflicts are 409, everything else 400.
    with canvas_errors(not_found=400, default=400, codes={"already_exists": 409, "page_limit_reached": 409}):
        commit, page = await runtime.user_create_canvas_page(
            thread_id,
            title=req.title,
            page_id=req.page_id,
            after_page_id=req.after_page_id,
        )
    return JSONResponse(
        {"ok": True, "page": _page_wire(page), "commit": commit.to_wire_value()},
        status_code=201,
    )

async def rename_thread_canvas_page(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    page_id = request.path_params["page_id"]
    req = await parse_json_body(request, RenameCanvasPageRequest)
    with canvas_errors(default=400):
        commit, page = await runtime.user_rename_canvas_page(thread_id, page_id=page_id, title=req.title)
    return JSONResponse({"ok": True, "page": _page_wire(page), "commit": surface_commit_wire(commit)})

async def reorder_thread_canvas_pages(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    req = await parse_json_body(request, ReorderCanvasPagesRequest)
    with canvas_errors():
        commit = await runtime.user_reorder_canvas_pages(
            thread_id,
            page_order=req.page_order,
            expected_layout_rev=req.expected_layout_rev,
        )
    return JSONResponse({"ok": True, "commit": surface_commit_wire(commit)})

async def remove_thread_canvas_page(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request)
    page_id = request.path_params["page_id"]
    move_tiles_to = request.query_params.get("moveTilesTo") or None
    with canvas_errors():
        commit = await runtime.user_remove_canvas_page(
            thread_id, page_id=page_id, move_tiles_to=move_tiles_to
        )
    return JSONResponse({"ok": True, "commit": commit.to_wire_value()})

async def move_thread_surface_page(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    instance_id = request.path_params["instance_id"]
    req = await parse_json_body(request, MoveTileToPageRequest)
    with canvas_errors():
        commit, rec = await runtime.user_move_tile_to_page(
            thread_id,
            surface_ref=instance_id,
            target_page_id=req.target_page_id,
            target_page_title=req.target_page_title,
        )
    return JSONResponse(
        {
            "ok": True,
            "instanceId": rec.instance_id,
            "pageId": rec.page_id,
            "commit": surface_commit_wire(commit),
        }
    )

# ── Surface Actions (human clicks on Canvas/inline tiles) ────────────────


def canvas_pages_routes(ctx: ServerContext) -> tuple[list[Route], Route]:
    surfaces = "/threads/{thread_id}/surfaces"
    move = Route(f"{surfaces}/{{instance_id}}/move-page", api_endpoint(partial(move_thread_surface_page, runtime=ctx.runtime)), methods=["POST"])
    return [
        Route(f"{surfaces}/pages", api_endpoint(partial(create_thread_canvas_page, runtime=ctx.runtime)), methods=["POST"]),
        Route(f"{surfaces}/pages/reorder", api_endpoint(partial(reorder_thread_canvas_pages, runtime=ctx.runtime)), methods=["POST"]),
        Route(f"{surfaces}/pages/{{page_id}}", api_endpoint(partial(rename_thread_canvas_page, runtime=ctx.runtime)), methods=["PATCH"]),
        Route(f"{surfaces}/pages/{{page_id}}", api_endpoint(partial(remove_thread_canvas_page, runtime=ctx.runtime)), methods=["DELETE"]),
    ], move
