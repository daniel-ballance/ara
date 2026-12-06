"""Canvas templates HTTP handlers."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING

from typing import Literal

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.http.common import (
    ApiError,
    ServerContext,
    api_endpoint,
    canvas_errors,
    parse_json_body,
    thread_id_param,
)
from ara.core.http.models import (
    ApplyCanvasTemplateRequest,
    SaveCanvasTemplateRequest,
)


_APPLY_TEMPLATE_BAD_REQUEST = {"invalid_inputs": 400, "invalid_template_name": 400, "invalid_tile_selection": 400}


if TYPE_CHECKING:
    from ara.core.session import AraRuntime


async def list_canvas_templates(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    query = request.query_params.get("query") or ""
    tag = request.query_params.get("tag") or None
    summaries, errors = runtime.list_canvas_templates(query=query, tag=tag)
    return JSONResponse(
        {
            "templates": [s.model_dump(mode="json", by_alias=True) for s in summaries],
            "errors": [e.model_dump(mode="json") for e in errors],
        }
    )

async def get_canvas_template(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    with canvas_errors(default=400):
        loaded = runtime.get_canvas_template(request.path_params["name"])
    return JSONResponse({"template": loaded.to_detail_dict()})

async def delete_canvas_template(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    name = request.path_params["name"]
    raw_scope = (request.query_params.get("scope") or "workspace").strip().lower()
    if raw_scope not in ("workspace", "user"):
        raise ApiError.detail(400, "scope must be 'workspace' or 'user'.")
    scope: Literal["workspace", "user"] = raw_scope  # type: ignore[assignment]
    with canvas_errors(default=400):
        deleted_path = await asyncio.to_thread(runtime.delete_canvas_template, name=name, scope=scope)
    return JSONResponse({"ok": True, "deleted": True, "name": name, "scope": scope, "path": str(deleted_path)})

async def apply_thread_canvas_template(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    req = await parse_json_body(request, ApplyCanvasTemplateRequest)
    with canvas_errors(codes=_APPLY_TEMPLATE_BAD_REQUEST):
        commit, created, loaded = await runtime.apply_canvas_template(
            thread_id,
            name=req.name,
            actor="user",
            data=req.data,
            mode=req.mode,
            tile_ids=req.tile_ids,
            page_id=req.page_id,
            page_title=req.page_title,
            reveal_hint="user",
            only_if_pristine=req.only_if_pristine,
        )
    if commit is None:
        return JSONResponse({"ok": True, "skipped": True, "reason": "not_pristine"})
    return JSONResponse(
        {
            "ok": True,
            "templateName": loaded.spec.name,
            "tileCount": len(created),
            "commit": commit.to_wire_value(),
        }
    )

async def save_thread_canvas_template(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    req = await parse_json_body(request, SaveCanvasTemplateRequest)
    with canvas_errors(default=400, codes={"already_exists": 409}):
        saved = await runtime.save_canvas_template(
            thread_id,
            name=req.name,
            title=req.title,
            description=req.description,
            tags=req.tags,
            scope=req.scope,
            tile_ids=req.tile_ids,
            page_id=req.page_id,
            include_data=req.include_data,
            default_mode=req.default_mode,
            prompt_hint=req.prompt_hint,
            inputs_schema=req.inputs_schema,
            overwrite=req.overwrite,
            operator_reviewed=req.operator_reviewed,
        )
    return JSONResponse(saved, status_code=201)


def canvas_templates_routes(ctx: ServerContext) -> tuple[list[Route], list[Route]]:
    surfaces = "/threads/{thread_id}/surfaces"
    return [
        Route("/canvases/templates", api_endpoint(partial(list_canvas_templates, runtime=ctx.runtime)), methods=["GET"]),
        Route("/canvases/templates/{name}", api_endpoint(partial(get_canvas_template, runtime=ctx.runtime)), methods=["GET"]),
        Route("/canvases/templates/{name}", api_endpoint(partial(delete_canvas_template, runtime=ctx.runtime)), methods=["DELETE"]),
    ], [
        Route(f"{surfaces}/apply-template", api_endpoint(partial(apply_thread_canvas_template, runtime=ctx.runtime)), methods=["POST"]),
        Route(f"{surfaces}/save-template", api_endpoint(partial(save_thread_canvas_template, runtime=ctx.runtime)), methods=["POST"]),
        Route("/threads/{thread_id}/canvas/templates/apply", api_endpoint(partial(apply_thread_canvas_template, runtime=ctx.runtime)), methods=["POST"]),
    ]
