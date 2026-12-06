"""Resolve the TUI's startup mode and apply conditional default templates."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ara.tui.transport.protocol import CanvasDefaults, CanvasLayoutMode

if TYPE_CHECKING:
    from ara.tui.canvas_controller import CanvasController

CANVAS_LAYOUTS: tuple[CanvasLayoutMode, ...] = ("auto", "canvas-first", "chat-first")


class CanvasLayout:
    def __init__(self, canvas: CanvasController, mode: CanvasLayoutMode) -> None:
        self._canvas = canvas
        self.mode = mode
        self.defaults = CanvasDefaults()

    @property
    def canvas_first(self) -> bool:
        return (self.defaults.web_layout if self.mode == "auto" else self.mode) == "canvas-first"

    async def start(self) -> None:
        self.defaults = self._canvas.app.transport.canvas_defaults
        self._canvas.follow_agent = self.defaults.follow_agent
        await self.set_mode(self.mode)

    async def cycle(self) -> None:
        await self.set_mode(CANVAS_LAYOUTS[(CANVAS_LAYOUTS.index(self.mode) + 1) % len(CANVAS_LAYOUTS)])

    async def set_mode(self, mode: CanvasLayoutMode) -> None:
        self.mode = mode
        self._canvas.set_canvas_open(self.canvas_first)
        if self.canvas_first:
            await self._canvas.refresh_canvas_pane()
            await self._apply_default()
        self._canvas.update_header()

    async def _apply_default(self) -> None:
        app = self._canvas.app
        name = self.defaults.default_canvas
        if not name or app.state.canvas_order or app.state.canvas_layout_rev or app.state.canvas_user_arranged:
            return
        try:
            commit = await app.transport.apply_canvas_template(name, only_if_pristine=True)
            await self._canvas.apply_commit(commit)
        except Exception as exc:
            await self._canvas.notice(f"Could not apply Canvas template {name!r}: {exc}")
