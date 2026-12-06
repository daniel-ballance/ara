"""Canvas pane visibility, diffed tile reconciliation, footer chip sync, and A2UI action routing."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from ag_ui.core import CustomEvent
from rich.markup import escape
from textual.containers import VerticalScroll
from textual.widgets import Static

from ara.core import StatusChip
from ara.core.protocol import CANVAS_COMMIT_EVENT_NAME
from ara.tui.models import A2UISurfaceItem, CanvasUpdatedAction
from ara.tui.widgets import (
    A2UIActionTriggered,
    A2UICanvasControlRequested,
    A2UIPinRequested,
    A2UISurfaceBlock,
    StatusFooter,
)

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp


class CanvasController:
    """Manages Canvas pane visibility, diffed tile mounts, footer chip sync, and A2UI actions."""

    def __init__(self, app: AraTuiApp) -> None:
        self._app = app
        self.canvas_open: bool = False
        self._refresh_lock = asyncio.Lock()
        self.tile_widgets: dict[str, A2UISurfaceBlock] = {}
        self.tile_items: dict[str, A2UISurfaceItem] = {}
        self.base_status_chips: tuple[StatusChip, ...] = ()
        # Wave 3B hooks: follow-agent reveal and layout mode (state + notices only for now).
        self.follow_agent: bool = True
        self.layout_mode: str = self.LAYOUTS[0]

    LAYOUTS: tuple[str, ...] = ("stack", "focus", "grid")

    def _hint(self, action_id: str, fallback: str) -> str:
        return self._app.key_hint(action_id, fallback)

    def sync_footer_chips(self, footer: StatusFooter | None = None) -> None:
        target = footer
        if target is None:
            footers = self._app.query(StatusFooter)
            if not footers:
                return
            target = footers.first()
        chips = list(self.base_status_chips)
        tile_count = self._app.state.canvas_tile_count()
        if tile_count > 0:
            chips.append(
                StatusChip(
                    id="ara-canvas",
                    label=f"canvas:{tile_count}"
                    + (" [open]" if self.canvas_open else f" ({self._hint('canvas.toggle', '/canvas')})"),
                    tone="accent",
                )
            )
        target.status_chips = tuple(chips)

    def set_canvas_open(self, open_flag: bool) -> None:
        self.canvas_open = open_flag
        transcript = self._app.query_one("#transcript", VerticalScroll)
        canvas_pane = self._app.query_one("#canvas-pane", VerticalScroll)
        if open_flag:
            transcript.add_class("hidden")
            canvas_pane.remove_class("hidden")
        else:
            canvas_pane.add_class("hidden")
            transcript.remove_class("hidden")
        self.sync_footer_chips()

    async def refresh_canvas_pane(self) -> None:
        async with self._refresh_lock:
            canvas_pane = self._app.query_one("#canvas-pane", VerticalScroll)
            header = canvas_pane.query_one(".canvas-header", Static)
            pages = self._app.state.canvas_pages
            active_pid = self._app.state.resolved_active_page_id()
            tiles = self._app.state.active_page_canvas_tiles()
            noun = "tile" if len(tiles) == 1 else "tiles"
            toggle = escape(self._hint("canvas.toggle", "/canvas"))
            if len(pages) > 1:
                tabs = " · ".join(
                    f"[b]▸ {escape(str(p['title']))} ({len(p.get('order') or [])})[/b]"
                    if p["id"] == active_pid
                    else f"{escape(str(p['title']))} ({len(p.get('order') or [])})"
                    for p in pages
                )
                prev, nxt = self._hint("canvas.page_prev", ""), self._hint("canvas.page_next", "")
                nav = escape(f"{prev}/{nxt} pages" if prev and nxt else "/canvas page <id>")
                header.update(f"Canvas: {tabs} — {nav} · {toggle} to close")
            else:
                header.update(f"Canvas ({len(tiles)} {noun}) — Esc or {toggle} to return to chat")
            live = {tile.id for tile in tiles}
            for iid in self.tile_widgets.keys() - live:
                await self.tile_widgets.pop(iid).remove()
                self.tile_items.pop(iid, None)
            for tile in tiles:
                widget = self.tile_widgets.get(tile.id)
                if widget is None:
                    widget = A2UISurfaceBlock(
                        tile, custom_renderers=self._app.customizations.a2ui_components
                    )
                    await canvas_pane.mount(widget)
                    self.tile_widgets[tile.id] = widget
                elif self.tile_items[tile.id] != tile:
                    await widget.refresh_from_item(
                        tile, custom_renderers=self._app.customizations.a2ui_components
                    )
                self.tile_items[tile.id] = tile
            previous = header
            for tile in tiles:
                widget = self.tile_widgets[tile.id]
                if canvas_pane.children[canvas_pane.children.index(previous) + 1] is not widget:
                    canvas_pane.move_child(widget, after=previous)
                previous = widget

    async def goto_page(self, number: int) -> bool:
        """Open Canvas on the 1-based page `number` (leader `1..9`)."""
        pages = self._app.state.canvas_pages
        if not 1 <= number <= len(pages):
            self._app.notify(f"No Canvas page {number} ({len(pages)} page(s))", timeout=1.5)
            return False
        self._app.state.active_canvas_page_id = str(pages[number - 1]["id"])
        self.set_canvas_open(True)
        await self.refresh_canvas_pane()
        return True

    async def step_page(self, delta: int) -> bool:
        """Cycle to the previous/next Canvas page (`[` / `]`)."""
        pages = self._app.state.canvas_pages
        ids = [str(p["id"]) for p in pages]
        if not ids:
            return False
        current = self._app.state.resolved_active_page_id()
        idx = ids.index(current) if current in ids else 0
        return await self.goto_page((idx + delta) % len(ids) + 1)

    def toggle_follow(self) -> None:
        self.follow_agent = not self.follow_agent
        self._app.notify(f"Canvas follow: {'on' if self.follow_agent else 'off'}", timeout=1.5)

    def cycle_layout(self) -> None:
        self.layout_mode = self.LAYOUTS[(self.LAYOUTS.index(self.layout_mode) + 1) % len(self.LAYOUTS)]
        self._app.notify(f"Canvas layout: {self.layout_mode}", timeout=1.5)

    async def toggle_canvas(self) -> None:
        next_open = not self.canvas_open
        self.set_canvas_open(next_open)
        if next_open:
            await self.refresh_canvas_pane()

    async def handle_canvas_updated(
        self, action: CanvasUpdatedAction, footer: StatusFooter
    ) -> bool:
        """Handle `CanvasUpdatedAction`. Returns `True` if resync re-hydrated state."""
        if action.needs_resync:
            try:
                proj = await self._app.transport.get_surfaces()
                if (
                    isinstance(proj, dict)
                    and isinstance(proj.get("canvasRev"), int)
                    and proj["canvasRev"] >= self._app.state.canvas_rev
                ):
                    await self._app._apply_actions(self._app.state.hydrate_surfaces(proj))
                    return True
            except Exception:
                pass
        self.sync_footer_chips(footer)
        if action.tile_count == 0 and self.canvas_open:
            self.set_canvas_open(False)
        elif action.reveal_hint == "user" and action.tile_count > 0:
            self.set_canvas_open(True)
        if self.canvas_open or self.tile_widgets:
            await self.refresh_canvas_pane()
        return False

    async def handle_pin(self, message: A2UIPinRequested) -> None:
        try:
            commit = await self._app.transport.promote_surface(message.instance_id)
            if isinstance(commit, dict):
                await self._app._apply_actions(
                    self._app.state.apply(CustomEvent(name=CANVAS_COMMIT_EVENT_NAME, value=commit))
                )
        except Exception as exc:
            await self._app._apply_actions(
                self._app.state.add_notice(f"Pin failed: {exc}", level="error")
            )

    async def handle_canvas_control(self, message: A2UICanvasControlRequested) -> None:
        if message.op == "jump":
            self.set_canvas_open(True)
            await self.refresh_canvas_pane()
            return
        if message.op in ("move_up", "move_down"):
            ids = [t.instance_id for t in self._app.state.canvas_tiles() if t.instance_id]
            if message.instance_id not in ids:
                return
            idx = ids.index(message.instance_id)
            nxt = idx - 1 if message.op == "move_up" else idx + 1
            if 0 <= nxt < len(ids):
                ids[idx], ids[nxt] = ids[nxt], ids[idx]
                commit = await self._app.transport.arrange_canvas(ids)
                if isinstance(commit, dict):
                    await self._app._apply_actions(
                        self._app.state.apply(CustomEvent(name=CANVAS_COMMIT_EVENT_NAME, value=commit))
                    )
            return
        if message.op == "dismiss":
            commit = await self._app.transport.dismiss_surface(message.instance_id)
            if isinstance(commit, dict):
                await self._app._apply_actions(
                    self._app.state.apply(CustomEvent(name=CANVAS_COMMIT_EVENT_NAME, value=commit))
                )

    async def handle_a2ui_action(self, message: A2UIActionTriggered) -> None:
        # Plugin-owned namespaced surfaces (`<plugin>:<local>`) dispatch directly (0 LLM tokens).
        if ":" in message.surface_id:
            self._app._spawn_extension_stream(
                lambda: self._app.transport.dispatch_action(
                    message.surface_id,
                    message.name,
                    source_component_id=message.source_component_id,
                    timestamp=message.timestamp,
                    context=message.context,
                    user_message=message.user_message,
                ),
                label=f"Action {message.name}",
            )
            return

        # Model-authored managed Canvas/inline surfaces use unified surface-action endpoint
        # (supports both idle turn and mid-run steer without routing through `/` or `!` parsing).
        if message.instance_id:
            if self._app._active_interrupt_card is not None or self._app._turns.inline_shell_running:
                await self._app._apply_actions(
                    self._app.state.add_notice(
                        "Finish the pending interaction before clicking this button.", level="warning"
                    )
                )
                return
            try:
                res = await self._app.transport.trigger_surface_action(
                    message.instance_id,
                    message.surface_id,
                    message.name,
                    label=message.user_message or message.name,
                    payload=message.context,
                    data_model=message.data_model,
                    source_component_id=message.source_component_id,
                    timestamp=message.timestamp,
                    user_message=message.user_message,
                )
            except Exception as exc:
                await self._app._apply_actions(
                    self._app.state.add_notice(f"Surface action failed: {exc}", level="error")
                )
                return
            if isinstance(res, dict):
                if isinstance(res.get("message"), str) and res["message"].strip():
                    await self._app._apply_actions(self._app.state.add_notice(res["message"], level="info"))
                if res.get("mode") in ("turn", "code+prompt") and isinstance(res.get("prompt"), str):
                    if self._app._is_busy:
                        await self._app._apply_actions(
                            self._app.state.add_notice("Another operation is already running.", level="warning")
                        )
                        return
                    await self._app._dismiss_welcome()
                    if not self._app._is_busy:
                        await self._app._turns.start_run(prompt=res["prompt"])
            return

        action_envelope: dict[str, Any] = {
            "version": "1.0",
            "action": {
                "name": message.name,
                "surfaceId": message.surface_id,
                "sourceComponentId": message.source_component_id,
                "timestamp": message.timestamp,
                "context": message.context,
                **({"userMessage": message.user_message} if message.user_message else {}),
            },
        }
        summary = message.user_message or f"A2UI action `{message.name}` on `{message.surface_id}`"
        await self._app._turns.submit_a2ui_action(action_envelope, summary=summary)
