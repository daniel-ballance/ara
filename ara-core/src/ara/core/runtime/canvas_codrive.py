"""Bind the Canvas co-driving, Query Recipe, and Module operational services to one Ara runtime."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ag_ui.core import CustomEvent

from ara.core.canvas_presence import CanvasPresenceStore, ViewportPresence
from ara.core.codrive.activity import CanvasActivityEvent
from ara.core.codrive.execution import CanvasToolBindingExecutor
from ara.core.modules.audit import AuditLedger
from ara.core.modules.log_stream import LogStreamRegistry
from ara.core.modules.page_state import PageStateStore
from ara.core.modules.policy import AutonomyPolicyController, load_host_module_policy
from ara.core.modules.reactive import ChangeLogCursorPoller, OnChangeController, SubscriptionCoalescer
from ara.core.modules.state import ModuleDescriptor
from ara.core.modules.triage import DurableTriageCoordinator
from ara.core.protocol import CANVAS_ACTIVITY_EVENT_NAME, CANVAS_PRESENCE_EVENT_NAME
from ara.core.recipes.executor import RecipeExecutor
from ara.core.surface_runtime import SurfaceHandlerRunner
from ara.trust import is_workspace_trusted

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


@dataclass
class ModuleRuntimeServices:
    """Cohesive holder for module operational primitives on `AraRuntime`."""

    page_states: PageStateStore
    autonomy: AutonomyPolicyController
    on_change: OnChangeController
    subscriptions: SubscriptionCoalescer
    audit: AuditLedger
    log_streams: LogStreamRegistry
    triage: DurableTriageCoordinator
    pollers: dict[str, ChangeLogCursorPoller] = field(default_factory=dict)
    mounted: dict[str, ModuleDescriptor] = field(default_factory=dict)

    async def drain(self) -> None:
        for poller in list(self.pollers.values()):
            await poller.aclose()
        await self.on_change.drain()
        await self.subscriptions.aclose()

    async def aclose(self) -> None:
        await self.drain()
        self.pollers.clear()
        self.page_states.clear()
        self.log_streams.clear()
        self.triage.clear()
        self.mounted.clear()


def create_canvas_codrive(
    runtime: AraRuntime,
) -> tuple[
    SurfaceHandlerRunner,
    CanvasPresenceStore,
    CanvasToolBindingExecutor,
    RecipeExecutor,
    ModuleRuntimeServices,
]:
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
    page_states = PageStateStore()
    initial_mode, autonomy_ceiling, host_policy = load_host_module_policy(runtime.workspace_dir)
    autonomy = AutonomyPolicyController(mode=initial_mode, ceiling=autonomy_ceiling, policy=host_policy)
    audit = AuditLedger(runtime.workspace_dir)
    log_streams = LogStreamRegistry()
    triage = DurableTriageCoordinator()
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
        page_states=page_states,
        autonomy=autonomy,
        audit_ledger=audit,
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
    on_change = OnChangeController(
        get_surface_lock=runtime._canvas.surface_lock,
        get_surface_state=lambda tid: runtime.get_surface_state(tid, create_cache=False),
        commit_surface_state=runtime._commit_surface_state,
        resolve_mcp_tool=runtime._extensions.resolve_mcp_tool_for_canvas,
        page_states=page_states,
        is_open=lambda: not runtime._closed,
    )
    page_states.set_on_change(lambda snap, _delta, changed: on_change.schedule_for_change(snap, changed))
    subscriptions = SubscriptionCoalescer(
        is_page_visible=presence.is_page_visible,
        run_recipe=lambda sid, rname: recipes.run_recipe(sid, rname, actor="user"),
        run_binding=executor.run_automatic_binding,
        is_open=lambda: not runtime._closed,
    )
    modules = ModuleRuntimeServices(
        page_states=page_states,
        autonomy=autonomy,
        on_change=on_change,
        subscriptions=subscriptions,
        audit=audit,
        log_streams=log_streams,
        triage=triage,
    )
    return handler, presence, executor, recipes, modules
