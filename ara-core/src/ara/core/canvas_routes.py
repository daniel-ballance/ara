"""Modular Starlette HTTP routes for Canvas co-driving (presence & path-level draft sync).

Kept separate from `server.py` so new Canvas endpoints stay small, readable,
and easy to maintain.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.canvas import CanvasError

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class CanvasPresenceRequest(BaseModel):
    """Fire-and-forget viewport presence update sent by Web/TUI clients."""

    model_config = ConfigDict(populate_by_name=True)

    active_page_id: str | None = Field(default=None, alias="activePageId")
    focused_instance_id: str | None = Field(default=None, alias="focusedInstanceId")


class SurfaceDataPatchRequest(BaseModel):
    """Path-level JSON-pointer leaf patch `{ "/path": value }` for user draft edits."""

    model_config = ConfigDict(populate_by_name=True)

    patch: dict[str, Any] = Field(default_factory=dict)


def build_canvas_co_drive_routes(
    runtime: AraRuntime,
    *,
    require_json_content_type: Callable[[Request], JSONResponse | None],
    validate_thread_id_param: Callable[[Request], tuple[str | None, JSONResponse | None]],
) -> list[Route]:
    """Return Starlette routes for Canvas viewport presence and path-level draft patching."""

    async def canvas_presence_endpoint(request: Request) -> JSONResponse:
        ct_err = require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        try:
            req = CanvasPresenceRequest.model_validate_json(await request.body())
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        presence = runtime.update_canvas_presence(
            thread_id,
            active_page_id=req.active_page_id,
            focused_instance_id=req.focused_instance_id,
        )
        return JSONResponse({"ok": True, "presence": presence})

    async def patch_surface_data_endpoint(request: Request) -> JSONResponse:
        ct_err = require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        instance_id = str(request.path_params["instance_id"])
        try:
            req = SurfaceDataPatchRequest.model_validate_json(await request.body())
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        if not req.patch:
            return JSONResponse({"detail": "`patch` must be a non-empty object."}, status_code=422)
        try:
            commit, rec = await runtime.user_patch_surface_data(
                thread_id,
                instance_id,
                patch=req.patch,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 400
            return JSONResponse({"ok": False, "code": exc.code, "detail": exc.message}, status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "instanceId": rec.instance_id,
                "contentRev": rec.content_rev,
                "commit": commit.to_wire_value(),
            }
        )

    return [
        Route("/threads/{thread_id}/canvas/presence", canvas_presence_endpoint, methods=["POST"]),
        Route(
            "/threads/{thread_id}/surfaces/{instance_id}/data",
            patch_surface_data_endpoint,
            methods=["PATCH"],
        ),
    ]
