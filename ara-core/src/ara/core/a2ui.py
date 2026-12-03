"""Protocol-level UI primitives for `ara-core`: typed A2UI components and status chips.

Zero UI-framework imports. Capabilities, tools, and extensions emit typed
Pydantic AI `CapabilityEvent`s whose `to_agui_event()` maps onto AG-UI 1.0
`ActivitySnapshotEvent` / `ActivityDeltaEvent` payloads so any interface
(`ara-tui`, `ara-web`, or remote AG-UI clients) renders them natively.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import CapabilityEvent, InstructionPart
from pydantic_ai.toolsets import FunctionToolset

if TYPE_CHECKING:
    from ara.core.canvas import CanvasCommit, TileSize, TranscriptAnchor

STATUS_ACTIVITY_TYPE = "ara.status"
STATUS_MESSAGE_ID = "ara-status"

StatusTone = Literal["muted", "info", "accent", "success", "warning", "error"]
CalloutLevel = Literal["info", "success", "warning", "error"]


class StatusChip(BaseModel):
    """Interface-agnostic status badge emitted by `ara-core` extensions over AG-UI."""

    id: str
    label: str
    tone: StatusTone = "muted"


class ActionEvent(BaseModel):
    """Payload delivered to an `@ext.action(...)` handler when a user clicks an A2UI control."""

    surface_id: str
    action_id: str
    label: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    thread_id: str | None = None

    @property
    def local_id(self) -> str:
        return self.surface_id.split(":", 1)[1] if ":" in self.surface_id else self.surface_id


# ── Typed A2UI Authoring Components ──────────────────────────────────────────


class A2UIComponent(BaseModel):
    """Base model for declarative A2UI components serialized onto AG-UI snapshots."""

    model_config = ConfigDict(populate_by_name=True)

    type: str
    id: str | None = None


# NOTE: `dict[str, Any]` MUST come BEFORE `SerializeAsAny[A2UIComponent]` so raw custom
# component dicts (e.g. `{"type": "sparkline", "values": [1, 2]}`) keep arbitrary keys
# instead of matching `A2UIComponent(extra="ignore")` and dropping them.
ComponentLike = dict[str, Any] | SerializeAsAny[A2UIComponent]


class Heading(A2UIComponent):
    type: Literal["heading"] = "heading"
    text: str


class Text(A2UIComponent):
    type: Literal["text"] = "text"
    text: str


class Markdown(A2UIComponent):
    type: Literal["markdown"] = "markdown"
    text: str


class Callout(A2UIComponent):
    type: Literal["callout"] = "callout"
    text: str
    level: CalloutLevel = "info"


class Progress(A2UIComponent):
    type: Literal["progress"] = "progress"
    label: str = ""
    value: int | float = 0
    total: int | float = 100
    width: int | None = None


class CheckItem(BaseModel):
    label: str
    done: bool = False
    status: Literal["pending", "running", "done", "error"] | None = None


class Checklist(A2UIComponent):
    type: Literal["checklist"] = "checklist"
    items: list[CheckItem | str] = Field(default_factory=list)


class KeyValue(A2UIComponent):
    type: Literal["key_value"] = "key_value"
    items: dict[str, Any] = Field(default_factory=dict)


class Table(A2UIComponent):
    type: Literal["table"] = "table"
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any] | dict[str, Any]] = Field(default_factory=list)


class Button(A2UIComponent):
    type: Literal["button"] = "button"
    label: str
    action_id: str = Field(serialization_alias="actionId", validation_alias="actionId")
    payload: dict[str, Any] | None = None


class ChoiceOption(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    label: str
    value: str
    payload: dict[str, Any] | None = None


class Choice(A2UIComponent):
    type: Literal["choice"] = "choice"
    prompt: str | None = None
    action_id: str | None = Field(
        default=None, serialization_alias="actionId", validation_alias="actionId"
    )
    options: list[ChoiceOption | str] = Field(default_factory=list)


class Card(A2UIComponent):
    type: Literal["card"] = "card"
    title: str | None = None
    children: list[ComponentLike] = Field(default_factory=list)


class Column(A2UIComponent):
    type: Literal["column"] = "column"
    children: list[ComponentLike] = Field(default_factory=list)


class Row(A2UIComponent):
    type: Literal["row"] = "row"
    children: list[ComponentLike] = Field(default_factory=list)


_BUILTIN_COMPONENT_TYPES: tuple[type[A2UIComponent], ...] = (
    Heading,
    Text,
    Markdown,
    Callout,
    Progress,
    Checklist,
    KeyValue,
    Table,
    Button,
    Choice,
    Card,
    Column,
    Row,
)


def dump_component(comp: ComponentLike) -> dict[str, Any]:
    """Serialize one typed `A2UIComponent` or raw custom `dict` to wire JSON format."""
    if isinstance(comp, A2UIComponent):
        return comp.model_dump(mode="json", by_alias=True, exclude_none=True)
    if isinstance(comp, dict):
        return dict(comp)
    raise TypeError(f"Expected A2UIComponent or dict, got {type(comp).__name__}")


def dump_components(components: Sequence[ComponentLike] | None) -> list[dict[str, Any]]:
    """Serialize a sequence of typed components or raw dicts to wire JSON dicts."""
    if not components:
        return []
    return [dump_component(c) for c in components]


def _build_a2ui_instructions() -> str:
    """Auto-generate concise model instructions from the typed component models."""
    specs: list[str] = []
    for cls in _BUILTIN_COMPONENT_TYPES:
        type_field = cls.model_fields["type"]
        kind = str(type_field.default)
        fields: list[str] = []
        for fname, finfo in cls.model_fields.items():
            if fname == "type":
                continue
            wire_name = finfo.serialization_alias or fname
            req = "" if finfo.is_required() else "?"
            fields.append(f"{wire_name}{req}")
        specs.append(f"`{kind}`({', '.join(fields)})")
    return (
        "You have `render_surface` and `patch_surface` tools to display compact, live "
        "interactive UI cards directly in the user's interface (A2UI). Use them when a "
        "structured view is clearer than prose (status tables, live checklists, progress "
        "bars, or explicit next-step buttons). `surface_id` must NOT contain `:` "
        "(reserved for extension surfaces). Available components: "
        + ", ".join(specs)
        + "."
    )


_A2UI_INSTRUCTIONS = _build_a2ui_instructions()


class ui:
    """Namespace of typed A2UI authoring models for `ara-core` extensions (`from ara.core import ui`)."""

    ActionEvent = ActionEvent
    Component = A2UIComponent
    Heading = Heading
    Text = Text
    Markdown = Markdown
    Callout = Callout
    Progress = Progress
    CheckItem = CheckItem
    Checklist = Checklist
    KeyValue = KeyValue
    Table = Table
    Button = Button
    ChoiceOption = ChoiceOption
    Choice = Choice
    Card = Card
    Column = Column
    Row = Row


# ── AG-UI Capability Events & Model Capability ───────────────────────────────


@dataclass(kw_only=True)
class A2UISnapshotEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Emit or replace a declarative A2UI surface on the active AG-UI stream."""

    surface_id: str
    content: dict[str, Any] = field(default_factory=dict)
    replace: bool = True

    def to_agui_event(self) -> Any:
        from ag_ui.core import ActivitySnapshotEvent

        return ActivitySnapshotEvent(
            message_id=self.surface_id,
            activity_type="a2ui",
            content=self.content,
            replace=self.replace,
        )


@dataclass(kw_only=True)
class A2UIDeltaEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Apply an RFC 6902 JSON Patch list to an existing A2UI surface in place."""

    surface_id: str
    patch: list[dict[str, Any]] = field(default_factory=list)

    def to_agui_event(self) -> Any:
        from ag_ui.core import ActivityDeltaEvent

        return ActivityDeltaEvent(
            message_id=self.surface_id,
            activity_type="a2ui",
            patch=self.patch,  # type: ignore[arg-type]
        )


@dataclass(kw_only=True)
class StatusChipsEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Publish interface-agnostic status chips onto the active AG-UI stream."""

    chips: tuple[StatusChip, ...] = ()

    def to_agui_event(self) -> Any:
        from ag_ui.core import ActivitySnapshotEvent

        return ActivitySnapshotEvent(
            message_id=STATUS_MESSAGE_ID,
            activity_type=STATUS_ACTIVITY_TYPE,
            content={"chips": [chip.model_dump(mode="json") for chip in self.chips]},
            replace=True,
        )


async def emit_surface(
    ctx: RunContext[Any],
    surface_id: str,
    *,
    title: str | None = None,
    components: Sequence[ComponentLike] | None = None,
    data: dict[str, Any] | None = None,
    replace: bool = True,
) -> A2UISnapshotEvent:
    """Emit a declarative A2UI surface from inside any Pydantic AI tool."""
    content: dict[str, Any] = {}
    if title is not None:
        content["title"] = title
    if components is not None:
        content["components"] = dump_components(components)
    if data is not None:
        content["data"] = data
    event = A2UISnapshotEvent(surface_id=surface_id, content=content, replace=replace)
    await ctx.emit(event)
    return event


async def patch_surface(
    ctx: RunContext[Any],
    surface_id: str,
    patch: list[dict[str, Any]],
) -> A2UIDeltaEvent:
    """Patch an existing A2UI surface in place using RFC 6902 JSON Patch ops."""
    event = A2UIDeltaEvent(surface_id=surface_id, patch=patch)
    await ctx.emit(event)
    return event


async def emit_status_chips(
    ctx: RunContext[Any],
    chips: Sequence[StatusChip],
) -> StatusChipsEvent:
    """Emit updated `StatusChip`s onto the AG-UI stream from inside a tool."""
    event = StatusChipsEvent(chips=tuple(chips))
    await ctx.emit(event)
    return event


def _validate_model_surface_id(surface_id: str) -> None:
    if not surface_id.strip():
        raise ModelRetry("Invalid surface_id: surface_id must be a non-empty string.")
    if ":" in surface_id:
        raise ModelRetry(
            f"Invalid surface_id {surface_id!r}: model-authored surfaces cannot contain `:` "
            "(the `<extension>:<id>` namespace is reserved for core extensions)."
        )


@dataclass
class A2UICapability(AbstractCapability[Any]):
    """Pydantic AI capability exposing `render_surface` and `patch_surface` tools."""

    id: str = "ara_a2ui"
    include_instructions: bool = True
    _toolset: FunctionToolset[Any] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        toolset: FunctionToolset[Any] = FunctionToolset(id=self.id)

        @toolset.tool
        async def render_surface(
            ctx: RunContext[Any],
            surface_id: str,
            title: str | None = None,
            components: list[dict[str, Any]] | None = None,
            data: dict[str, Any] | None = None,
            replace: bool = True,
        ) -> str:
            """Render or replace a live interactive A2UI surface in the user's interface."""
            _validate_model_surface_id(surface_id)
            await emit_surface(
                ctx,
                surface_id,
                title=title,
                components=components or [],
                data=data,
                replace=replace,
            )
            return f"Rendered A2UI surface {surface_id!r}."

        @toolset.tool
        async def patch_surface_tool(
            ctx: RunContext[Any],
            surface_id: str,
            patch: list[dict[str, Any]],
        ) -> str:
            """Update an existing A2UI surface in place via RFC 6902 JSON Patch operations."""
            _validate_model_surface_id(surface_id)
            await patch_surface(ctx, surface_id, patch)
            return f"Patched A2UI surface {surface_id!r} ({len(patch)} ops)."

        toolset.tools["patch_surface"] = toolset.tools.pop("patch_surface_tool")
        toolset.tools["patch_surface"].name = "patch_surface"
        self._toolset = toolset

    def get_instructions(self) -> str | None:
        return _A2UI_INSTRUCTIONS if self.include_instructions else None

    def get_toolset(self) -> FunctionToolset[Any]:
        return self._toolset


# ── Dynamic Canvas Capability (Per-Run) ──────────────────────────────────────

_OUTER_TOOL_CALL_ID_VAR: ContextVar[str | None] = ContextVar("ara_outer_tool_call_id", default=None)
_OUTER_CALL_ORDINAL_VAR: ContextVar[list[int] | None] = ContextVar("ara_outer_call_ordinal", default=None)


def _build_canvas_instructions() -> str:
    specs: list[str] = []
    for cls in _BUILTIN_COMPONENT_TYPES:
        type_field = cls.model_fields["type"]
        kind = str(type_field.default)
        fields: list[str] = []
        for fname, finfo in cls.model_fields.items():
            if fname == "type":
                continue
            wire_name = finfo.serialization_alias or fname
            req = "" if finfo.is_required() else "?"
            fields.append(f"{wire_name}{req}")
        specs.append(f"`{kind}`({', '.join(fields)})")
    return (
        "You have Dynamic Canvas & A2UI tools (`render_surface`, `update_surface`, "
        "`promote_surface`, `arrange_canvas`, `remove_surface`, `read_canvas`) to show "
        "interactive UI in two places:\n"
        "- `target=\"inline\"`: throwaway cards anchored in the chat log. Once rendered, "
        "inline cards are **frozen** (cannot be updated in place; you may only promote them "
        "to Canvas or remove them).\n"
        "- `target=\"canvas\"`: live workspace tiles beside chat that stay visible as chat "
        "scrolls, can be updated in place via `update_surface`, and arranged via `arrange_canvas` "
        "(sizes: `compact`, `normal`, `wide`). Moving from Canvas back to chat is not allowed.\n"
        "Give components stable `id` values (or use the auto-assigned `c1`, `c2`, ... ids returned "
        "by `render_surface`) so `update_surface` can update them cleanly. `surface_id` must NOT "
        "contain `:` (reserved for read-only extension tiles). Available components: "
        + ", ".join(specs)
        + "."
    )


_CANVAS_INSTRUCTIONS = _build_canvas_instructions()


@dataclass(kw_only=True)
class CanvasCommitEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Emit an atomic server-committed `CUSTOM("ara.canvas.commit")` event on the AG-UI stream."""

    commit: CanvasCommit
    already_journaled: bool = False

    def to_agui_event(self) -> Any:
        from ag_ui.core import CustomEvent
        from ara.core.canvas import CANVAS_COMMIT_EVENT_NAME

        ev = CustomEvent(
            name=CANVAS_COMMIT_EVENT_NAME,
            value=self.commit.to_wire_value(),
        )
        if self.already_journaled:
            object.__setattr__(ev, "_ara_already_journaled", True)
        return ev


class SurfaceToolResult(BaseModel):
    """Typed return schema for `render_surface`, `update_surface`, `promote_surface`, `remove_surface`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    instance_id: str | None = None
    surface_id: str | None = None
    placement: str | None = None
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
    tiles: list[dict[str, Any]] = Field(default_factory=list)
    recent_inline: list[dict[str, Any]] = Field(default_factory=list)
    surface: dict[str, Any] | None = None


@dataclass(kw_only=True)
class CanvasCapability(AbstractCapability[Any]):
    """Per-run Pydantic AI capability exposing Dynamic Canvas tools + dynamic manifest.

    Instantiated per run so each thread gets isolated state, outer `run_code`
    anchoring, and cache-friendly `InstructionPart(..., on_change="append")` manifests.
    """

    thread_id: str
    on_render: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_update: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_promote: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_arrange: Callable[..., Awaitable[tuple[CanvasToolResult, CanvasCommit | None]]]
    on_remove: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_read: Callable[..., Awaitable[CanvasReadResult]]
    get_manifest: Callable[[], str]
    get_turn_index: Callable[[], int]
    id: str = "ara_a2ui"
    include_instructions: bool = True
    _toolset: FunctionToolset[Any] = field(init=False, repr=False)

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
                turn_index=self.get_turn_index(),
            )
        return TranscriptAnchor(
            tool_call_id=ctx.tool_call_id,
            ordinal=0,
            turn_index=self.get_turn_index(),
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

        @toolset.tool
        async def render_surface(
            ctx: RunContext[Any],
            surface_id: str,
            target: Literal["inline", "canvas"],
            title: str | None = None,
            components: list[dict[str, Any]] | None = None,
            size: Literal["compact", "normal", "wide"] = "normal",
            after_id: str | None = None,
            op_id: str | None = None,
        ) -> SurfaceToolResult:
            """Create a new A2UI surface either inline in chat (`inline`, frozen) or on Canvas (`canvas`, live)."""
            anchor = self._current_anchor(ctx) if target == "inline" else None
            res, commit = await self.on_render(
                surface_id=surface_id,
                target=target,
                title=title,
                components=components or [],
                size=size,
                after_id=after_id,
                anchor=anchor,
                op_id=op_id,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def update_surface(
            ctx: RunContext[Any],
            surface_id: str,
            expected_content_rev: int,
            title: str | None = None,
            components: list[dict[str, Any]] | None = None,
            set_components: dict[str, dict[str, Any]] | None = None,
            remove_component_ids: list[str] | None = None,
        ) -> SurfaceToolResult:
            """Update an existing live Canvas tile in place (rejected for frozen inline cards)."""
            res, commit = await self.on_update(
                surface_id=surface_id,
                expected_content_rev=expected_content_rev,
                title=title,
                components=components,
                set_components=set_components,
                remove_component_ids=remove_component_ids,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def promote_surface(
            ctx: RunContext[Any],
            surface_id: str,
            size: Literal["compact", "normal", "wide"] | None = None,
            after_id: str | None = None,
            before_id: str | None = None,
        ) -> SurfaceToolResult:
            """Move an inline chat card onto the live Canvas (one-way; leaves a link pill in chat)."""
            res, commit = await self.on_promote(
                surface_id=surface_id,
                size=size,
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
        ) -> CanvasToolResult:
            """Reorder and/or resize active Canvas tiles atomically."""
            res, commit = await self.on_arrange(
                expected_layout_rev=expected_layout_rev,
                order=order,
                sizes=sizes,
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
            res, commit = await self.on_remove(surface_id=surface_id)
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
            return await self.on_read(surface_id=surface_id, offset=offset, limit=limit)

        self._toolset = toolset

    def _dynamic_manifest(self) -> InstructionPart | None:
        manifest = self.get_manifest()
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
