"""Bind the Canvas co-driving services to one Ara runtime."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ag_ui.core import CustomEvent

from ara.core.canvas_presence import CanvasPresenceStore, ViewportPresence
from ara.core.codrive.activity import CanvasActivityEvent
from ara.core.codrive.execution import CanvasToolBindingExecutor
from ara.core.protocol import CANVAS_ACTIVITY_EVENT_NAME, CANVAS_PRESENCE_EVENT_NAME
from ara.core.recipes.executor import RecipeExecutor
from ara.core.surface_runtime import SurfaceHandlerRunner
from ara.trust import is_workspace_trusted

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


def create_canvas_codrive(
    runtime: AraRuntime,
) -> tuple[SurfaceHandlerRunner, CanvasPresenceStore, CanvasToolBindingExecutor, RecipeExecutor]:
    presence_loop: asyncio.AbstractEventLoop | None = None

    def publish_presence(thread_id: str, peers: list[ViewportPresence]) -> None:
        nonlocal presence_loop
        if runtime._closed:
            return
        try:
            presence_loop = asyncio.get_running_loop()
        except RuntimeError:
            if presence_loop is not None and presence_loop.is_running():
                presence_loop.call_soon_threadsafe(publish_presence, thread_id, peers)
                return
        event = CustomEvent(
            name=CANVAS_PRESENCE_EVENT_NAME,
            value={"threadId": thread_id, "peers": [peer.to_wire() for peer in peers]},
        )
        runtime._record_journal_event(thread_id, event)
        runtime.publish_event(event, thread_id=thread_id)

    def publish_activity(thread_id: str, activity: CanvasActivityEvent) -> None:
        event = CustomEvent(name=CANVAS_ACTIVITY_EVENT_NAME, value=activity.to_wire_value())
        runtime._record_journal_event(thread_id, event)
        runtime.publish_event(event, thread_id=thread_id)

    handler = SurfaceHandlerRunner()
    presence = CanvasPresenceStore(on_change=publish_presence)
    executor = CanvasToolBindingExecutor(
        runtime_id=runtime._runtime_id,
        get_surface_lock=runtime._canvas.surface_lock,
        get_surface_state=lambda tid: runtime.get_surface_state(tid, create_cache=False),
        commit_surface_state=runtime._commit_surface_state,
        publish_activity=publish_activity,
        resolve_mcp_tool=runtime._extensions.resolve_mcp_tool_for_canvas,
        is_workspace_trusted=lambda: is_workspace_trusted(runtime.workspace_dir),
        is_open=lambda: not runtime._closed,
        run_monty_handler=handler.execute,
        record_user_event=presence.record_event,
        spawn_bg_task=runtime._spawn_bg_task,
    )
    recipes = RecipeExecutor(
        get_surface_lock=runtime._canvas.surface_lock,
        get_surface_state=lambda tid: runtime.get_surface_state(tid, create_cache=False),
        commit_surface_state=runtime._commit_surface_state,
        publish_activity=publish_activity,
        resolve_mcp_tool=runtime._extensions.resolve_mcp_tool_for_canvas,
        run_pure_function=handler.execute_pure_function,
        is_open=lambda: not runtime._closed,
    )
    return handler, presence, executor, recipes
