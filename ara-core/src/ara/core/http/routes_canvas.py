"""Dynamic Canvas routes: surfaces, pages, templates, surface actions, and co-driving.

`/threads/{thread_id}/surfaces*`, `/threads/{thread_id}/surface-action`,
`/threads/{thread_id}/canvas/presence`, and `/canvases/templates*`.
"""

from __future__ import annotations

from typing import Any, Literal

from ag_ui.core import CustomEvent
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.http.common import (
    ApiError,
    ServerContext,
    api_endpoint,
    canvas_errors,
    map_errors,
    parse_json_body,
    surface_commit_wire,
    thread_id_param,
)
from ara.core.http.models import (
    ApplyCanvasTemplateRequest,
    CanvasPresenceRequest,
    CreateCanvasPageRequest,
    MoveTileToPageRequest,
    RenameCanvasPageRequest,
    ReorderCanvasPagesRequest,
    SaveCanvasTemplateRequest,
    SurfaceActionRequest,
    SurfaceArrangeRequest,
    SurfaceDataPatchRequest,
    SurfacePromoteRequest,
    SurfaceRestoreRequest,
)
from ara.core.protocol import NOTICE_EVENT_NAME


_APPLY_TEMPLATE_BAD_REQUEST = {"invalid_inputs": 400, "invalid_template_name": 400, "invalid_tile_selection": 400}


def _page_wire(page: Any) -> dict[str, Any]:
    return {"id": page.id, "title": page.title, "order": list(page.order)}


def build_canvas_routes(ctx: ServerContext) -> list[Route]:
    """Return Canvas surface, page, template, action, and co-drive routes."""
    runtime = ctx.runtime

    # ── Surfaces ─────────────────────────────────────────────────────────────

    @api_endpoint
    async def get_thread_surfaces_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request)
        return JSONResponse(
            runtime.get_surface_state(thread_id, create_cache=False).to_client_projection()
        )

    @api_endpoint
    async def promote_thread_surface_endpoint(request: Request) -> JSONResponse:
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

    @api_endpoint
    async def arrange_thread_surfaces_endpoint(request: Request) -> JSONResponse:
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

    @api_endpoint
    async def reset_thread_surfaces_layout_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request, require_json=True)
        with canvas_errors(default=404):
            commit = await runtime.user_reset_layout(thread_id)
        return JSONResponse({"ok": True, "commit": commit.to_wire_value()})

    @api_endpoint
    async def dismiss_thread_surface_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request)
        instance_id = request.path_params["instance_id"]
        with canvas_errors():
            commit, undo_token = await runtime.user_dismiss_surface(thread_id, instance_id)
        return JSONResponse(
            {"ok": True, "undoToken": undo_token, "commit": surface_commit_wire(commit)}
        )

    @api_endpoint
    async def restore_thread_surface_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request, require_json=True)
        instance_id = request.path_params["instance_id"]
        req = await parse_json_body(request, SurfaceRestoreRequest)
        with canvas_errors():
            commit, rec = await runtime.user_restore_surface(thread_id, instance_id, req.undo_token)
        return JSONResponse(
            {"ok": True, "instanceId": rec.instance_id, "commit": commit.to_wire_value()}
        )

    # ── Canvas Templates ─────────────────────────────────────────────────────

    async def list_canvas_templates_endpoint(request: Request) -> JSONResponse:
        query = request.query_params.get("query") or ""
        tag = request.query_params.get("tag") or None
        summaries, errors = runtime.list_canvas_templates(query=query, tag=tag)
        return JSONResponse(
            {
                "templates": [s.model_dump(mode="json", by_alias=True) for s in summaries],
                "errors": [e.model_dump(mode="json") for e in errors],
            }
        )

    @api_endpoint
    async def get_canvas_template_endpoint(request: Request) -> JSONResponse:
        with canvas_errors(default=400):
            loaded = runtime.get_canvas_template(request.path_params["name"])
        return JSONResponse({"template": loaded.to_detail_dict()})

    @api_endpoint
    async def delete_canvas_template_endpoint(request: Request) -> JSONResponse:
        name = request.path_params["name"]
        raw_scope = (request.query_params.get("scope") or "workspace").strip().lower()
        if raw_scope not in ("workspace", "user"):
            raise ApiError.detail(400, "scope must be 'workspace' or 'user'.")
        scope: Literal["workspace", "user"] = raw_scope  # type: ignore[assignment]
        with canvas_errors(default=400):
            deleted_path = runtime.delete_canvas_template(name=name, scope=scope)
        return JSONResponse({"ok": True, "deleted": True, "name": name, "scope": scope, "path": str(deleted_path)})

    @api_endpoint
    async def apply_thread_canvas_template_endpoint(request: Request) -> JSONResponse:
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
            )
        return JSONResponse(
            {
                "ok": True,
                "templateName": loaded.spec.name,
                "tileCount": len(created),
                "commit": commit.to_wire_value(),
            }
        )

    @api_endpoint
    async def save_thread_canvas_template_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request, require_json=True)
        req = await parse_json_body(request, SaveCanvasTemplateRequest)
        with canvas_errors(default=400, codes={"already_exists": 409}):
            saved = runtime.save_canvas_template(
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
            )
        return JSONResponse(saved, status_code=201)

    # ── Canvas Pages ─────────────────────────────────────────────────────────

    @api_endpoint
    async def create_thread_canvas_page_endpoint(request: Request) -> JSONResponse:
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

    @api_endpoint
    async def rename_thread_canvas_page_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request, require_json=True)
        page_id = request.path_params["page_id"]
        req = await parse_json_body(request, RenameCanvasPageRequest)
        with canvas_errors(default=400):
            commit, page = await runtime.user_rename_canvas_page(thread_id, page_id=page_id, title=req.title)
        return JSONResponse({"ok": True, "page": _page_wire(page), "commit": surface_commit_wire(commit)})

    @api_endpoint
    async def reorder_thread_canvas_pages_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request, require_json=True)
        req = await parse_json_body(request, ReorderCanvasPagesRequest)
        with canvas_errors():
            commit = await runtime.user_reorder_canvas_pages(
                thread_id,
                page_order=req.page_order,
                expected_layout_rev=req.expected_layout_rev,
            )
        return JSONResponse({"ok": True, "commit": surface_commit_wire(commit)})

    @api_endpoint
    async def remove_thread_canvas_page_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request)
        page_id = request.path_params["page_id"]
        move_tiles_to = request.query_params.get("moveTilesTo") or None
        with canvas_errors():
            commit = await runtime.user_remove_canvas_page(
                thread_id, page_id=page_id, move_tiles_to=move_tiles_to
            )
        return JSONResponse({"ok": True, "commit": commit.to_wire_value()})

    @api_endpoint
    async def move_thread_surface_page_endpoint(request: Request) -> JSONResponse:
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

    @api_endpoint
    async def thread_surface_action_endpoint(request: Request) -> JSONResponse:
        from a2ui.core.schema.v1_0 import A2uiRendererAction

        thread_id = thread_id_param(request, require_json=True)
        req = await parse_json_body(request, SurfaceActionRequest)

        source_component_id = req.source_component_id or "root"
        timestamp: str | None = None
        user_message: str | None = req.label or None
        context: dict[str, Any] = dict(req.payload)
        action_name = req.action_id or ""
        req_surface_id = req.surface_id or ""

        if req.action is not None:
            try:
                validated_act = A2uiRendererAction.model_validate(req.action)
            except ValidationError as exc:
                raise ApiError.detail(422, exc.errors()) from exc
            if req.surface_id is not None and req.surface_id != validated_act.surface_id:
                raise ApiError.detail(400, "Conflicting surface IDs.")
            action_name = validated_act.name
            req_surface_id = req_surface_id or validated_act.surface_id
            source_component_id = validated_act.source_component_id
            timestamp = validated_act.timestamp
            context = dict(validated_act.context or {})
            user_message = validated_act.user_message or req.label or None

        surface_ref = req.instance_id or req_surface_id
        if not surface_ref or not action_name:
            raise ApiError.detail(
                422, "instanceId/surfaceId and actionId (or canonical A2UI v1.0 action) are required."
            )

        state = runtime.get_surface_state(thread_id, create_cache=False)
        rec = state.get_active(surface_ref)
        if rec is None:
            raise ApiError.detail(
                404, f"Surface {surface_ref!r} is no longer active.", ok=False, code="not_found"
            )
        if (req.surface_id is not None or req.action is not None) and req_surface_id != rec.surface_id:
            raise ApiError.detail(400, "Surface ID does not match the active surface.")
        if rec.owner_kind == "extension":
            await runtime.start()
            try:
                runtime.verify_action(
                    rec.instance_id,
                    action_name,
                    source_component_id=source_component_id,
                    thread_id=thread_id,
                )
            except ValueError as exc:
                raise ApiError.detail(400, str(exc), ok=False) from exc
            except LookupError as exc:
                raise ApiError.detail(409, str(exc), ok=False, code="stale") from exc
            handler_error: str | None = None
            async for ev in runtime.dispatch_action(
                rec.instance_id,
                action_name,
                source_component_id=source_component_id,
                timestamp=timestamp,
                context=context,
                user_message=user_message,
                thread_id=thread_id,
            ):
                if (
                    isinstance(ev, CustomEvent)
                    and ev.name == NOTICE_EVENT_NAME
                    and isinstance(ev.value, dict)
                    and ev.value.get("level") == "error"
                ):
                    handler_error = str(ev.value.get("text") or "Extension action failed.")
            if handler_error is not None:
                return JSONResponse(
                    {"ok": False, "mode": "extension", "instanceId": rec.instance_id, "detail": handler_error},
                    status_code=500,
                )
            return JSONResponse({"ok": True, "mode": "extension", "instanceId": rec.instance_id})

        with map_errors((LookupError, 404), (RuntimeError, 409), (ValueError, 400), ok=False):
            result = await runtime.dispatch_model_surface_action(
                thread_id,
                rec.instance_id,
                action_name,
                label=user_message or action_name,
                payload=context,
                data_model=req.data_model,
                start_run=req.start_run,
                source_component_id=source_component_id,
                timestamp=timestamp,
                confirmed=req.confirmed,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
                permission_mode=req.permission_mode,
            )
        return JSONResponse(result)

    # ── Co-driving: viewport presence & path-level draft sync ────────────────

    @api_endpoint
    async def canvas_presence_endpoint(request: Request) -> JSONResponse:
        thread_id = thread_id_param(request, require_json=True)
        req = await parse_json_body(request, CanvasPresenceRequest)
        presence = runtime.update_canvas_presence(
            thread_id,
            active_page_id=req.active_page_id,
            focused_instance_id=req.focused_instance_id,
        )
        return JSONResponse({"ok": True, "presence": presence})

    @api_endpoint
    async def patch_surface_data_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        thread_id = thread_id_param(request, require_json=True)
        instance_id = str(request.path_params["instance_id"])
        req = await parse_json_body(request, SurfaceDataPatchRequest)
        if not req.patch:
            raise ApiError.detail(422, "`patch` must be a non-empty object.")
        try:
            commit, rec = await runtime.user_patch_surface_data(thread_id, instance_id, patch=req.patch)
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 400
            raise ApiError(status, {"ok": False, "code": exc.code, "detail": exc.message}) from exc
        return JSONResponse(
            {
                "ok": True,
                "instanceId": rec.instance_id,
                "contentRev": rec.content_rev,
                "commit": commit.to_wire_value(),
            }
        )

    surfaces = "/threads/{thread_id}/surfaces"
    return [
        Route("/canvases/templates", list_canvas_templates_endpoint, methods=["GET"]),
        Route("/canvases/templates/{name}", get_canvas_template_endpoint, methods=["GET"]),
        Route("/canvases/templates/{name}", delete_canvas_template_endpoint, methods=["DELETE"]),
        Route(surfaces, get_thread_surfaces_endpoint, methods=["GET"]),
        Route(f"{surfaces}/arrange", arrange_thread_surfaces_endpoint, methods=["POST"]),
        Route(f"{surfaces}/reset-layout", reset_thread_surfaces_layout_endpoint, methods=["POST"]),
        Route(f"{surfaces}/apply-template", apply_thread_canvas_template_endpoint, methods=["POST"]),
        Route(f"{surfaces}/save-template", save_thread_canvas_template_endpoint, methods=["POST"]),
        Route(f"{surfaces}/pages", create_thread_canvas_page_endpoint, methods=["POST"]),
        Route(f"{surfaces}/pages/reorder", reorder_thread_canvas_pages_endpoint, methods=["POST"]),
        Route(f"{surfaces}/pages/{{page_id}}", rename_thread_canvas_page_endpoint, methods=["PATCH"]),
        Route(f"{surfaces}/pages/{{page_id}}", remove_thread_canvas_page_endpoint, methods=["DELETE"]),
        Route(f"{surfaces}/{{instance_id}}/promote", promote_thread_surface_endpoint, methods=["POST"]),
        Route(f"{surfaces}/{{instance_id}}/move-page", move_thread_surface_page_endpoint, methods=["POST"]),
        Route(f"{surfaces}/{{instance_id}}/restore", restore_thread_surface_endpoint, methods=["POST"]),
        Route(f"{surfaces}/{{instance_id}}", dismiss_thread_surface_endpoint, methods=["DELETE"]),
        Route("/threads/{thread_id}/surface-action", thread_surface_action_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/canvas/presence", canvas_presence_endpoint, methods=["POST"]),
        Route(f"{surfaces}/{{instance_id}}/data", patch_surface_data_endpoint, methods=["PATCH"]),
    ]
