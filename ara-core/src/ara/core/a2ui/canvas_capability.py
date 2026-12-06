"""Per-run Dynamic Canvas `CanvasCapability` and its typed tool result schemas."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import InstructionPart
from pydantic_ai.toolsets import FunctionToolset

from ara.core.a2ui.events import CanvasCommitEvent
from ara.core.a2ui.instructions import _A2UI_DESIGN_AND_CATALOG_RULES
from ara.core.a2ui_catalog import (
    UIComponentDescribeResult,
    UIComponentSearchResult,
    describe_ui_components,
    search_ui_components,
)

if TYPE_CHECKING:
    from ara.core.canvas import CanvasCommit, TranscriptAnchor


_OUTER_TOOL_CALL_ID_VAR: ContextVar[str | None] = ContextVar("ara_outer_tool_call_id", default=None)

_OUTER_CALL_ORDINAL_VAR: ContextVar[list[int] | None] = ContextVar("ara_outer_call_ordinal", default=None)


def _build_canvas_instructions() -> str:
    return (
        "You have Dynamic Canvas & A2UI v1.0 tools (`render_surface`, `update_surface`, "
        "`promote_surface`, `arrange_canvas`, `manage_canvas_pages`, `remove_surface`, `read_canvas`, "
        "`search_ui_components`, `describe_ui_components`, "
        "`search_canvas_templates`, `describe_canvas_template`, `apply_canvas_template`, "
        "`save_canvas_template`). Prefer A2UI surfaces over walls of text "
        "whenever charts, maps, diagrams, tables, KPIs, or interactive controls make the answer "
        "clearer—don't wait for the user to ask for specific components or ask permission just to "
        "choose a layout.\n"
        "Where to interact and render:\n"
        "- **Blocking mid-turn questions:** Use `ask_user` (pauses the turn and cleans up once "
        "answered)—do NOT use inline A2UI for blocking questions.\n"
        "- `target=\"inline\"`: quick, single-glance views or one-shot confirmations/actions anchored "
        "in chat. Frozen once rendered (cannot be updated in place; may only be promoted to Canvas "
        "or removed via `remove_surface` if superseded).\n"
        "- `target=\"canvas\"`: multi-view, dense, or living workspaces beside chat—dashboards, maps, "
        "tabbed views, sortable tables, diagrams, multi-step checklists, interactive calculators, or "
        "anything you will revise across turns or want visible while chat scrolls. Revise existing "
        "Canvas tiles with `update_surface` instead of spawning duplicates, and pick tile `size` to "
        "match density (`compact` for KPIs/status, `normal` default, `wide` for charts, maps, tables, "
        "or side-by-side panels). Moving from Canvas back to chat is not allowed.\n"
        "- **Multi-page Canvases:** Organize multi-view boards into named pages by passing `page_id` "
        "(and optional `page_title`) on `render_surface` / `promote_surface` (auto-creates new pages), "
        "or use `manage_canvas_pages` to create, rename, reorder, remove pages, or move tiles between "
        "pages. Omit `page_id` for simple single-page Canvases.\n"
        "- **Canvas templates:** When a saved Canvas template fits the user's request (listed in the "
        "manifest or found via `search_canvas_templates`), call `describe_canvas_template(name)` and "
        "`apply_canvas_template(name, data=..., mode=...)` (`replace`, `append`, or `new_page`) instead "
        "of rebuilding layout from scratch; soup-to-nuts templates (`readyOutOfBox=true`) can be shown "
        "with zero `data`. When the user asks to save a Canvas for reuse, call `save_canvas_template`.\n"
        "- **MCP tool bindings (`tool_bindings`):** Bind button action names directly to active MCP tools "
        "(`{action_name: {tool, input_map?, result_path?, loading_path?, error_path?, on_load?, refresh_on?, mirror?}}`). "
        "Human clicks invoke the MCP tool directly (0 LLM tokens), and when you call that MCP tool, "
        "the bound Canvas tile mirrors inputs, running state, and results live.\n"
        "- In `update_surface`, pass `components` to upsert components by `id`, `remove_component_ids` "
        "to delete non-root components, `data_model` to replace the dataModel, or `data_model_path` "
        "+ `data_model_value` (`null` deletes the path).\n"
        f"{_A2UI_DESIGN_AND_CATALOG_RULES}"
    )


_CANVAS_INSTRUCTIONS = _build_canvas_instructions()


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
    scope: str | None = None
    path: str | None = None
    tile_count: int | None = None
    skipped_extension_tiles: list[str] = Field(default_factory=list)


class CanvasToolBackend(Protocol):
    """Per-thread Canvas operations that `CanvasCapability`'s model tools dispatch to.

    One object (built by `ara.core.runtime.canvas_tools.build_canvas_capability`) replaces
    the former 14 loose callbacks. Mutating operations return `(result, commit)`; when
    `commit` is not `None` the capability re-emits it as an already-journaled
    `CanvasCommitEvent` on the active AG-UI stream.
    """

    def turn_index(self) -> int: ...

    def manifest(self) -> str: ...

    async def render(self, **kwargs: Any) -> tuple[SurfaceToolResult, CanvasCommit | None]: ...

    async def update(self, **kwargs: Any) -> tuple[SurfaceToolResult, CanvasCommit | None]: ...

    async def promote(self, **kwargs: Any) -> tuple[SurfaceToolResult, CanvasCommit | None]: ...

    async def arrange(self, **kwargs: Any) -> tuple[CanvasToolResult, CanvasCommit | None]: ...

    async def remove(self, **kwargs: Any) -> tuple[SurfaceToolResult, CanvasCommit | None]: ...

    async def read(self, **kwargs: Any) -> CanvasReadResult: ...

    async def test_action(self, **kwargs: Any) -> SurfaceActionTestResult: ...

    async def manage_pages(self, **kwargs: Any) -> tuple[CanvasPageToolResult, CanvasCommit | None]: ...

    async def search_templates(self, **kwargs: Any) -> CanvasTemplateSearchResult: ...

    async def describe_template(self, **kwargs: Any) -> CanvasTemplateDescribeResult: ...

    async def apply_template(self, **kwargs: Any) -> tuple[CanvasTemplateApplyResult, CanvasCommit | None]: ...

    async def save_template(self, **kwargs: Any) -> CanvasTemplateSaveResult: ...


def _backend_view(method: str) -> Any:
    """Expose `backend.<method>` as a read-only attribute (e.g. `cap.on_render(...)`)."""
    return property(lambda self: getattr(self.backend, method))


@dataclass(kw_only=True)
class CanvasCapability(AbstractCapability[Any]):
    """Per-run Pydantic AI capability exposing Dynamic Canvas tools + dynamic manifest.

    Instantiated per run so each thread gets isolated state, outer `run_code`
    anchoring, and cache-friendly `InstructionPart(..., on_change="append")` manifests.
    """

    thread_id: str
    backend: CanvasToolBackend
    allow_save_templates: bool = True
    id: str = "ara_canvas"
    include_instructions: bool = True
    _toolset: FunctionToolset[Any] = field(init=False, repr=False)

    # Read-only bound views onto `backend` (stable pre-protocol callback names used by callers/tests).
    on_render = _backend_view("render")
    on_update = _backend_view("update")
    on_promote = _backend_view("promote")
    on_arrange = _backend_view("arrange")
    on_remove = _backend_view("remove")
    on_read = _backend_view("read")
    on_test_action = _backend_view("test_action")
    on_manage_pages = _backend_view("manage_pages")
    on_search_templates = _backend_view("search_templates")
    on_describe_template = _backend_view("describe_template")
    on_apply_template = _backend_view("apply_template")
    on_save_template = _backend_view("save_template")
    get_manifest = _backend_view("manifest")
    get_turn_index = _backend_view("turn_index")

    def _current_anchor(self, ctx: RunContext[Any]) -> TranscriptAnchor:
        from ara.core.canvas import TranscriptAnchor

        outer_id = _OUTER_TOOL_CALL_ID_VAR.get()
        ord_box = _OUTER_CALL_ORDINAL_VAR.get()
        if outer_id is not None and ord_box is not None:
            ordinal = ord_box[0]
            ord_box[0] += 1
            return TranscriptAnchor(
                tool_call_id=outer_id,
                ordinal=ordinal,
                turn_index=self.backend.turn_index(),
            )
        return TranscriptAnchor(
            tool_call_id=ctx.tool_call_id,
            ordinal=0,
            turn_index=self.backend.turn_index(),
        )

    async def wrap_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: Any,
        tool_def: Any,
        args: Any,
        handler: Any,
    ) -> Any:
        # Capture the outer top-level tool_call_id (especially `run_code`) so nested
        # CodeMode calls anchor onto the persisted `ToolCallPart.tool_call_id`.
        if _OUTER_TOOL_CALL_ID_VAR.get() is None and getattr(call, "tool_call_id", None):
            t1 = _OUTER_TOOL_CALL_ID_VAR.set(call.tool_call_id)
            t2 = _OUTER_CALL_ORDINAL_VAR.set([0])
            try:
                return await handler(args)
            finally:
                _OUTER_TOOL_CALL_ID_VAR.reset(t1)
                _OUTER_CALL_ORDINAL_VAR.reset(t2)
        return await handler(args)

    def __post_init__(self) -> None:
        toolset: FunctionToolset[Any] = FunctionToolset(id=self.id)
        self._register_surface_and_layout_tools(toolset)
        self._register_page_and_inspection_tools(toolset)
        self._register_template_tools(toolset)
        self._toolset = toolset

    def _register_surface_and_layout_tools(self, toolset: FunctionToolset[Any]) -> None:
        @toolset.tool
        async def render_surface(
            ctx: RunContext[Any],
            surface_id: str,
            target: Literal["inline", "canvas"],
            components: list[dict[str, Any]],
            data_model: dict[str, Any] | None = None,
            title: str | None = None,
            size: Literal["compact", "normal", "wide"] = "normal",
            page_id: str | None = None,
            page_title: str | None = None,
            after_id: str | None = None,
            op_id: str | None = None,
            handler_code: str | None = None,
            tool_bindings: dict[str, dict[str, Any]] | None = None,
        ) -> SurfaceToolResult:
            """Create a new A2UI v1.0 surface inline (`inline`: quick single-glance, frozen) or on Canvas (`canvas`: dense/multi-view/live). Pass `page_id` (and optional `page_title`) to place a Canvas tile on a named page (auto-creates new pages). Start `root` with a `Column` (not `Card`). Optional `handler_code` attaches sandboxed Python button logic; optional `tool_bindings` maps button actions 1:1 to MCP tools."""
            anchor = self._current_anchor(ctx) if target == "inline" else None
            res, commit = await self.backend.render(
                surface_id=surface_id,
                target=target,
                title=title,
                components=components,
                data_model=data_model,
                size=size,
                page_id=page_id,
                page_title=page_title,
                after_id=after_id,
                anchor=anchor,
                op_id=op_id,
                handler_code=handler_code,
                tool_bindings=tool_bindings,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def update_surface(
            ctx: RunContext[Any],
            surface_id: str,
            expected_content_rev: int,
            components: list[dict[str, Any]] | None = None,
            data_model: dict[str, Any] | None = None,
            data_model_path: str | None = None,
            data_model_value: Any = None,
            remove_component_ids: list[str] | None = None,
            title: str | None = None,
            handler_code: str | None = None,
            tool_bindings: dict[str, dict[str, Any]] | None = None,
        ) -> SurfaceToolResult:
            """Update an existing live Canvas tile's A2UI v1.0 components, dataModel, sandboxed `handler_code`, or `tool_bindings` (rejected for frozen inline cards)."""
            res, commit = await self.backend.update(
                surface_id=surface_id,
                expected_content_rev=expected_content_rev,
                title=title,
                components=components,
                data_model=data_model,
                data_model_path=data_model_path,
                data_model_value=data_model_value,
                has_data_model_path=data_model_path is not None,
                remove_component_ids=remove_component_ids,
                handler_code=handler_code,
                has_handler_code=handler_code is not None,
                tool_bindings=tool_bindings,
                has_tool_bindings=tool_bindings is not None,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def promote_surface(
            ctx: RunContext[Any],
            surface_id: str,
            size: Literal["compact", "normal", "wide"] | None = None,
            page_id: str | None = None,
            page_title: str | None = None,
            after_id: str | None = None,
            before_id: str | None = None,
        ) -> SurfaceToolResult:
            """Move an inline chat card onto the live Canvas (one-way; leaves a link pill in chat)."""
            res, commit = await self.backend.promote(
                surface_id=surface_id,
                size=size,
                page_id=page_id,
                page_title=page_title,
                after_id=after_id,
                before_id=before_id,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def arrange_canvas(
            ctx: RunContext[Any],
            expected_layout_rev: int,
            order: list[str] | None = None,
            sizes: dict[str, Literal["compact", "normal", "wide"]] | None = None,
            page_id: str | None = None,
            move_tiles: dict[str, str] | None = None,
        ) -> CanvasToolResult:
            """Reorder, resize, and/or move active Canvas tiles across pages atomically."""
            res, commit = await self.backend.arrange(
                expected_layout_rev=expected_layout_rev,
                order=order,
                sizes=sizes,
                page_id=page_id,
                move_tiles=move_tiles,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

    def _register_page_and_inspection_tools(self, toolset: FunctionToolset[Any]) -> None:
        @toolset.tool
        async def manage_canvas_pages(
            ctx: RunContext[Any],
            action: Literal["create", "rename", "reorder", "remove", "move_tile"],
            page_id: str | None = None,
            title: str | None = None,
            page_order: list[str] | None = None,
            surface_id: str | None = None,
            target_page_id: str | None = None,
            target_page_title: str | None = None,
            move_tiles_to: str | None = None,
            after_page_id: str | None = None,
        ) -> CanvasPageToolResult:
            """Create, rename, reorder, or remove Canvas pages, or move a tile between pages."""
            res, commit = await self.backend.manage_pages(
                action=action,
                page_id=page_id,
                title=title,
                page_order=page_order,
                surface_id=surface_id,
                target_page_id=target_page_id,
                target_page_title=target_page_title,
                move_tiles_to=move_tiles_to,
                after_page_id=after_page_id,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def remove_surface(
            ctx: RunContext[Any],
            surface_id: str,
        ) -> SurfaceToolResult:
            """Permanently remove an inline or Canvas surface you created."""
            res, commit = await self.backend.remove(surface_id=surface_id)
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool(metadata={"read_only": True})
        async def read_canvas(
            ctx: RunContext[Any],
            surface_id: str | None = None,
            offset: int = 0,
            limit: int = 20,
        ) -> CanvasReadResult:
            """Inspect the Canvas inventory or full component details of one surface (read-only)."""
            return await self.backend.read(surface_id=surface_id, offset=offset, limit=limit)

        @toolset.tool(metadata={"read_only": True})
        async def test_surface_action(
            ctx: RunContext[Any],
            surface_id: str,
            action: str,
            state: dict[str, Any] | None = None,
            context: dict[str, Any] | None = None,
        ) -> SurfaceActionTestResult:
            """Dry-run a surface's `handler_code` in Monty against synthetic `state`/`context` and validate returned updates without mutating the Canvas (read-only)."""
            del ctx
            return await self.backend.test_action(
                surface_id=surface_id,
                action=action,
                state=state,
                context=context,
            )

        @toolset.tool(name="search_ui_components", metadata={"read_only": True})
        async def _search_ui_components(
            ctx: RunContext[Any],
            query: str = "",
            category: str | None = None,
        ) -> UIComponentSearchResult:
            """Search available A2UI Basic + Ara visualization components by intent or category (read-only)."""
            del ctx
            return search_ui_components(query=query, category=category)

        @toolset.tool(name="describe_ui_components", metadata={"read_only": True})
        async def _describe_ui_components(
            ctx: RunContext[Any],
            names: list[str],
        ) -> UIComponentDescribeResult:
            """Return exact prop schemas and JSON examples for named A2UI components (read-only)."""
            del ctx
            return describe_ui_components(names)

    def _register_template_tools(self, toolset: FunctionToolset[Any]) -> None:
        @toolset.tool(metadata={"read_only": True})
        async def search_canvas_templates(
            ctx: RunContext[Any],
            query: str = "",
            tag: str | None = None,
        ) -> CanvasTemplateSearchResult:
            """Search available reusable Canvas templates across workspace, user, and packages (read-only)."""
            del ctx
            return await self.backend.search_templates(query=query, tag=tag)

        @toolset.tool(metadata={"read_only": True})
        async def describe_canvas_template(
            ctx: RunContext[Any],
            name: str,
        ) -> CanvasTemplateDescribeResult:
            """Inspect a Canvas template's tiles, default dataModel keys, inputs_schema, and prompt_hint (read-only)."""
            del ctx
            return await self.backend.describe_template(name=name)

        @toolset.tool
        async def apply_canvas_template(
            ctx: RunContext[Any],
            name: str,
            data: dict[str, Any] | None = None,
            mode: Literal["replace", "append", "new_page"] | None = None,
            tile_ids: list[str] | None = None,
            page_id: str | None = None,
            page_title: str | None = None,
        ) -> CanvasTemplateApplyResult:
            """Mount a saved Canvas template onto the Canvas atomically (`replace`, `append`, or `new_page`). Omit `data` for soup-to-nuts canned templates, or pass per-tile data overrides."""
            res, commit = await self.backend.apply_template(
                name=name,
                data=data,
                mode=mode,
                tile_ids=tile_ids,
                page_id=page_id,
                page_title=page_title,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        if self.allow_save_templates:

            @toolset.tool
            async def save_canvas_template(
                ctx: RunContext[Any],
                name: str,
                title: str | None = None,
                description: str = "",
                tags: list[str] | None = None,
                scope: Literal["workspace", "user"] = "workspace",
                tile_ids: list[str] | None = None,
                page_id: str | None = None,
                include_data: bool = True,
                default_mode: Literal["replace", "append", "new_page"] = "replace",
                prompt_hint: str | None = None,
                inputs_schema: dict[str, Any] | None = None,
                overwrite: bool = False,
            ) -> CanvasTemplateSaveResult:
                """Save the current live Canvas (all pages, one `page_id`, or selected tiles) as a reusable YAML template in `.ara/canvases/` (workspace) or `~/.ara/canvases/` (user)."""
                del ctx
                return await self.backend.save_template(
                    name=name,
                    title=title,
                    description=description,
                    tags=tags,
                    scope=scope,
                    tile_ids=tile_ids,
                    page_id=page_id,
                    include_data=include_data,
                    default_mode=default_mode,
                    prompt_hint=prompt_hint,
                    inputs_schema=inputs_schema,
                    overwrite=overwrite,
                )

    def _dynamic_manifest(self) -> InstructionPart | None:
        manifest = self.backend.manifest()
        if not manifest:
            return None
        return InstructionPart(
            manifest,
            dynamic=True,
            on_change="append",
            name="ara_canvas_manifest",
        )

    def get_instructions(self) -> Any:
        if not self.include_instructions:
            return None
        return [
            InstructionPart(_CANVAS_INSTRUCTIONS, dynamic=False, name="ara_a2ui_static"),
            self._dynamic_manifest,
        ]

    def get_toolset(self) -> FunctionToolset[Any]:
        return self._toolset
