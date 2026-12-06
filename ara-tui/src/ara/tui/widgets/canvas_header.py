"""Canvas page tabs and live status chrome."""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import HorizontalScroll, Vertical
from textual.message import Message
from textual.widgets import Button, Static

from ara.tui.terminal import sanitize_terminal


class CanvasPageTab(Button):
    def __init__(self, page_id: str, label: str, *, current: bool, agent: bool) -> None:
        super().__init__(Text(label), classes="chip-btn canvas-page-tab", compact=True)
        self.page_id = page_id
        self.set_class(current, "canvas-current-page")
        self.set_class(agent, "canvas-agent-page")


class CanvasHeader(Vertical):
    DEFAULT_CLASSES = "canvas-header"

    class PageSelected(Message):
        def __init__(self, page_id: str) -> None:
            super().__init__()
            self.page_id = page_id

    def __init__(self) -> None:
        super().__init__()
        self._tabs: list[tuple[str, str, bool, bool]] = []
        self._status = Static("", classes="canvas-status")
        self._activity = Static("", classes="canvas-activity")
        self._notice = Static("", classes="canvas-notice")

    def compose(self) -> ComposeResult:
        yield HorizontalScroll(classes="canvas-tabs")
        yield self._status
        yield self._activity
        yield self._notice

    async def update_pages(
        self, pages: list[dict[str, Any]], active: str, agent_page: str | None,
    ) -> None:
        tabs = []
        for page in pages:
            pid = page["id"]
            title = sanitize_terminal(str(page["title"]))
            label = f"{title} ({len(page['order'])})"
            tabs.append((pid, f"[{label}]" if pid == active else label, pid == active, pid == agent_page))
        if tabs == self._tabs:
            return
        self._tabs = tabs
        row = self.query_one(".canvas-tabs", HorizontalScroll)
        focused = self.app.focused
        focused_id = focused.page_id if isinstance(focused, CanvasPageTab) else None
        await row.remove_children()
        buttons = [CanvasPageTab(pid, label, current=current, agent=agent) for pid, label, current, agent in tabs]
        if buttons:
            await row.mount(*buttons)
            target = next((button for button in buttons if button.page_id == focused_id), None)
            if target is not None:
                target.focus()
            elif current := next((button for button in buttons if button.page_id == active), None):
                current.scroll_visible(animate=False)

    def update_status(self, *, status: str, activity: str, notice: tuple[str, str] | None) -> None:
        self._show(self._status, status)
        self._show(self._activity, activity)
        self._show(self._notice, notice[0] if notice else "", "red" if notice and notice[1] == "error" else "")

    @staticmethod
    def _show(widget: Static, value: str, style: str = "") -> None:
        widget.update(Text(sanitize_terminal(value), style=style))
        widget.display = bool(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if isinstance(event.button, CanvasPageTab):
            event.stop()
            self.post_message(self.PageSelected(event.button.page_id))
