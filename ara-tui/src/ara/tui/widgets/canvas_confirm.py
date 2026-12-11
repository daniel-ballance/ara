"""Confirmation UI for a server-pinned Canvas MCP call."""

from __future__ import annotations

from typing import Any

from pydantic_core import to_json
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Static

from ara.tui.terminal import sanitize_terminal


class CanvasConfirmCard(Vertical):
    DEFAULT_CLASSES = "interrupt-card canvas-confirm-card"
    BINDINGS = [
        Binding("y", "run", "Run", show=False),
        Binding("n,escape", "cancel", "Cancel", show=False),
    ]

    class Decided(Message):
        def __init__(self, card: CanvasConfirmCard, *, approved: bool) -> None:
            super().__init__()
            self.card = card
            self.approved = approved

    def __init__(self, confirmation: dict[str, Any]) -> None:
        super().__init__()
        self._confirmation = confirmation
        self._decided = False

    def compose(self) -> ComposeResult:
        info = self._confirmation
        tool = str(info.get("tool") or "MCP tool")
        server = str(info.get("server") or "")
        name = tool if not server or tool.startswith(server + ":") else f"{server}:{tool}"
        title = Text(sanitize_terminal(name), style="bold")
        if info.get("destructive"):
            title.append("  DESTRUCTIVE", style="bold red")
        if info.get("trustedTemplate") is False:
            title.append("  model-authored", style="yellow")
        yield Static(title, classes="interrupt-title")
        yield Static(Text(sanitize_terminal(str(info.get("reason") or "Run this MCP tool?"))))
        details = info.get("args", {})
        if info.get("preview") or info.get("planDigest"):
            details = {"preview": info.get("preview"), "planDigest": info.get("planDigest"), "args": details}
        rendered = to_json(details, indent=2, ensure_ascii=True).decode()
        yield VerticalScroll(Static(Text(rendered)), classes="approval-details")
        yield Horizontal(
            Button("Cancel (n)", id="canvas-confirm-cancel", classes="chip-btn chip-deny", compact=True),
            Button("Run (y)", id="canvas-confirm-run", classes="chip-btn chip-approve", compact=True),
            classes="interrupt-actions",
        )

    def on_mount(self) -> None:
        self.query_one("#canvas-confirm-cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._decide(event.button.id == "canvas-confirm-run")

    def action_run(self) -> None:
        self._decide(True)

    def action_cancel(self) -> None:
        self._decide(False)

    def _decide(self, approved: bool) -> None:
        if not self._decided:
            self._decided = True
            self.post_message(self.Decided(self, approved=approved))
