"""Typed Pydantic result schemas for Dynamic Canvas & Query Recipe model tools."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class SurfaceToolResult(BaseModel):
    """Typed return schema for `render_surface`, `update_surface`, `promote_surface`, `remove_surface`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    instance_id: str | None = None
    surface_id: str | None = None
    placement: str | None = None
    page_id: str | None = None
    content_rev: int | None = None
    layout_rev: int | None = None
    current_content_rev: int | None = None
    current_layout_rev: int | None = None
    valid_component_ids: list[str] = Field(default_factory=list)
    active_tile_count: int | None = None
    max_tiles: int | None = None
    component_ids: list[str] = Field(default_factory=list)
    already_on_canvas: bool | None = None


class CanvasToolResult(BaseModel):
    """Typed return schema for `arrange_canvas`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    layout_rev: int | None = None
    current_layout_rev: int | None = None
    order: list[str] = Field(default_factory=list)


class CanvasReadResult(BaseModel):
    """Typed return schema for `read_canvas`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    canvas_rev: int = 0
    layout_rev: int = 0
    user_arranged: bool = False
    total_canvas_tiles: int = 0
    pages: list[dict[str, Any]] = Field(default_factory=list)
    tiles: list[dict[str, Any]] = Field(default_factory=list)
    recent_inline: list[dict[str, Any]] = Field(default_factory=list)
    surface: dict[str, Any] | None = None


class CanvasPageToolResult(BaseModel):
    """Typed return schema for `manage_canvas_pages`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    action: str | None = None
    page_id: str | None = None
    layout_rev: int | None = None
    pages: list[dict[str, Any]] = Field(default_factory=list)


class SurfaceActionTestResult(BaseModel):
    """Typed dry-run return schema for `test_surface_action`."""

    ok: bool
    mode: Literal["code", "code+prompt", "prompt"] | None = None
    handled: bool = False
    data_model: dict[str, Any] | None = None
    title: str | None = None
    message: str | None = None
    prompt: str | None = None
    valid_update: bool = True
    error: str | None = None


class CanvasTemplateSearchResult(BaseModel):
    """Typed return schema for `search_canvas_templates`."""

    ok: bool = True
    templates: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class CanvasTemplateDescribeResult(BaseModel):
    """Typed return schema for `describe_canvas_template`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    template: dict[str, Any] | None = None


class CanvasTemplateApplyResult(BaseModel):
    """Typed return schema for `apply_canvas_template`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    template_name: str | None = None
    mode: str | None = None
    layout_rev: int | None = None
    tiles: list[dict[str, Any]] = Field(default_factory=list)


class CanvasTemplateSaveResult(BaseModel):
    """Typed return schema for `save_canvas_template`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    name: str | None = None
    kind: Literal["template", "live_module", "snapshot"] | None = None
    scope: str | None = None
    path: str | None = None
    tile_count: int | None = None
    recipe_count: int = 0
    skipped_extension_tiles: list[str] = Field(default_factory=list)


class QueryRecipeRunResult(BaseModel):
    """Typed return schema for `run_query_recipe`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    recipe_name: str | None = None
    as_of: str | None = None
    last_complete_as_of: str | None = None
    degraded: bool = False
    output: Any = None
    error: str | None = None
