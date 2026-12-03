"""Compact Pi-inspired autocomplete popup and inline filterable picker (`/model`, `/resume`)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ara.tui.terminal import sanitize_terminal


@dataclass(frozen=True, slots=True)
class SuggestionItem:
    """One autocomplete candidate for `/` slash commands or `@` workspace files."""

    value: str
    label: str
    description: str = ""
    kind: Literal["command", "file"] = "command"


class SuggestionPopup(Vertical):
    """Non-focusable compact suggestion strip docked directly above `Composer`."""

    DEFAULT_CLASSES = "suggestion-popup"

    def __init__(self, *, max_visible: int = 7) -> None:
        super().__init__(id="suggestion-popup")
        self._max_visible = max_visible
        self._items: list[SuggestionItem] = []
        self._selected_index: int = 0
        self._trigger_kind: Literal["command", "file"] = "command"
        self._token_start: int = 0
        self._token_end: int = 0
        self._body = Static("", classes="suggestion-body")
        self._hint = Static("", classes="suggestion-hint")

    def compose(self) -> ComposeResult:
        yield self._body
        yield self._hint

    def on_mount(self) -> None:
        self.display = False

    @property
    def is_open(self) -> bool:
        return bool(self.display and self._items)

    @property
    def trigger_kind(self) -> Literal["command", "file"]:
        return self._trigger_kind

    @property
    def token_span(self) -> tuple[int, int]:
        return self._token_start, self._token_end

    @property
    def selected_item(self) -> SuggestionItem | None:
        if not self._items:
            return None
        return self._items[self._selected_index]

    def show_suggestions(
        self,
        items: Sequence[SuggestionItem],
        *,
        kind: Literal["command", "file"],
        token_start: int,
        token_end: int,
    ) -> None:
        sliced = list(items[: self._max_visible])
        if not sliced:
            self.hide()
            return
        self._items = sliced
        self._trigger_kind = kind
        self._token_start = token_start
        self._token_end = token_end
        if self._selected_index >= len(self._items):
            self._selected_index = 0
        self._render_rows()
        self.display = True

    def hide(self) -> None:
        self._items.clear()
        self._selected_index = 0
        self.display = False

    def move(self, delta: int) -> None:
        if not self._items:
            return
        self._selected_index = (self._selected_index + delta) % len(self._items)
        self._render_rows()

    def _render_rows(self) -> None:
        out = Text()
        max_label = max((len(it.label) for it in self._items), default=12)
        pad_width = min(max(max_label + 2, 16), 36)

        for idx, item in enumerate(self._items):
            if idx > 0:
                out.append("\n")
            is_sel = idx == self._selected_index
            prefix = "▸ " if is_sel else "  "
            label_style = "bold reverse" if is_sel else "bold"
            desc_style = "reverse" if is_sel else "dim"
            padded = item.label.ljust(pad_width)
            out.append(prefix, style="bold" if is_sel else "dim")
            out.append(padded, style=label_style)
            if item.description:
                out.append("  ")
                out.append(item.description, style=desc_style)

        self._body.update(out)
        if self._trigger_kind == "command":
            self._hint.update("[dim]↑↓ select · tab complete · enter run · esc close[/dim]")
        else:
            self._hint.update("[dim]↑↓ select · tab/enter insert path · esc close[/dim]")


@dataclass(frozen=True, slots=True)
class PickerOption:
    """One filterable option in `InlinePickerPanel` (`/model`, `/resume`)."""

    value: str
    label: str
    detail: str = ""
    search_text: str = ""


class PickerSelected(Message):
    """Posted when the user chooses an option in `InlinePickerPanel`."""

    def __init__(self, kind: str, value: str) -> None:
        super().__init__()
        self.kind = kind
        self.value = value


class PickerCancelled(Message):
    """Posted when the user dismisses `InlinePickerPanel` with Escape."""

    def __init__(self, kind: str) -> None:
        super().__init__()
        self.kind = kind


class PickerToggleScope(Message):
    """Posted when the user presses Tab to toggle picker scope (e.g., cwd vs all workspaces)."""

    def __init__(self, kind: str) -> None:
        super().__init__()
        self.kind = kind


class InlinePickerPanel(Vertical):
    """Compact docked left-rail filterable picker for `/model` and `/resume`."""

    DEFAULT_CLASSES = "inline-picker"

    def __init__(self) -> None:
        super().__init__(id="inline-picker")
        self._kind: str = ""
        self._all_options: list[PickerOption] = []
        self._visible_options: list[PickerOption] = []
        self._allow_scope_toggle: bool = False
        self._header = Static("", classes="picker-header")
        self._filter = Input(placeholder="Filter…", id="picker-filter", classes="picker-filter")
        self._list = OptionList(id="picker-list", classes="picker-list")
        self._hint = Static("", classes="picker-hint")

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._filter
        yield self._list
        yield self._hint

    def on_mount(self) -> None:
        self.display = False

    @property
    def is_open(self) -> bool:
        return bool(self.display and self._kind)

    @property
    def kind(self) -> str:
        return self._kind

    def open_picker(
        self,
        *,
        kind: str,
        title: str,
        options: Sequence[PickerOption],
        placeholder: str = "Type to filter…",
        subtitle: str = "",
        allow_scope_toggle: bool = False,
        hint: str = "↑↓ move · enter select · esc cancel",
    ) -> None:
        self._kind = kind
        self._allow_scope_toggle = allow_scope_toggle
        self._all_options = list(options)
        self._set_header(title, subtitle)
        self._filter.placeholder = placeholder
        self._filter.value = ""
        self._hint.update(f"[dim]{hint}[/dim]")
        self._apply_filter("")
        self.display = True
        self._filter.focus()

    def update_options(
        self,
        options: Sequence[PickerOption],
        *,
        title: str | None = None,
        subtitle: str = "",
    ) -> None:
        if not self.is_open:
            return
        if title is not None:
            self._set_header(title, subtitle)
        self._all_options = list(options)
        self._apply_filter(self._filter.value)

    def close_picker(self) -> None:
        self._kind = ""
        self._all_options.clear()
        self._visible_options.clear()
        self._list.clear_options()
        self.display = False

    def _set_header(self, title: str, subtitle: str) -> None:
        hdr = Text()
        hdr.append("◈ ", style="bold")
        hdr.append(sanitize_terminal(title), style="bold")
        if subtitle:
            hdr.append(f"  {sanitize_terminal(subtitle)}", style="dim")
        self._header.update(hdr)

    def _apply_filter(self, query: str) -> None:
        needle = query.strip().lower()
        if not needle:
            filtered = list(self._all_options)
        else:
            tokens = needle.split()
            filtered = [
                opt
                for opt in self._all_options
                if all(
                    tok in (opt.search_text or f"{opt.label} {opt.detail} {opt.value}").lower()
                    for tok in tokens
                )
            ]
        self._visible_options = filtered
        self._list.clear_options()
        if not filtered:
            self._list.add_option(Option(Text("  (no matches)", style="dim"), disabled=True))
            return

        for idx, opt in enumerate(filtered):
            row = Text()
            # Session titles/previews and server model names are untrusted.
            row.append(sanitize_terminal(opt.label), style="bold")
            if opt.detail:
                row.append(f"  {sanitize_terminal(opt.detail)}", style="dim")
            self._list.add_option(Option(row, id=f"opt-{idx}"))
        self._list.highlighted = 0

    @on(Input.Changed, "#picker-filter")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        if self.is_open:
            self._apply_filter(event.value)

    @on(Input.Submitted, "#picker-filter")
    def _on_filter_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._select_highlighted()

    @on(OptionList.OptionSelected, "#picker-list")
    def _on_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._select_index(event.option_index)

    def on_key(self, event: events.Key) -> None:
        if not self.is_open:
            return
        if event.key == "escape":
            event.prevent_default()
            event.stop()
            kind = self._kind
            self.close_picker()
            self.post_message(PickerCancelled(kind))
            return
        if event.key == "down":
            event.prevent_default()
            event.stop()
            if self._visible_options:
                cur = self._list.highlighted or 0
                self._list.highlighted = (cur + 1) % len(self._visible_options)
            return
        if event.key == "up":
            event.prevent_default()
            event.stop()
            if self._visible_options:
                cur = self._list.highlighted or 0
                self._list.highlighted = (cur - 1) % len(self._visible_options)
            return
        if event.key == "tab" and self._allow_scope_toggle:
            event.prevent_default()
            event.stop()
            self.post_message(PickerToggleScope(self._kind))
            return

    def _select_highlighted(self) -> None:
        idx = self._list.highlighted
        if idx is None:
            idx = 0
        self._select_index(idx)

    def _select_index(self, idx: int) -> None:
        if not (0 <= idx < len(self._visible_options)):
            return
        chosen = self._visible_options[idx]
        kind = self._kind
        self.close_picker()
        self.post_message(PickerSelected(kind, chosen.value))
