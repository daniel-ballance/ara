"""TUI-only Canvas viewport and preference commands."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from ara.tui.canvas_layout import CANVAS_LAYOUTS
from ara.tui.transport.protocol import CanvasLayoutMode
from ara.tui.widgets.pickers import InlinePickerPanel, PickerOption

if TYPE_CHECKING:
    from ara.tui.canvas_controller import CanvasController


async def execute_canvas_command(canvas: CanvasController, arguments: str) -> bool:
    command, _, value = arguments.strip().lower().partition(" ")
    value = value.strip()
    if not command:
        await canvas.toggle_canvas()
    elif command == "page":
        return await _page_command(canvas, value)
    elif command == "follow":
        if value not in ("", "on", "off"):
            await canvas.notice("Usage: /canvas follow [on|off]", level="warning")
        else:
            await canvas.set_follow(not canvas.follow_agent if not value else value == "on")
            await canvas.notice(f"Canvas follow: {'on' if canvas.follow_agent else 'off'}", level="info")
    elif command == "layout":
        if value in CANVAS_LAYOUTS:
            await canvas.layout.set_mode(cast(CanvasLayoutMode, value))
        elif value:
            await canvas.notice("Usage: /canvas layout [chat-first|canvas-first|auto]", level="warning")
            return True
        await canvas.notice(f"Canvas layout: {canvas.layout_mode}", level="info")
    else:
        return False
    return True


async def _page_command(canvas: CanvasController, page: str) -> bool:
    if page in ("next", "prev"):
        await canvas.step_page(1 if page == "next" else -1)
    elif not page:
        options = [
            PickerOption(value=p["id"], label=p["title"], search_text=f"{p['id']} {p['title']}")
            for p in canvas.app.state.canvas_pages
        ]
        canvas.app.query_one(InlinePickerPanel).open_picker(
            kind="canvas-page", title="Canvas pages", options=options, placeholder="Filter pages…",
        )
    elif page.split()[0] in ("new", "add", "create", "rename", "rm", "remove", "delete"):
        return False  # Mutations belong to the core Canvas command.
    elif not await canvas.show_page(page):
        await canvas.notice(f"No Canvas page named {page!r}.", level="warning")
    return True
