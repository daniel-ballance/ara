"""Pydantic AI `CapabilityEvent`s carrying A2UI operations and Canvas commits onto AG-UI."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ag_ui.core import CustomEvent as _AgUICustomEvent
from pydantic_ai.messages import CapabilityEvent

from ara.core.protocol import A2UI_ACTIVITY_TYPE, A2UI_OPERATIONS_KEY, CANVAS_COMMIT_EVENT_NAME

if TYPE_CHECKING:
    from ara.core.canvas import CanvasCommit


@dataclass(kw_only=True)
class A2UIOperationsEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Emit self-contained canonical A2UI v1.0 operations on the active AG-UI stream."""

    surface_id: str
    operations: list[dict[str, Any]] = field(default_factory=list)
    replace: bool = True

    def to_agui_event(self) -> Any:
        from ag_ui.core import ActivitySnapshotEvent

        return ActivitySnapshotEvent(
            message_id=self.surface_id,
            activity_type=A2UI_ACTIVITY_TYPE,
            content={A2UI_OPERATIONS_KEY: list(self.operations)},
            replace=self.replace,
        )


class JournaledCustomEvent(_AgUICustomEvent):
    """`CustomEvent` subclass marking an event already written to the runtime journal."""


@dataclass(kw_only=True)
class CanvasCommitEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Emit an atomic server-committed `CUSTOM("ara.canvas.commit")` event on the AG-UI stream."""

    commit: CanvasCommit
    already_journaled: bool = False

    def to_agui_event(self) -> Any:
        cls = JournaledCustomEvent if self.already_journaled else _AgUICustomEvent
        return cls(
            name=CANVAS_COMMIT_EVENT_NAME,
            value=self.commit.to_wire_value(),
        )
