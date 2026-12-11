"""Quarantined pre-Canvas A2UI surface API (`A2UICapability`, `ThreadSurfaceStore`, `emit_*`).

Retained for extension authors and backwards compatibility. New code should prefer the
Dynamic Canvas (`ara.core.a2ui.canvas_capability.CanvasCapability`) and `Host.surface(...)`.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from pydantic_ai import ModelRetry, RunContext, ToolReturn
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import CapabilityEvent
from pydantic_ai.toolsets import FunctionToolset
lazy from a2ui.core.exceptions import A2uiError
lazy from a2ui.core.processing import MessageProcessor

from ara.core.a2ui.builders import (
    StatusChip,
    build_create_surface,
    build_delete_surface,
    build_update_components,
    build_update_data_model,
)
from ara.core.a2ui.client_catalog import unsupported_client_features
from ara.core.a2ui.events import A2UIOperationsEvent
from ara.core.a2ui.instructions import _A2UI_DESIGN_AND_CATALOG_RULES
from ara.core.a2ui.validation import validate_surface_topology
from ara.core.a2ui_catalog import ARA_CATALOG_ID, get_supported_catalogs
from ara.core.protocol import (
    A2UI_ACTIVITY_TYPE,
    A2UI_OPERATIONS_KEY,
    BASIC_CATALOG_ID,
    STATUS_ACTIVITY_TYPE,
    STATUS_MESSAGE_ID,
)

if TYPE_CHECKING:
    from a2ui.builder.core.base_node import ComponentBuilderNode as _ComponentBuilderNode


@dataclass
class _LiveSurface:
    surface_id: str
    catalog_id: str
    components: dict[str, dict[str, Any]]
    data_model: dict[str, Any]
    send_data_model: bool = False

    def to_create_op(self) -> dict[str, Any]:
        return build_create_surface(
            self.surface_id,
            components=list(self.components.values()),
            data_model=deepcopy(self.data_model) if self.data_model else None,
            send_data_model=self.send_data_model,
            catalog_id=self.catalog_id,
            validate=False,
        )


class ThreadSurfaceStore:
    """Maintains validated, self-contained A2UI v1.0 surface state for one thread.

    Every mutation validates against the official `a2ui-core` `BasicCatalog` and
    `MessageProcessor` plus expanded-node/cycle budgets, and produces a
    self-contained `replace=True` AG-UI `a2ui-surface` operation batch so any
    conforming AG-UI client or reconnecting session restores the exact surface.
    """

    def __init__(self) -> None:
        self._surfaces: dict[str, _LiveSurface] = {}

    @classmethod
    def from_history(cls, messages: Sequence[Any]) -> ThreadSurfaceStore:
        """Restore the latest model-authored snapshots in a single pass over history."""
        from pydantic_ai.messages import ModelRequest, ToolReturnPart

        snapshots = {}
        for msg in messages:
            if not isinstance(msg, ModelRequest):
                continue
            for part in msg.parts:
                if not isinstance(part, ToolReturnPart):
                    continue
                if not isinstance(part.metadata, dict):
                    continue
                payload = part.metadata.get("ara_a2ui_snapshot")
                if isinstance(payload, dict):
                    for key in ("createSurface", "deleteSurface"):
                        body = payload.get(key)
                        if isinstance(body, dict):
                            sid = body.get("surfaceId")
                            if isinstance(sid, str) and sid.strip() and ":" not in sid:
                                if key == "deleteSurface":
                                    snapshots.pop(sid, None)
                                else:
                                    snapshots[sid] = body

        return cls.from_checkpoint([{"createSurface": body} for body in snapshots.values()])

    @classmethod
    def from_checkpoint(cls, operations: Sequence[dict[str, Any]]) -> ThreadSurfaceStore:
        store = cls()
        for op in operations:
            body = op.get("createSurface")
            if not isinstance(body, dict):
                continue
            sid = body.get("surfaceId")
            if not isinstance(sid, str) or not sid.strip() or ":" in sid:
                continue
            try:
                store.create(
                    sid, components=body.get("components"), data_model=body.get("dataModel"),
                    send_data_model=body.get("sendDataModel", False),
                    catalog_id=body.get("catalogId", BASIC_CATALOG_ID),
                )
            except (A2uiError, ValidationError, ValueError, TypeError):
                continue
        return store

    def model_checkpoint(self) -> list[dict[str, Any]]:
        return [surface.to_create_op() for sid, surface in self._surfaces.items() if ":" not in sid]

    def has(self, surface_id: str) -> bool:
        return surface_id in self._surfaces

    def create(
        self,
        surface_id: str,
        *,
        root: _ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
        data_model: dict[str, Any] | None = None,
        send_data_model: bool = False,
        catalog_id: str = BASIC_CATALOG_ID,
    ) -> list[dict[str, Any]]:
        op = build_create_surface(
            surface_id,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
            catalog_id=catalog_id,
            validate=True,
        )
        cs = op["createSurface"]
        comp_map = {str(c["id"]): deepcopy(c) for c in cs.get("components", [])}
        dm = deepcopy(cs.get("dataModel") or {})
        self._surfaces[surface_id] = _LiveSurface(
            surface_id=surface_id,
            catalog_id=cs["catalogId"],
            components=comp_map,
            data_model=dm,
            send_data_model=send_data_model,
        )
        return [op]

    def update_components(
        self,
        surface_id: str,
        *,
        root: _ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
    ) -> list[dict[str, Any]]:
        live = self._surfaces.get(surface_id)
        if live is None:
            raise ValueError(f"Surface {surface_id!r} does not exist; create it first.")
        op = build_update_components(
            surface_id,
            root=root,
            components=components,
            catalog_id=live.catalog_id,
            validate=True,
        )
        merged = dict(live.components)
        for comp in op["updateComponents"]["components"]:
            merged[str(comp["id"])] = deepcopy(comp)
        merged_list = list(merged.values())
        # Validate merged full tree for integrity, cycles, and expanded-node budget.
        full_op = build_create_surface(
            surface_id,
            components=merged_list,
            data_model=live.data_model if live.data_model else None,
            send_data_model=live.send_data_model,
            catalog_id=live.catalog_id,
            validate=True,
        )
        live.components = merged
        return [full_op]

    def update_data_model(
        self,
        surface_id: str,
        *,
        value: Any,
        path: str | None = None,
    ) -> list[dict[str, Any]]:
        live = self._surfaces.get(surface_id)
        if live is None:
            raise ValueError(f"Surface {surface_id!r} does not exist; create it first.")
        upd_op = build_update_data_model(
            surface_id,
            path=path,
            value=value,
            catalog_id=live.catalog_id,
            validate=True,
        )
        # Apply via official a2ui-core MessageProcessor so JSON Pointer & null-delete
        # semantics match the Google reference implementation identically.
        proc = MessageProcessor(catalogs=get_supported_catalogs())
        try:
            proc.process_messages([live.to_create_op(), upd_op])
            surf_model = proc.model.get_surface(surface_id)
            next_dm = deepcopy(surf_model.data_model.get("/")) if surf_model is not None else {}
            if not isinstance(next_dm, dict):
                next_dm = {}
        finally:
            proc.dispose()

        validate_surface_topology(list(live.components.values()), next_dm)
        live.data_model = next_dm
        return [live.to_create_op()]

    def delete(self, surface_id: str, *, require_exists: bool = False) -> list[dict[str, Any]]:
        if require_exists and surface_id not in self._surfaces:
            raise ValueError(f"Surface {surface_id!r} does not exist.")
        live = self._surfaces.pop(surface_id, None)
        catalog_id = live.catalog_id if live is not None else BASIC_CATALOG_ID
        return [build_delete_surface(surface_id, catalog_id=catalog_id, validate=True)]

    def snapshot_activity_messages(self) -> list[Any]:
        """Return canonical AG-UI `ActivityMessage`s for every live surface in this thread."""
        from ag_ui.core import ActivityMessage

        return [
            ActivityMessage(
                id=surf.surface_id,
                role="activity",
                activity_type=A2UI_ACTIVITY_TYPE,
                content={A2UI_OPERATIONS_KEY: [surf.to_create_op()]},
            )
            for surf in self._surfaces.values()
        ]


_ACTIVE_SURFACE_STORE_VAR: contextvars.ContextVar[ThreadSurfaceStore | None] = (
    contextvars.ContextVar("ara_active_surface_store", default=None)
)


@contextmanager
def active_surface_store(store: ThreadSurfaceStore | None) -> Iterator[None]:
    tok = _ACTIVE_SURFACE_STORE_VAR.set(store)
    try:
        yield
    finally:
        _ACTIVE_SURFACE_STORE_VAR.reset(tok)


def _build_a2ui_instructions() -> str:
    """Generate concise, spec-accurate A2UI v1.0 model instructions."""
    return (
        "You have official Google A2UI v1.0 + Ara Extended Visualization tools (`a2ui_create_surface`, "
        "`a2ui_update_components`, `a2ui_update_data_model`, `a2ui_delete_surface`, "
        "`search_ui_components`, `describe_ui_components`) "
        f"backed by Basic Catalog (`{BASIC_CATALOG_ID}`) and Ara Catalog (`{ARA_CATALOG_ID}`). "
        "Prefer A2UI surfaces over walls of text whenever visual structure, numbers, charts, maps, "
        "diagrams, or interactive controls make the answer clearer—without waiting for the user to "
        "name components.\n"
        "- `a2ui_update_data_model` requires explicit `value` (`null` deletes `path`).\n"
        f"{_A2UI_DESIGN_AND_CATALOG_RULES}"
    )


_A2UI_INSTRUCTIONS = _build_a2ui_instructions()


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


async def emit_create_surface(
    ctx: RunContext[Any],
    surface_id: str,
    *,
    root: _ComponentBuilderNode | None = None,
    components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
    data_model: dict[str, Any] | None = None,
    send_data_model: bool = False,
) -> A2UIOperationsEvent:
    """Validate and emit a self-contained A2UI v1.0 `createSurface` operation."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.create(
            surface_id,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
        )
    else:
        ops = [
            build_create_surface(
                surface_id,
                root=root,
                components=components,
                data_model=data_model,
                send_data_model=send_data_model,
            )
        ]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
    await ctx.emit(event)
    return event


async def emit_update_components(
    ctx: RunContext[Any],
    surface_id: str,
    *,
    root: _ComponentBuilderNode | None = None,
    components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
) -> A2UIOperationsEvent:
    """Validate and emit updated A2UI v1.0 surface state (compacted self-contained snapshot)."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.update_components(surface_id, root=root, components=components)
    else:
        ops = [build_update_components(surface_id, root=root, components=components)]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
    await ctx.emit(event)
    return event


async def emit_update_data_model(
    ctx: RunContext[Any],
    surface_id: str,
    *,
    value: Any,
    path: str | None = None,
) -> A2UIOperationsEvent:
    """Validate and emit updated A2UI v1.0 data model (compacted self-contained snapshot)."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.update_data_model(surface_id, path=path, value=value)
    else:
        ops = [build_update_data_model(surface_id, path=path, value=value)]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
    await ctx.emit(event)
    return event


async def emit_delete_surface(
    ctx: RunContext[Any],
    surface_id: str,
) -> A2UIOperationsEvent:
    """Validate and emit an A2UI v1.0 `deleteSurface` operation."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.delete(surface_id, require_exists=True)
    else:
        ops = [build_delete_surface(surface_id)]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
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


def _format_validation_error(exc: Exception) -> str:
    return f"Invalid A2UI v1.0 payload ({type(exc).__name__}): {exc}"


@dataclass
class A2UICapability(AbstractCapability[Any]):
    """Pydantic AI capability exposing official A2UI v1.0 surface lifecycle tools."""

    id: str = "ara_a2ui"
    include_instructions: bool = True
    _toolset: FunctionToolset[Any] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        toolset: FunctionToolset[Any] = FunctionToolset(id=self.id)

        @toolset.tool
        async def a2ui_create_surface(
            ctx: RunContext[Any],
            surface_id: str,
            components: list[dict[str, Any]],
            data_model: dict[str, Any] | None = None,
        ) -> ToolReturn:
            """Create (or replace) a live A2UI v1.0 surface using Basic Catalog components. Start `root` with a `Column` (not `Card`; the host already frames the surface)."""
            _validate_model_surface_id(surface_id)
            if reason := unsupported_client_features(components):
                raise ModelRetry(reason)
            try:
                event = await emit_create_surface(
                    ctx,
                    surface_id,
                    components=components,
                    data_model=data_model,
                )
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Created A2UI v1.0 surface {surface_id!r} ({len(components)} components).",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        @toolset.tool
        async def a2ui_update_components(
            ctx: RunContext[Any],
            surface_id: str,
            components: list[dict[str, Any]],
        ) -> ToolReturn:
            """Upsert components in an existing A2UI v1.0 surface by component `id`."""
            _validate_model_surface_id(surface_id)
            if reason := unsupported_client_features(components):
                raise ModelRetry(reason)
            try:
                event = await emit_update_components(ctx, surface_id, components=components)
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Updated {len(components)} component(s) on A2UI v1.0 surface {surface_id!r}.",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        @toolset.tool
        async def a2ui_update_data_model(
            ctx: RunContext[Any],
            surface_id: str,
            value: Any,
            path: str = "/",
        ) -> ToolReturn:
            """Update (or explicitly delete with `value=null`) a JSON Pointer path in an A2UI v1.0 surface."""
            _validate_model_surface_id(surface_id)
            try:
                event = await emit_update_data_model(ctx, surface_id, path=path, value=value)
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Updated dataModel path {path!r} on A2UI v1.0 surface {surface_id!r}.",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        @toolset.tool
        async def a2ui_delete_surface(
            ctx: RunContext[Any],
            surface_id: str,
        ) -> ToolReturn:
            """Delete an existing A2UI v1.0 surface from the user's interface."""
            _validate_model_surface_id(surface_id)
            try:
                event = await emit_delete_surface(ctx, surface_id)
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Deleted A2UI v1.0 surface {surface_id!r}.",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        self._toolset = toolset

    def get_instructions(self) -> str | None:
        return _A2UI_INSTRUCTIONS if self.include_instructions else None

    def get_toolset(self) -> FunctionToolset[Any]:
        return self._toolset
