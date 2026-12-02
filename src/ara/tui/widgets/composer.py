"""Pi-inspired composer bar and live activity strip above it."""

from __future__ import annotations

import time
from typing import Literal

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Static, TextArea

_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

ComposerMode = Literal["idle", "running", "approval"]


class PromptSubmitted(Message):
    """Posted when the user presses Enter in the composer."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text


class ComposerKeyNavigation(Message):
    """Posted when the autocomplete popup is open and the user presses navigation/accept keys."""

    def __init__(self, key: Literal["up", "down", "tab", "enter", "escape"]) -> None:
        super().__init__()
        self.key = key


class ActivityBar(Horizontal):
    """1-row status strip directly above the composer: spinner/elapsed left, `↓ latest` right."""

    DEFAULT_CLASSES = "activity-bar"

    running: reactive[bool] = reactive(False)
    scrolled_up: reactive[bool] = reactive(False)
    _frame: reactive[int] = reactive(0)

    def __init__(self) -> None:
        super().__init__()
        self._started_at: float = 0.0
        self._timer = None
        self._left = Static("", id="activity-status", classes="activity-left")
        self._jump = Static("↓ latest", id="jump-latest", classes="activity-jump")

    def compose(self) -> ComposeResult:
        yield self._left
        yield self._jump

    def on_mount(self) -> None:
        self._sync_visibility()

    def watch_running(self, running: bool) -> None:
        if running:
            self._started_at = time.monotonic()
            if self._timer is None:
                self._timer = self.set_interval(0.1, self._tick)
        else:
            if self._timer is not None:
                self._timer.stop()
                self._timer = None
            self._left.update("")
        self._sync_visibility()

    def watch_scrolled_up(self, _scrolled_up: bool) -> None:
        self._sync_visibility()

    def _tick(self) -> None:
        self._frame = (self._frame + 1) % len(_SPINNER_FRAMES)
        elapsed = int(time.monotonic() - self._started_at)
        dur = f" {elapsed}s" if elapsed >= 1 else ""
        self._left.update(
            f"[$accent]{_SPINNER_FRAMES[self._frame]}[/] [dim]working{dur} · esc to interrupt[/dim]"
        )

    def _sync_visibility(self) -> None:
        self._jump.set_class(self.scrolled_up, "visible")
        self.display = self.running or self.scrolled_up


class PromptTextArea(TextArea):
    """Multi-line editor where Enter submits and Ctrl+J / Shift+Enter inserts a newline."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(
            placeholder="Ask anything",
            soft_wrap=True,
            show_line_numbers=False,
            highlight_cursor_line=False,
            compact=True,
            **kwargs,  # type: ignore[arg-type]
        )
        self._history: list[str] = []
        self._history_index: int | None = None
        self._draft: str = ""
        self.suggestions_open: bool = False

    def record_history(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            return
        if not self._history or self._history[-1] != stripped:
            self._history.append(stripped)
        self._history_index = None
        self._draft = ""

    async def _on_key(self, event: events.Key) -> None:
        if self.suggestions_open and event.key in ("up", "down", "tab", "enter", "escape"):
            event.prevent_default()
            event.stop()
            self.post_message(ComposerKeyNavigation(event.key))  # type: ignore[arg-type]
            return

        if event.key == "enter":
            event.prevent_default()
            event.stop()
            text = self.text.strip()
            if text:
                self.record_history(text)
                self.clear()
                self.post_message(PromptSubmitted(text))
            return

        if event.key in ("shift+enter", "ctrl+j"):
            event.prevent_default()
            event.stop()
            self.insert("\n")
            return

        if event.key == "up" and self.cursor_location[0] == 0 and self._history:
            if self._history_index is None:
                self._draft = self.text
                self._history_index = len(self._history) - 1
            elif self._history_index > 0:
                self._history_index -= 1
            else:
                return
            event.prevent_default()
            event.stop()
            self.load_text(self._history[self._history_index])
            return

        if (
            event.key == "down"
            and self._history_index is not None
            and self.cursor_location[0] >= self.document.line_count - 1
        ):
            event.prevent_default()
            event.stop()
            if self._history_index < len(self._history) - 1:
                self._history_index += 1
                self.load_text(self._history[self._history_index])
            else:
                self._history_index = None
                self.load_text(self._draft)
            return

        await super()._on_key(event)


class Composer(Horizontal):
    """Minimal horizontal-ruled prompt bar with state-tinted rules and border-title queue."""

    DEFAULT_CLASSES = "composer-bar"

    def __init__(self) -> None:
        super().__init__()
        self._glyph = Static("›", classes="composer-glyph")
        self.editor = PromptTextArea(id="composer-input")

    def compose(self) -> ComposeResult:
        yield self._glyph
        yield self.editor

    def set_queue_count(self, count: int) -> None:
        self.border_title = f" {count} queued " if count > 0 else ""

    def set_mode(self, mode: ComposerMode, *, permission_mode: str = "auto") -> None:
        self.set_class(mode == "running", "-running")
        self.set_class(mode == "approval" or permission_mode == "read-only", "-warning")
        self._glyph.set_class(mode == "approval", "-dimmed")
        if mode == "approval":
            self.editor.placeholder = "waiting for approval — y / n / r / esc"
        elif mode == "running":
            self.editor.placeholder = "Queue a follow-up…"
        else:
            self.editor.placeholder = "Ask anything"

    def insert_text(self, text: str) -> None:
        self.editor.insert(text)
        self.editor.focus()
