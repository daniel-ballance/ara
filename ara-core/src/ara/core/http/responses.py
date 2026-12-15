"""Typed Pydantic response models for Ara's Canvas, Module, PageState, and Autonomy HTTP routes.

Shared wire key names are mechanically verified against `ara-ui/src/protocol/canvas.ts`
by `scripts/hygiene-check.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse


class _WireResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class ThreadSurfacesProjectionResponse(_WireResponse):
    """Direct wire projection returned by `GET /threads/{thread_id}/surfaces`."""

    schema_version: int = Field(alias="schemaVersion")
    thread_id: str = Field(alias="threadId")
    canvas_rev: int = Field(alias="canvasRev")
    layout: dict[str, Any]
    surfaces: list[dict[str, Any]]


class ModuleSurfacesResponse(_WireResponse):
    """Envelope returned by `GET /modules/{module_id}/surfaces`."""

    ok: Literal[True] = True
    scope_id: str = Field(alias="scopeId")
    surfaces: ThreadSurfacesProjectionResponse
    peers: list[dict[str, Any]] = Field(default_factory=list)


class MountModuleResponse(_WireResponse):
    """Envelope returned by `POST /modules/{module_id}/mount`."""

    ok: Literal[True] = True
    module: dict[str, Any]
    tile_count: int = Field(alias="tileCount")
    commit: dict[str, Any] | None = None
    surfaces: ThreadSurfacesProjectionResponse
    compatibility_warnings: list[dict[str, Any]] | None = Field(
        default=None, alias="compatibilityWarnings"
    )


class PageStateResponse(_WireResponse):
    """Envelope returned by `GET /scopes/{scope_id}/views/{view_id}/page-state`."""

    ok: Literal[True] = True
    page_state: dict[str, Any] = Field(alias="pageState")


class PageStatePatchResponse(_WireResponse):
    """Envelope returned by `PATCH /scopes/{scope_id}/views/{view_id}/page-state`."""

    ok: Literal[True] = True
    page_state: dict[str, Any] = Field(alias="pageState")
    delta: dict[str, Any]


class AutonomySnapshotResponse(_WireResponse):
    """Envelope returned by `GET/PUT /runtime/autonomy`."""

    ok: Literal[True] = True
    autonomy_mode: Literal["observe", "assist"] = Field(alias="autonomyMode")
    autonomy_ceiling: Literal["observe", "assist"] = Field(alias="autonomyCeiling")
    policy: dict[str, Any]


def model_json_response(
    model: BaseModel, *, status_code: int = 200, exclude_none: bool = False
) -> JSONResponse:
    """Serialize a validated Pydantic response model using its canonical camelCase aliases."""
    return JSONResponse(
        model.model_dump(mode="json", by_alias=True, exclude_none=exclude_none),
        status_code=status_code,
    )


def extract_surfaces_projection(payload: Any) -> dict[str, Any] | None:
    """Extract a `ThreadSurfacesProjection` dict from either a bare thread projection or module envelope."""
    if not isinstance(payload, Mapping):
        return None
    surfaces = payload.get("surfaces")
    if isinstance(surfaces, list):
        return dict(payload)
    if isinstance(surfaces, Mapping):
        return dict(surfaces)
    return None
