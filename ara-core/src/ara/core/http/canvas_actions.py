"""Canvas actions HTTP handlers."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from typing import Any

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
    thread_id_param,
)
from ara.core.http.models import (
    CanvasPresenceRequest,
    SurfaceActionRequest,
    SurfaceDataPatchRequest,
)
from ara.core.protocol import NOTICE_EVENT_NAME


if TYPE_CHECKING:
    from ara.core.session import AraRuntime


async def thread_surface_action(request: Request, *, runtime: AraRuntime) -> JSONResponse:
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

    confirming = req.confirmed or req.confirmation_token is not None
    supplied_surface_id = req_surface_id if req.surface_id is not None or req.action is not None else None
    rec = None if confirming else runtime.get_surface_state(thread_id, create_cache=False).get_active(surface_ref)
    if rec is None and not confirming:
        raise ApiError.detail(
            404, f"Surface {surface_ref!r} is no longer active.", ok=False, code="not_found"
        )
    if rec is not None and supplied_surface_id is not None and supplied_surface_id != rec.surface_id:
        raise ApiError.detail(400, "Surface ID does not match the active surface.")
    if rec is not None and rec.owner_kind == "extension":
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

    with canvas_errors(default=400), map_errors(
        (PermissionError, 403), (LookupError, 404), (RuntimeError, 409), (ValueError, 400), ok=False,
    ):
        result = await runtime.dispatch_model_surface_action(
            thread_id,
            rec.instance_id if rec is not None else surface_ref,
            action_name,
            label=user_message or action_name,
            payload=context,
            data_model=req.data_model,
            start_run=req.start_run,
            source_component_id=source_component_id,
            timestamp=timestamp,
            surface_id=supplied_surface_id,
            confirmed=req.confirmed,
            confirmation_token=req.confirmation_token,
            view_id=req.view_id,
            plan_digest=req.plan_digest,
            model=req.model,
            reasoning_effort=req.reasoning_effort,
            permission_mode=req.permission_mode,
        )
    return JSONResponse(result)


async def canvas_presence(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    thread_id = thread_id_param(request, require_json=True)
    req = await parse_json_body(request, CanvasPresenceRequest)
    with canvas_errors(default=400):
        snapshot = runtime.update_canvas_presence(
            thread_id, active_page_id=req.active_page_id, focused_instance_id=req.focused_instance_id,
            client_id=req.client_id, client_kind=req.client_kind, leaving=req.leaving,
        )
    return JSONResponse({"ok": True, **snapshot})

async def patch_surface_data(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    from ara.core.canvas import CanvasError

    thread_id = thread_id_param(request, require_json=True)
    instance_id = str(request.path_params["instance_id"])
    req = await parse_json_body(request, SurfaceDataPatchRequest)
    if not (req.patch or req.deletes):
        raise ApiError.detail(422, "At least one assignment or deletion is required.")
    try:
        commit, rec = await runtime.user_patch_surface_data(
            thread_id, instance_id, patch=req.patch, deletes=req.deletes,
        )
    except CanvasError as exc:
        status = 404 if exc.code == "not_found" else 400
        raise ApiError(status, {"ok": False, "code": exc.code, "detail": exc.message}) from exc
    return JSONResponse(
        {
            "ok": True,
            "instanceId": rec.instance_id,
            "contentRev": rec.content_rev,
            "clientMutationId": req.client_mutation_id,
            "commit": commit.to_wire_value(),
        }
    )


def canvas_actions_routes(ctx: ServerContext) -> list[Route]:
    surfaces = "/threads/{thread_id}/surfaces"
    return [
        Route("/threads/{thread_id}/surface-action", api_endpoint(partial(thread_surface_action, runtime=ctx.runtime)), methods=["POST"]),
        Route("/threads/{thread_id}/canvas/presence", api_endpoint(partial(canvas_presence, runtime=ctx.runtime)), methods=["POST"]),
        Route(f"{surfaces}/{{instance_id}}/data", api_endpoint(partial(patch_surface_data, runtime=ctx.runtime)), methods=["PATCH"]),
    ]
