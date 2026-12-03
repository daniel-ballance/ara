"""Protocol-level UI primitives for `ara-core`: typed A2UI components and status chips.

Zero UI-framework imports. Capabilities, tools, and extensions emit typed
Pydantic AI `CapabilityEvent`s whose `to_agui_event()` maps onto AG-UI 1.0
`ActivitySnapshotEvent` / `ActivityDeltaEvent` payloads so any interface
(`ara-tui`, `ara-web`, or remote AG-UI clients) renders them natively.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import CapabilityEvent
from pydantic_ai.toolsets import FunctionToolset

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
