"""HTTP handlers for persistent Module scopes, per-view `PageState`, and `autonomy_mode`."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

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
)
from ara.core.http.models import (
    AutonomyModeRequest,
    CanvasPresenceRequest,
    MountModuleRequest,
    PageStatePatchRequest,
    SurfaceActionRequest,
)
from ara.core.http.responses import (
    AutonomySnapshotResponse,
    ModuleSurfacesResponse,
    MountModuleResponse,
    PageStatePatchResponse,
    PageStateResponse,
    ThreadSurfacesProjectionResponse,
    model_json_response,
)
from ara.core.modules.state import module_scope_id

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


def _resolve_scope(raw_module_id: str) -> str:
    try:
        return module_scope_id(raw_module_id)
    except ValueError as exc:
        raise ApiError.detail(400, str(exc), ok=False) from exc


async def mount_module(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    module_id = str(request.path_params["module_id"])
    req = await parse_json_body(request, MountModuleRequest)
    with canvas_errors(default=400), map_errors((ValueError, 400), ok=False):
        descriptor, commit, created, loaded = await runtime.mount_module_template(
            module_id,
            template_name=req.template_name,
            data=req.data,
            recipe_params=req.recipe_params,
            wait_for_hydration=req.wait_for_hydration,
        )
    compatibility = (
        await runtime._recipes.check_recipe_compatibility(loaded.spec.recipes)
        if loaded.spec.recipes
        else []
    )
    projection = ThreadSurfacesProjectionResponse.model_validate(
        runtime.get_surface_state(descriptor.scope_id).to_client_projection()
    )
    response = MountModuleResponse(
        module=descriptor.to_wire(),
        tile_count=len(created),
        commit=commit.to_wire_value() if commit is not None else None,
        surfaces=projection,
        compatibility_warnings=compatibility or None,
    )
    return JSONResponse(
        {
            **response.model_dump(mode="json", by_alias=True, exclude={"compatibility_warnings"}),
            **({"compatibilityWarnings": response.compatibility_warnings} if response.compatibility_warnings else {}),
        }
    )


async def get_module_surfaces(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    scope_id = _resolve_scope(str(request.path_params["module_id"]))
    state = runtime.get_surface_state(scope_id, create_cache=False)
    return model_json_response(
        ModuleSurfacesResponse(
            scope_id=scope_id,
            surfaces=ThreadSurfacesProjectionResponse.model_validate(state.to_client_projection()),
            peers=[p.to_wire() for p in runtime._canvas_presence.peers(scope_id)],
        )
    )


async def module_surface_action(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    scope_id = _resolve_scope(str(request.path_params["module_id"]))
    req = await parse_json_body(request, SurfaceActionRequest)
    surface_ref = req.instance_id or req.surface_id or ""
    action_name = req.action_id or ""
    source_component_id = req.source_component_id or "root"
    context: dict[str, Any] = dict(req.payload)
    if req.action is not None:
        surface_ref = surface_ref or str(req.action.get("surfaceId") or "")
        action_name = action_name or str(req.action.get("name") or "")
        source_component_id = str(req.action.get("sourceComponentId") or source_component_id)
        if isinstance(req.action.get("context"), dict):
            context = dict(req.action["context"])
    if not surface_ref or not action_name:
        raise ApiError.detail(422, "instanceId/surfaceId and actionId are required.", ok=False)
    with canvas_errors(default=400), map_errors(
        (PermissionError, 403), (LookupError, 404), (RuntimeError, 409), (ValueError, 400), ok=False,
    ):
        result = await runtime.dispatch_model_surface_action(
            scope_id,
            surface_ref,
            action_name,
            label=req.label or action_name,
            payload=context,
            data_model=req.data_model,
            start_run=req.start_run,
            source_component_id=source_component_id,
            surface_id=req.surface_id,
            confirmed=req.confirmed,
            confirmation_token=req.confirmation_token,
            view_id=req.view_id,
            plan_digest=req.plan_digest,
        )
    return JSONResponse(result)


async def module_presence(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    scope_id = _resolve_scope(str(request.path_params["module_id"]))
    req = await parse_json_body(request, CanvasPresenceRequest)
    with canvas_errors(default=400):
        snapshot = runtime.update_canvas_presence(
            scope_id,
            active_page_id=req.active_page_id,
            focused_instance_id=req.focused_instance_id,
            client_id=req.client_id,
            client_kind=req.client_kind,
            leaving=req.leaving,
        )
    return JSONResponse({"ok": True, **snapshot})


async def get_page_state(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    scope_id = str(request.path_params["scope_id"])
    view_id = str(request.path_params["view_id"])
    snap = runtime._modules.page_states.get(scope_id, view_id)
    return model_json_response(
        PageStateResponse(page_state=snap.model_dump(mode="json", by_alias=True))
    )


async def patch_page_state(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    scope_id = str(request.path_params["scope_id"])
    view_id = str(request.path_params["view_id"])
    req = await parse_json_body(request, PageStatePatchRequest)
    with map_errors((PermissionError, 403), (ValueError, 400), ok=False):
        snap, delta = runtime._modules.page_states.patch(
            scope_id,
            view_id,
            patch=req.patch,
            deletes=req.deletes,
            writer=req.writer,
        )
    return model_json_response(
        PageStatePatchResponse(
            page_state=snap.model_dump(mode="json", by_alias=True),
            delta=delta.model_dump(mode="json", by_alias=True),
        )
    )


async def get_runtime_autonomy(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    del request
    return model_json_response(
        AutonomySnapshotResponse.model_validate(runtime._modules.autonomy.snapshot())
    )


async def put_runtime_autonomy(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    req = await parse_json_body(request, AutonomyModeRequest)
    with map_errors((PermissionError, 403), (ValueError, 400), ok=False):
        runtime._modules.autonomy.set_mode(req.mode)
    return model_json_response(
        AutonomySnapshotResponse.model_validate(runtime._modules.autonomy.snapshot())
    )


def canvas_modules_routes(ctx: ServerContext) -> list[Route]:
    return [
        Route("/modules/{module_id}/mount", api_endpoint(partial(mount_module, runtime=ctx.runtime)), methods=["POST"]),
        Route("/modules/{module_id}/surfaces", api_endpoint(partial(get_module_surfaces, runtime=ctx.runtime)), methods=["GET"]),
        Route("/modules/{module_id}/surface-action", api_endpoint(partial(module_surface_action, runtime=ctx.runtime)), methods=["POST"]),
        Route("/modules/{module_id}/presence", api_endpoint(partial(module_presence, runtime=ctx.runtime)), methods=["POST"]),
        Route("/scopes/{scope_id}/views/{view_id}/page-state", api_endpoint(partial(get_page_state, runtime=ctx.runtime)), methods=["GET"]),
        Route("/scopes/{scope_id}/views/{view_id}/page-state", api_endpoint(partial(patch_page_state, runtime=ctx.runtime)), methods=["PATCH"]),
        Route("/runtime/autonomy", api_endpoint(partial(get_runtime_autonomy, runtime=ctx.runtime)), methods=["GET"]),
        Route("/runtime/autonomy", api_endpoint(partial(put_runtime_autonomy, runtime=ctx.runtime)), methods=["PUT"]),
    ]
