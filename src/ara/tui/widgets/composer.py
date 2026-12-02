"""Pi-inspired composer bar and live activity strip above it."""

from __future__ import annotations

import re
import time
from typing import Literal

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Static, TextArea

_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_PASTE_FOLD_LINES = 10
_PASTE_FOLD_CHARS = 1000
_PASTE_MARKER_RE = re.compile(r"\[Pasted #\d+ \+\d+ lines\]")

ComposerMode = Literal["idle", "running", "approval"]


class PromptSubmitted(Message):
    """Posted when the user presses Enter (`steer`) or Alt+Enter (`followUp`) in the composer."""

    def __init__(self, text: str, *, mode: Literal["steer", "followUp"] = "steer") -> None:
        super().__init__()
        self.text = text
        self.mode = mode


class WithdrawQueuedRequested(Message):
    """Posted when the user presses Alt+Up to recall the latest queued prompt into the composer."""


class CycleEffortRequested(Message):
    """Posted when the user presses Shift+Tab to cycle reasoning effort."""


class OpenExternalEditorRequested(Message):
    """Posted when the user presses Ctrl+G to edit the current prompt in `$EDITOR`."""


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
            f"[$accent]{_SPINNER_FRAMES[self._frame]}[/] [dim]working{dur} · enter steers · alt+enter queues · esc stops[/dim]"
        )

    def _sync_visibility(self) -> None:
        self._jump.set_class(self.scrolled_up, "visible")
        self.display = self.running or self.scrolled_up


class PromptTextArea(TextArea):
    """Multi-line editor supporting Enter/Alt+Enter, paste folding, Shift+Tab, Alt+Up, Ctrl+G."""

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
        self._pasted_blocks: dict[str, str] = {}
        self._paste_seq: int = 0
        self._last_folded: tuple[str, str, tuple[int, int], tuple[int, int]] | None = None
        self.suggestions_open: bool = False

    def expand_text(self, raw: str | None = None) -> str:
        """Expand any folded `[Pasted #N +M lines]` markers back into their original text."""
        text = self.text if raw is None else raw
        if not self._pasted_blocks:
            return text
        return _PASTE_MARKER_RE.sub(
            lambda m: self._pasted_blocks.get(m.group(0), m.group(0)),
            text,
        )

    def clear_pasted_blocks(self) -> None:
        self._pasted_blocks.clear()
        self._last_folded = None

    def record_history(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            return
        if not self._history or self._history[-1] != stripped:
            self._history.append(stripped)
        self._history_index = None
        self._draft = ""

    def _on_paste(self, event: events.Paste) -> None:
        pasted = event.text or ""
        line_count = len(pasted.splitlines())
        if line_count >= _PASTE_FOLD_LINES or len(pasted) >= _PASTE_FOLD_CHARS:
            event.prevent_default()
            event.stop()
            # Hitting paste twice in a row with the same large payload unfolds it in place.
            if self._last_folded is not None:
                marker, last_text, start_loc, end_loc = self._last_folded
                if (
                    pasted == last_text
                    and self.cursor_location == end_loc
                    and self.get_text_range(start_loc, end_loc) == marker
                ):
                    self._pasted_blocks.pop(marker, None)
                    self._last_folded = None
                    self.replace(pasted, start_loc, end_loc)
                    return

            self._paste_seq += 1
            marker = f"[Pasted #{self._paste_seq} +{max(1, line_count)} lines]"
            self._pasted_blocks[marker] = pasted
            start_loc = min(self.selection.start, self.selection.end)
            self.insert(marker)
            end_loc = self.cursor_location
            self._last_folded = (marker, pasted, start_loc, end_loc)
            return

        self._last_folded = None

    async def _on_key(self, event: events.Key) -> None:
        if self.suggestions_open and event.key in ("up", "down", "tab", "enter", "escape"):
            event.prevent_default()
            event.stop()
            self.post_message(ComposerKeyNavigation(event.key))  # type: ignore[arg-type]
            return

        if event.key == "shift+tab":
            event.prevent_default()
            event.stop()
            self.post_message(CycleEffortRequested())
            return

        if event.key == "ctrl+g":
            event.prevent_default()
            event.stop()
            self.post_message(OpenExternalEditorRequested())
            return

        if event.key == "alt+up":
            event.prevent_default()
            event.stop()
            self.post_message(WithdrawQueuedRequested())
            return

        if event.key in ("enter", "alt+enter"):
            event.prevent_default()
            event.stop()
            expanded = self.expand_text().strip()
            if expanded:
                self.record_history(expanded)
                self.clear()
                self.clear_pasted_blocks()
                mode: Literal["steer", "followUp"] = (
                    "followUp" if event.key == "alt+enter" else "steer"
                )
                self.post_message(PromptSubmitted(expanded, mode=mode))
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
        self.border_title = f" {count} queued (Alt+↑ recalls) " if count > 0 else ""

    def set_mode(self, mode: ComposerMode, *, permission_mode: str = "auto") -> None:
        self.set_class(mode == "running", "-running")
        self.set_class(mode == "approval" or permission_mode == "read-only", "-warning")
        self._glyph.set_class(mode == "approval", "-dimmed")
        if mode == "approval":
            self.editor.placeholder = "waiting for approval — y / n / r / esc"
        elif mode == "running":
            self.editor.placeholder = "Enter steers mid-run · Alt+Enter queues follow-up · Alt+↑ recalls"
        else:
            self.editor.placeholder = "Ask anything (!cmd runs shell · Shift+Tab effort · Ctrl+G editor)"

    def insert_text(self, text: str) -> None:
        self.editor.insert(text)
        self.editor.focus()
