"""Protocol-level UI primitives for `ara-core`: A2UI surfaces and structured status chips.

Zero UI-framework imports. Capabilities, tools, and plugins emit typed Pydantic AI
`CapabilityEvent`s whose `to_agui_event()` maps directly onto AG-UI 1.0
`ActivitySnapshotEvent` / `ActivityDeltaEvent` payloads so any interface
(`ara-tui`, future `ara-web`, or remote AG-UI clients) renders them natively.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import CapabilityEvent
from pydantic_ai.toolsets import FunctionToolset

STATUS_ACTIVITY_TYPE = "ara.status"
STATUS_MESSAGE_ID = "ara-status"

StatusTone = Literal["muted", "info", "accent", "success", "warning", "error"]


class StatusChip(BaseModel):
    """Interface-agnostic status badge emitted by `ara-core` plugins over AG-UI."""

    id: str
    label: str
    tone: StatusTone = "muted"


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
    components: list[dict[str, Any]] | None = None,
    data: dict[str, Any] | None = None,
    replace: bool = True,
) -> A2UISnapshotEvent:
    """Emit a declarative A2UI surface from inside any Pydantic AI tool."""
    content: dict[str, Any] = {}
    if title is not None:
        content["title"] = title
    if components is not None:
        content["components"] = components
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


_A2UI_INSTRUCTIONS = """\
You have `render_surface` and `patch_surface` tools to display compact, live
interactive UI cards directly in the user's interface (A2UI). Use them when a
structured view is clearer than prose (status tables, live checklists, progress
bars, or explicit next-step buttons). Available component types include:
`heading`, `markdown`, `text`, `callout`, `key_value`, `table`, `progress`,
`checklist`, `button`, `choice`, `card`, `column`, `row`."""


@dataclass
class A2UICapability(AbstractCapability[Any]):
    """Pydantic AI capability exposing `render_surface` and `patch_surface` tools."""

    id: str = "ara_a2ui"
    include_instructions: bool = True

    def get_instructions(self) -> str | None:
        return _A2UI_INSTRUCTIONS if self.include_instructions else None

    def get_toolset(self) -> FunctionToolset[Any]:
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
            await patch_surface(ctx, surface_id, patch)
            return f"Patched A2UI surface {surface_id!r} ({len(patch)} ops)."

        toolset.tools["patch_surface"] = toolset.tools.pop("patch_surface_tool")
        toolset.tools["patch_surface"].name = "patch_surface"
        return toolset
