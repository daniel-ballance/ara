"""Pi-inspired composer bar, attachment strip, context menu, and live activity strip."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from rich.markup import escape
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Static, TextArea

from ara.core.attachments import MAX_ATTACHMENTS_PER_MESSAGE
from ara.tui.clipboard import ClipboardAttachment, parse_pasted_file_paths

_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_PASTE_FOLD_LINES = 10
_PASTE_FOLD_CHARS = 1000
_PASTE_MARKER_RE = re.compile(r"\[Pasted #\d+ \+\d+ lines\]")

ComposerMode = Literal["idle", "running", "approval", "question"]
ContextMenuAction = Literal["paste", "copy", "cut", "clear_attachments"]


class PromptSubmitted(Message):
    """Posted when the user submits the composer (`steer`) or queues it via `composer.queue` (`followUp`)."""

    def __init__(
        self,
        text: str,
        *,
        mode: Literal["steer", "followUp"] = "steer",
        attachments: Sequence[ClipboardAttachment] = (),
    ) -> None:
        super().__init__()
        self.text = text
        self.mode = mode
        self.attachments = list(attachments)


class ClipboardPasteRequested(Message):
    """Posted when the user triggers OS clipboard paste (`Ctrl+V`, `Cmd+V`, empty paste, or menu)."""

    def __init__(self, *, allow_text_fallback: bool = True) -> None:
        super().__init__()
        self.allow_text_fallback = allow_text_fallback


class FilesPasted(Message):
    """Posted when terminal bracketed paste delivers local file path(s) / `file://` URI(s)."""

    def __init__(self, paths: Sequence[Path]) -> None:
        super().__init__()
        self.paths = list(paths)


class ComposerContextMenuRequested(Message):
    """Posted on right-click (`button == 3`) to open the Paste/Copy/Cut context menu."""

    def __init__(self, screen_x: int, screen_y: int) -> None:
        super().__init__()
        self.screen_x = screen_x
        self.screen_y = screen_y


class ContextMenuActionSelected(Message):
    """Posted when the user chooses an action from `ComposerContextMenu`."""

    def __init__(self, action: ContextMenuAction) -> None:
        super().__init__()
        self.action = action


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
    hint: reactive[str] = reactive("")

    def __init__(self) -> None:
        super().__init__()
        self._frame: int = 0
        self._started_at: float = 0.0
        self._timer = None
        self.running_hint = "enter steers · tab queues · esc stops"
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
            self._left.update(self._hint_markup())
        self._sync_visibility()

    def watch_hint(self, _hint: str) -> None:
        if self.hint or not self.running:
            self._left.update(self._hint_markup())
        self._sync_visibility()

    def _hint_markup(self) -> str:
        return f"[$accent]⌨[/] [dim]{escape(self.hint)}[/dim]" if self.hint else ""

    def watch_scrolled_up(self, _scrolled_up: bool) -> None:
        self._sync_visibility()

    def _tick(self) -> None:
        if self.hint:
            return
        self._frame = (self._frame + 1) % len(_SPINNER_FRAMES)
        elapsed = int(time.monotonic() - self._started_at)
        dur = f" {elapsed}s" if elapsed >= 1 else ""
        if 0 < self.size.width < 64:
            self._left.update(f"[$accent]{_SPINNER_FRAMES[self._frame]}[/] [dim]working{dur}[/dim]")
            return
        self._left.update(
            f"[$accent]{_SPINNER_FRAMES[self._frame]}[/] [dim]working{dur} · {escape(self.running_hint)}[/dim]"
        )

    def _sync_visibility(self) -> None:
        self._jump.set_class(self.scrolled_up, "visible")
        self.display = self.running or self.scrolled_up or bool(self.hint)


class PromptTextArea(TextArea):
    """Multi-line editor: Enter submits, paste folding, OS clipboard paste, prompt history.

    All other shortcuts (newline, queue, recall, effort, editor, Canvas) are routed by the app
    keymap *before* keys reach this widget (`ara.tui.keymap` / `KeymapController`).
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            placeholder="Ask anything",
            soft_wrap=True,
            show_line_numbers=False,
            highlight_cursor_line=False,
            compact=True,
            **kwargs,
        )
        self._history: list[str] = []
        self._history_index: int | None = None
        self._draft: str = ""
        self._pasted_blocks: dict[str, str] = {}
        self._paste_seq: int = 0
        self._last_folded: tuple[str, str, tuple[int, int], tuple[int, int]] | None = None
        self.suggestions_open: bool = False
        self.suggestion_text = ""

    def _composer_owner(self) -> Composer | None:
        for ancestor in self.ancestors:
            if isinstance(ancestor, Composer):
                return ancestor
        return None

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

    def recent_prompts(self) -> list[str]:
        """Distinct prompts from this editor, newest first."""
        return list(dict.fromkeys(reversed(self._history)))

    def record_history(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            return
        if not self._history or self._history[-1] != stripped:
            self._history.append(stripped)
        self._history_index = None
        self._draft = ""

    def submit_draft(self, mode: Literal["steer", "followUp"] = "steer") -> bool:
        """Post the expanded draft + staged attachments as `PromptSubmitted`; `False` when empty."""
        expanded = self.expand_text().strip()
        owner = self._composer_owner()
        if not expanded and not (owner is not None and owner.attachments):
            return False
        staged = owner.take_attachments() if owner is not None else []
        if expanded:
            self.record_history(expanded)
        self.clear()
        self.clear_pasted_blocks()
        self.post_message(PromptSubmitted(expanded, mode=mode, attachments=staged))
        return True

    def insert_pasted_text(self, pasted: str) -> None:
        """Insert pasted text into the editor, folding large blocks cleanly."""
        if not pasted:
            return
        line_count = len(pasted.splitlines())
        if line_count >= _PASTE_FOLD_LINES or len(pasted) >= _PASTE_FOLD_CHARS:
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
        self.insert(pasted)

    async def _on_paste(self, event: events.Paste) -> None:
        pasted = event.text or ""
        # Empty bracketed paste is sent by several terminals when pasting an image/screenshot.
        if not pasted:
            event.prevent_default()
            event.stop()
            self.post_message(ClipboardPasteRequested(allow_text_fallback=False))
            return

        # Detect pasted local file paths / `file://` URIs (e.g. Shift+Right-Click > Paste or drag-drop).
        file_paths = parse_pasted_file_paths(pasted)
        if file_paths:
            event.prevent_default()
            event.stop()
            self.post_message(FilesPasted(file_paths))
            return

        line_count = len(pasted.splitlines())
        if line_count >= _PASTE_FOLD_LINES or len(pasted) >= _PASTE_FOLD_CHARS:
            event.prevent_default()
            event.stop()
            self.insert_pasted_text(pasted)
            return

        self._last_folded = None

    async def _on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 3:
            event.prevent_default()
            event.stop()
            self.focus()
            self.post_message(ComposerContextMenuRequested(event.screen_x, event.screen_y))
            return

    async def _on_key(self, event: events.Key) -> None:
        if self.suggestions_open and self.text == self.suggestion_text and (
            event.key == "up"
            or event.key == "down"
            or event.key == "tab"
            or event.key == "enter"
            or event.key == "escape"
        ):
            event.prevent_default()
            event.stop()
            self.post_message(ComposerKeyNavigation(event.key))
            return

        # OS paste shortcuts: read screenshots, files, or text directly from the OS clipboard.
        if event.key in ("ctrl+v", "super+v", "ctrl+shift+v"):
            event.prevent_default()
            event.stop()
            self.post_message(ClipboardPasteRequested(allow_text_fallback=True))
            return

        if event.key == "backspace" and not self.text:
            owner = self._composer_owner()
            if owner is not None and owner.attachments:
                event.prevent_default()
                event.stop()
                owner.pop_last_attachment()
                return

        if event.key == "enter":
            event.prevent_default()
            event.stop()
            self.submit_draft("steer")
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
            self.move_cursor(self.document.end)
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
            self.move_cursor(self.document.end)
            return

        await super()._on_key(event)


class _AttachmentChip(Button):
    """Clickable 1-row attachment chip in the composer strip (click to remove)."""

    DEFAULT_CLASSES = "chip-btn composer-attachment-chip"

    def __init__(self, attachment: ClipboardAttachment) -> None:
        icon = "🖼" if attachment.kind == "image" else "📎"
        label = f"{icon} {escape(attachment.display_label)} ×"
        super().__init__(label)
        self.attachment_id = attachment.id
        self.can_focus = False


class ComposerContextMenu(Vertical):
    """Minimal floating right-click context menu for Paste / Copy / Cut in the TUI."""

    DEFAULT_CLASSES = "context-menu"

    def __init__(self) -> None:
        super().__init__(id="composer-context-menu")
        self._is_open = False
        self.display = False

    @property
    def is_open(self) -> bool:
        return self._is_open

    def open_menu(
        self,
        *,
        x: int,
        y: int,
        has_selection: bool = False,
        has_attachments: bool = False,
    ) -> None:
        items: list[tuple[ContextMenuAction, str]] = [("paste", "Paste")]
        if has_selection:
            items.append(("copy", "Copy"))
            items.append(("cut", "Cut"))
        if has_attachments:
            items.append(("clear_attachments", "Clear attachments"))

        self.remove_children()
        buttons = [
            Button(label, id=f"ctx-{action}", classes="context-menu-item")
            for action, label in items
        ]
        if buttons:
            self.mount(*buttons)

        menu_width = 22
        menu_height = len(items) + 2
        screen_w = max(menu_width, self.screen.size.width)
        screen_h = max(menu_height, self.screen.size.height)
        clamped_x = max(0, min(x, screen_w - menu_width))
        clamped_y = max(0, min(y, screen_h - menu_height))
        self.styles.offset = (clamped_x, clamped_y)
        self._is_open = True
        self.display = True
        if buttons:
            self.call_after_refresh(buttons[0].focus)

    def close_menu(self) -> None:
        if not self._is_open:
            return
        self._is_open = False
        self.display = False
        self.remove_children()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        action_raw = btn_id.removeprefix("ctx-")
        self.close_menu()
        if (
            action_raw == "paste"
            or action_raw == "copy"
            or action_raw == "cut"
            or action_raw == "clear_attachments"
        ):
            self.post_message(ContextMenuActionSelected(action_raw))

    def on_key(self, event: events.Key) -> None:
        if not self._is_open:
            return
        if event.key == "escape":
            event.prevent_default()
            event.stop()
            self.close_menu()
            return
        buttons = list(self.query(Button))
        if not buttons:
            return
        if event.key in ("down", "up"):
            event.prevent_default()
            event.stop()
            focused = self.app.focused
            idx = buttons.index(focused) if isinstance(focused, Button) and focused in buttons else 0
            nxt = (idx + (1 if event.key == "down" else -1)) % len(buttons)
            buttons[nxt].focus()


class Composer(Vertical):
    """Minimal horizontal-ruled prompt bar with attachment strip, state-tinted rules, and queue badge."""

    DEFAULT_CLASSES = "composer-bar"

    def __init__(self) -> None:
        super().__init__()
        self._attachments: list[ClipboardAttachment] = []
        self._attachment_strip = Horizontal(
            id="composer-attachments", classes="composer-attachments"
        )
        self._attachment_strip.display = False
        self._glyph = Static("›", classes="composer-glyph")
        self.editor = PromptTextArea(id="composer-input")
        self._queue_count = 0
        self._mode: ComposerMode = "idle"
        self._permission_mode = "auto"
        self._hints = {"queue": "Tab", "recall": "↑", "effort": "Shift+Tab"}

    @property
    def attachments(self) -> list[ClipboardAttachment]:
        return list(self._attachments)

    def compose(self) -> ComposeResult:
        yield self._attachment_strip
        with Horizontal(classes="composer-row"):
            yield self._glyph
            yield self.editor

    def _refresh_attachment_strip(self) -> None:
        if not self.is_mounted:
            return
        self._attachment_strip.remove_children()
        if self._attachments:
            self._attachment_strip.mount(*[_AttachmentChip(att) for att in self._attachments])
        self._attachment_strip.display = bool(self._attachments)

    def add_attachments(self, items: Sequence[ClipboardAttachment]) -> tuple[int, int]:
        """Stage attachments up to `MAX_ATTACHMENTS_PER_MESSAGE`; return `(added, skipped)`."""
        added = 0
        skipped = 0
        for item in items:
            if len(self._attachments) >= MAX_ATTACHMENTS_PER_MESSAGE:
                skipped += 1
                continue
            self._attachments.append(item)
            added += 1
        if added > 0:
            self._refresh_attachment_strip()
        return added, skipped

    def remove_attachment(self, attachment_id: str) -> bool:
        before = len(self._attachments)
        self._attachments = [a for a in self._attachments if a.id != attachment_id]
        if len(self._attachments) != before:
            self._refresh_attachment_strip()
            return True
        return False

    def pop_last_attachment(self) -> ClipboardAttachment | None:
        if not self._attachments:
            return None
        removed = self._attachments.pop()
        self._refresh_attachment_strip()
        return removed

    def take_attachments(self) -> list[ClipboardAttachment]:
        if not self._attachments:
            return []
        items = list(self._attachments)
        self._attachments.clear()
        self._refresh_attachment_strip()
        return items

    def clear_attachments(self) -> None:
        if not self._attachments:
            return
        self._attachments.clear()
        self._refresh_attachment_strip()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if isinstance(event.button, _AttachmentChip):
            event.stop()
            self.remove_attachment(event.button.attachment_id)
            self.editor.focus()

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 3:
            event.prevent_default()
            event.stop()
            self.editor.focus()
            self.post_message(ComposerContextMenuRequested(event.screen_x, event.screen_y))

    def set_key_hints(self, *, queue: str, recall: str, effort: str) -> None:
        """Update keymap-derived hint labels used by the placeholder and queue badge."""
        self._hints = {"queue": queue, "recall": recall, "effort": effort}
        self.set_queue_count(self._queue_count)
        self.set_mode(self._mode, permission_mode=self._permission_mode)

    def set_queue_count(self, count: int) -> None:
        self._queue_count = count
        self.border_title = f" {count} queued ({escape(self._hints['recall'])} recalls) " if count > 0 else ""

    def on_resize(self) -> None:
        self._update_placeholder()

    def set_mode(self, mode: ComposerMode, *, permission_mode: str = "auto") -> None:
        self._mode, self._permission_mode = mode, permission_mode
        self.set_class(mode == "running", "-running")
        self.set_class(mode in ("approval", "question") or permission_mode == "read-only", "-warning")
        self._glyph.set_class(mode in ("approval", "question"), "-dimmed")
        self._update_placeholder()

    def _update_placeholder(self) -> None:
        mode = self._mode
        width = self.size.width - 2
        if mode == "question":
            self.editor.placeholder = "Answer above · Esc cancels"
        elif mode == "approval":
            self.editor.placeholder = "Approve? y / n / r / Esc"
        elif mode == "running":
            hints = self._hints
            hint = f"Enter steers · {hints['queue']} queues · {hints['recall']} recalls"
            self.editor.placeholder = hint if len(hint) <= width else "Steer this turn…"
        else:
            hint = "Ask Ara…"
            for extra in ("/ commands", "@ files", "Ctrl+V paste", "!cmd shell", f"{self._hints['effort']} effort"):
                candidate = f"{hint}  ·  {extra}"
                if len(candidate) > width:
                    break
                hint = candidate
            self.editor.placeholder = hint

    def insert_text(self, text: str) -> None:
        self.editor.insert(text)
        self.editor.focus()
