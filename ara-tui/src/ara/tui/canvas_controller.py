"""Canvas pane reconciliation, page navigation, and TUI event routing."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Literal

from ag_ui.core import CustomEvent
from pydantic import ValidationError
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Input, Static, TextArea

from ara.core import StatusChip
from ara.core.codrive.activity import CanvasActivityEvent
from ara.core.protocol import (
    CANVAS_ACTIVITY_EVENT_NAME,
    CANVAS_COMMIT_EVENT_NAME,
    CANVAS_PRESENCE_EVENT_NAME,
    JOURNAL_GAP_EVENT_NAME,
)
from ara.tui.canvas_actions import CanvasActions
from ara.tui.canvas_activity import CanvasActivity, CanvasPresence, CanvasViewport
from ara.tui.canvas_drafts import CanvasDrafts
from ara.tui.canvas_layout import CanvasLayout
from ara.tui.models import A2UISurfaceItem, CanvasUpdatedAction
from ara.tui.transport.protocol import CanvasLayoutMode
from ara.tui.widgets import A2UIActionTriggered, A2UICanvasControlRequested, A2UISurfaceBlock, Composer, StatusFooter
from ara.tui.widgets.a2ui.capabilities import tui_custom_component_specs
from ara.tui.widgets.canvas_header import CanvasHeader

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp


class CanvasController:
    def __init__(self, app: AraTuiApp, layout: CanvasLayoutMode) -> None:
        self.app = app
        self.canvas_open = False
        self._tile_count = 0
        self._refresh_lock = asyncio.Lock()
        self.tile_widgets: dict[str, A2UISurfaceBlock] = {}
        self.tile_items: dict[str, A2UISurfaceItem] = {}
        self.base_status_chips: tuple[StatusChip, ...] = ()
        self.follow_agent = True
        self.layout = CanvasLayout(self, layout)
        self.actions = CanvasActions(self)
        self.activity = CanvasActivity()
        self.presence = CanvasPresence(self)
        self.drafts = CanvasDrafts(self)
        self._agent_page: str | None = None
        self._deferred_follow: tuple[str, str | None] | None = None
        self._notice: tuple[str, str] | None = None

    @property
    def layout_mode(self) -> CanvasLayoutMode:
        return self.layout.mode

    def sync_footer_chips(self, footer: StatusFooter | None = None) -> None:
        if footer is None:
            footers = self.app.query(StatusFooter)
            if not footers:
                return
            footer = footers.first()
        chips = list(self.base_status_chips)
        tile_count = self.app.state.canvas_tile_count()
        if tile_count:
            hint = self.app.key_hint("canvas.toggle", "/canvas")
            suffix = " [open]" if self.canvas_open else f" ({hint})"
            chips.append(StatusChip(id="ara-canvas", label=f"canvas:{tile_count}{suffix}", tone="accent"))
        footer.status_chips = tuple(chips)

    def set_canvas_open(self, opened: bool) -> None:
        self.canvas_open = opened
        view = self.app.query_one("#canvas-view", Vertical)
        self.app.query_one("#transcript", VerticalScroll).set_class(opened, "hidden")
        view.set_class(not opened, "hidden")
        if not opened:
            self._deferred_follow = None
            focused = self.app.focused
            if focused is not None and view in focused.ancestors:
                self.app.query_one(Composer).editor.focus()
        self.sync_footer_chips()
        self.update_viewport()

    async def toggle_canvas(self) -> None:
        self.set_canvas_open(not self.canvas_open)
        if self.canvas_open:
            await self.refresh_canvas_pane()

    def update_header(self) -> None:
        if self.app._unmounting or not self.canvas_open or not (headers := self.app.query(CanvasHeader)):
            return
        app = self.app
        prev, nxt = app.key_hint("canvas.page_prev"), app.key_hint("canvas.page_next")
        hints = [
            f"{app.key_hint('canvas.toggle', '/canvas')} chat",
            f"{prev}/{nxt} pages" if prev and nxt else "/canvas page",
            f"{app.key_hint('canvas.layout_cycle', '/canvas layout')} layout",
        ]
        status = [f"follow: {'on' if self.follow_agent else 'off'}"]
        if self._agent_page != app.state.resolved_active_page_id():
            page = next((p for p in app.state.canvas_pages if p["id"] == self._agent_page), None)
            if page is not None:
                status.append(f"agent on {page['title']}")
        peers = len(self.presence.peers)
        if peers:
            status.append(f"{peers} {'peer' if peers == 1 else 'peers'}")
        headers.first().update_status(
            status=" · ".join(status + hints), activity=self.activity.label, notice=self._notice,
        )

    def tick(self) -> None:
        if self.activity.running:
            self.update_header()

    async def _update_page_tabs(self) -> None:
        state = self.app.state
        await self.app.query_one(CanvasHeader).update_pages(
            state.canvas_pages, state.resolved_active_page_id(), self._agent_page,
        )

    async def refresh_canvas_pane(self) -> None:
        async with self._refresh_lock:
            app = self.app
            pane = app.query_one("#canvas-pane", VerticalScroll)
            tiles = app.state.active_page_canvas_tiles()
            await self._update_page_tabs()
            self.update_header()
            live = {tile.id for tile in tiles}
            for iid in self.tile_widgets.keys() - live:
                await self.tile_widgets.pop(iid).remove()
                self.tile_items.pop(iid, None)
            empty = pane.query_one("#canvas-empty", Static)
            empty.display = not tiles
            previous = empty
            for tile in tiles:
                widget = self.tile_widgets.get(tile.id)
                if widget is None:
                    widget = A2UISurfaceBlock(
                        tile,
                        custom_renderers=app.customizations.a2ui_components,
                        custom_specs=tui_custom_component_specs(app.customizations),
                        canvas_drafts=self.drafts,
                    )
                    await pane.mount(widget)
                    self.tile_widgets[tile.id] = widget
                elif self.tile_items[tile.id] != tile:
                    await widget.refresh_from_item(
                        tile,
                        custom_renderers=app.customizations.a2ui_components,
                        custom_specs=tui_custom_component_specs(app.customizations),
                    )
                self.tile_items[tile.id] = tile
                if pane.children[pane.children.index(previous) + 1] is not widget:
                    pane.move_child(widget, after=previous)
                previous = widget
        self.update_viewport()

    def _focused_tile(self) -> A2UISurfaceBlock | None:
        focus = self.app.focused
        if focus is not None:
            return next((node for node in focus.ancestors if isinstance(node, A2UISurfaceBlock)), None)
        return None

    def update_viewport(self) -> None:
        state = self.app.state
        viewport = None
        if self.canvas_open and not self.app._unmounting and state.active_thread_id:
            tile = self._focused_tile()
            iid = tile.instance_id if tile is not None else None
            pid = state.resolved_active_page_id()
            focus = iid if iid and state.canvas_page_for(iid) == pid else None
            viewport = CanvasViewport(state.active_thread_id, pid, focus)
        self.presence.set_viewport(viewport)

    async def goto_page(self, number: int) -> bool:
        pages = self.app.state.canvas_pages
        if not 1 <= number <= len(pages):
            self.app.notify(f"No Canvas page {number} ({len(pages)} page(s))", timeout=1.5)
            return False
        return await self.show_page(pages[number - 1]["id"])

    async def step_page(self, delta: int) -> bool:
        ids = [page["id"] for page in self.app.state.canvas_pages]
        if not ids:
            return False
        index = ids.index(self.app.state.resolved_active_page_id())
        return await self.goto_page((index + delta) % len(ids) + 1)

    async def show_page(self, page_id: str, *, instance_id: str | None = None) -> bool:
        state = self.app.state
        if not state.select_canvas_page(page_id):
            return False
        if (tile := self._focused_tile()) is not None and tile.instance_id:
            self.drafts.schedule(tile.instance_id)
        self._deferred_follow = None
        self.set_canvas_open(True)
        await self.refresh_canvas_pane()
        if instance_id is not None and (widget := self.tile_widgets.get(instance_id)) is not None:
            widget.scroll_visible(animate=False)
        else:
            self.app.query_one("#canvas-pane", VerticalScroll).scroll_home(animate=False)
        return True

    async def set_follow(self, follow: bool) -> None:
        self.follow_agent = follow
        if not follow:
            self._deferred_follow = None
        if self.canvas_open:
            await self.refresh_canvas_pane()

    def _following_blocked(self) -> bool:
        return self.app._active_interrupt_card is not None or (
            isinstance(self.app.focused, (Input, TextArea)) and self._focused_tile() is not None
        )

    async def follow_deferred(self) -> None:
        if self._deferred_follow is not None and not self._following_blocked():
            page, instance = self._deferred_follow
            self._deferred_follow = None
            if self.canvas_open and self.follow_agent:
                await self.show_page(page, instance_id=instance)

    async def _follow(self, page_id: str, instance_id: str | None) -> None:
        self._agent_page = page_id
        if self.canvas_open and self.follow_agent and page_id != self.app.state.resolved_active_page_id():
            self._deferred_follow = (page_id, instance_id)
            await self.follow_deferred()
        elif self._deferred_follow is not None:
            self._deferred_follow = None

    async def handle_event(self, event: Any) -> bool:
        if not isinstance(event, CustomEvent) or not isinstance(value := event.value, dict):
            return False
        if event.name not in (CANVAS_ACTIVITY_EVENT_NAME, CANVAS_PRESENCE_EVENT_NAME, JOURNAL_GAP_EVENT_NAME):
            return False
        if value.get("threadId") != self.app.state.active_thread_id:
            return True
        if event.name == CANVAS_ACTIVITY_EVENT_NAME:
            try:
                activity = CanvasActivityEvent.model_validate(value)
            except ValidationError:
                return True
            if self.activity.apply(activity) and activity.actor == "model" and activity.phase == "running":
                await self._follow(activity.page_id, activity.instance_id)
                if self.canvas_open:
                    async with self._refresh_lock:
                        await self._update_page_tabs()
        elif event.name == CANVAS_PRESENCE_EVENT_NAME:
            self.presence.update_peers(value.get("peers"))
        else:
            self.activity = CanvasActivity()
            self.presence.update_peers([])
            self._agent_page = self._deferred_follow = None
            await self.hydrate()
        self.update_header()
        return True

    async def hydrate(self) -> bool:
        thread = self.app.transport.thread_id
        try:
            projection = await self.app.transport.get_surfaces()
        except Exception:
            return False
        if (
            isinstance(projection, dict) and thread == self.app.state.active_thread_id
            and thread == self.app.transport.thread_id
            and isinstance(projection.get("canvasRev"), int)
            and projection["canvasRev"] >= self.app.state.canvas_rev
        ):
            await self.app._apply_actions(self.app.state.hydrate_surfaces(projection))
            return True
        return False

    async def handle_canvas_updated(self, action: CanvasUpdatedAction, footer: StatusFooter) -> None:
        if action.needs_resync:
            await self.hydrate()
        state = self.app.state
        live_ids = {iid for iid in state.canvas_order if self.surface_data(iid) is not None}
        self.drafts.prune(live_ids)
        self.activity.prune({
            iid for iid, record in state.surfaces_by_id.items()
            if record.get("placement") in ("canvas", "inline") and not record.get("stale")
        })
        await self.actions.reconcile()
        self.sync_footer_chips(footer)
        previous_count, self._tile_count = self._tile_count, state.canvas_tile_count()
        if action.reveal_hint == "user":
            if action.page_id and await self.show_page(action.page_id, instance_id=action.instance_id):
                return
            if self._tile_count:
                self.set_canvas_open(True)
        elif action.actor == "model" and action.page_id:
            await self._follow(action.page_id, action.instance_id)
        if previous_count and not self._tile_count and not self.layout.canvas_first:
            self.set_canvas_open(False)
        if self.canvas_open or self.tile_widgets:
            await self.refresh_canvas_pane()

    def surface_data(self, instance_id: str) -> dict[str, Any] | None:
        record = self.app.state.surfaces_by_id.get(instance_id, {})
        if record.get("placement") != "canvas" or record.get("stale"):
            return None
        payload = record.get("payload")
        model = payload.get("dataModel", payload.get("data")) if isinstance(payload, dict) else None
        return model if isinstance(model, dict) else {}

    async def apply_commit(self, commit: Any) -> None:
        if isinstance(commit, dict):
            await self.app._apply_actions(self.app.state.apply(CustomEvent(name=CANVAS_COMMIT_EVENT_NAME, value=commit)))

    async def notice(self, message: str, *, level: Literal["info", "warning", "error"] = "error") -> None:
        self._notice = (message, level)
        self.update_header()
        await self.app._apply_actions(self.app.state.add_notice(message, level=level))

    async def handle_pin(self, instance_id: str) -> None:
        try:
            await self.apply_commit(await self.app.transport.promote_surface(instance_id))
        except Exception as exc:
            await self.notice(f"Pin failed: {exc}")

    async def handle_canvas_control(self, message: A2UICanvasControlRequested) -> None:
        iid = message.instance_id
        try:
            if message.op == "jump":
                if pid := self.app.state.canvas_page_for(iid):
                    await self.show_page(pid, instance_id=iid)
            elif message.op in ("move_up", "move_down"):
                await self._reorder(iid, -1 if message.op == "move_up" else 1)
            elif message.op == "dismiss":
                await self.apply_commit(await self.app.transport.dismiss_surface(iid))
        except Exception as exc:
            await self.notice(f"Canvas action failed: {exc}")

    async def _reorder(self, instance_id: str, offset: int) -> None:
        state = self.app.state
        page_id = state.resolved_active_page_id()
        order = next((list(page["order"]) for page in state.canvas_pages if page["id"] == page_id), [])
        if instance_id not in order:
            return
        index = order.index(instance_id)
        target = index + offset
        if 0 <= target < len(order):
            order[index], order[target] = order[target], order[index]
            await self.apply_commit(await self.app.transport.arrange_canvas(
                order, page_id=page_id, expected_layout_rev=state.canvas_layout_rev,
            ))

    async def handle_a2ui_action(self, message: A2UIActionTriggered) -> None:
        app = self.app
        if ":" in message.surface_id:
            async def dispatch():
                if message.instance_id and not await self.drafts.flush(message.instance_id):
                    return
                async for event in app.transport.dispatch_action(
                    message.surface_id, message.name, source_component_id=message.source_component_id,
                    timestamp=message.timestamp, context=message.context, user_message=message.user_message,
                ):
                    yield event

            app._spawn_extension_stream(dispatch, label=f"Action {message.name}")
        elif message.instance_id:
            await self.actions.start(message, message.instance_id)
        else:
            envelope = {
                "version": "1.0",
                "action": {
                    "name": message.name, "surfaceId": message.surface_id,
                    "sourceComponentId": message.source_component_id, "timestamp": message.timestamp,
                    "context": message.context,
                    **({"userMessage": message.user_message} if message.user_message else {}),
                },
            }
            summary = message.user_message or f"A2UI action `{message.name}` on `{message.surface_id}`"
            await app._turns.submit_a2ui_action(envelope, summary=summary)

    async def reset_thread(self) -> None:
        self.presence.set_viewport(None)
        await self.actions.reset()
        await self.drafts.reset()
        self.presence.update_peers([])
        self.activity = CanvasActivity()
        self._agent_page = self._deferred_follow = self._notice = None
        self.app.state.active_canvas_page_id = "main"
        if not self.layout.canvas_first and self.canvas_open:
            self.set_canvas_open(False)

    async def close(self) -> None:
        await self.actions.reset()
        await self.drafts.reset()
        await self.presence.close()
