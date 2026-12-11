"""Transcript block widgets for Ara's Pi-inspired Textual TUI.

Follows a single 2-column gutter:
  - Col 0 holds status/disclosure glyphs (`∴`, `✓`, `✗`, `⋯`, `◈`)
  - Col 2 holds all text (user turns, assistant prose, tool names, expanded bodies)

Replaces stock `Collapsible` with a lightweight non-focusable `_DisclosureBlock`
so Tab never walks through transcript rows, there are no double glyphs, and
expanded bodies align cleanly with zero stray vertical padding.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic_core import to_json
from rich.cells import cell_len, set_cell_size
from rich.console import Group
from rich.markup import escape
from rich.syntax import Syntax
from rich.text import Text
from textual.app import ComposeResult
from textual.await_complete import AwaitComplete
from textual.containers import Horizontal, Vertical
from textual.events import Click
from textual.widget import Widget
from textual.widgets import Markdown, Static

from ara.providers import format_model_display_name
from ara.tui.models import (
    AssistantMessageItem,
    McpAppItem,
    NoticeItem,
    ReasoningItem,
    ToolCallItem,
    UserPromptItem,
    _truncate,
)
from ara.tui.terminal import sanitize_terminal
from ara.tui.widgets.tool_format import (
    _MAX_EXPANDED_LINES,
    _MAX_RESULT_CHARS,
    _build_edit_file_diff,
    _clamp_lines,
    _looks_like_json,
    _looks_like_unified_diff,
    _render_unified_diff,
    _tool_arg_preview,
    _tool_result_peek,
)

if TYPE_CHECKING:
    from textual.widgets._markdown import MarkdownStream

__all__ = [
    "AssistantMarkdownBlock",
    "McpAppBlock",
    "NoticeBlock",
    "ReasoningBlock",
    "ToolCallBlock",
    "UserPromptBlock",
    "WelcomeBlock",
    "_MeasuredMarkdown",
    "_build_edit_file_diff",
    "_looks_like_unified_diff",
    "_tool_arg_preview",
]


class WelcomeBlock(Vertical):
    """Quiet transient startup header removed automatically on the first prompt."""

    DEFAULT_CLASSES = "welcome-block"

    def __init__(
        self, *, model_label: str, branch: str | None, cwd_label: str, agent_name: str | None = None,
        hints: list[tuple[str, str]],
    ) -> None:
        super().__init__()
        self._hints = hints
        self._model = self._model_name(model_label)
        self._agent = agent_name or "ara"
        self._branch = branch
        self._cwd_label = cwd_label

    @staticmethod
    def _model_name(label: str) -> str:
        if label.startswith("remote:"):
            return label.removeprefix("remote:")
        return format_model_display_name(label)

    def update_metadata(self, agent: str | None, model: str, display_name: str | None) -> None:
        if agent is not None:
            self._agent = agent
        self._model = display_name or self._model_name(model)
        self.query_one(".welcome-title", Static).update(self._title())

    def _title(self) -> str:
        agent, model = sanitize_terminal(self._agent), sanitize_terminal(self._model)
        label = f"[$accent]✦[/] [bold]{escape(agent)}[/bold]"
        width = self.size.width
        remaining = width - cell_len(agent) - 6
        if width and remaining < 8:
            return label
        if width and cell_len(model) > remaining:
            model = set_cell_size(model, remaining - 1) + "…"
        return f"{label}  [dim]· {escape(model)}[/dim]"

    def _shortcut_rows(self) -> str:
        width = self.size.width or 80
        rows: list[str] = []
        line = ""
        used = 0
        for key, description in self._hints:
            size = cell_len(key) + 1 + cell_len(description)
            if used and used + 3 + size > width:
                rows.append(line)
                line, used = "", 0
            if len(rows) == 2:
                break
            if size <= width:
                if line:
                    line += "   "
                    used += 3
                line += f"[$accent]{escape(key)}[/] [dim]{escape(description)}[/dim]"
                used += size
        return "\n".join([*rows, line]).rstrip()

    def compose(self) -> ComposeResult:
        yield Static(self._title(), classes="welcome-title")
        yield Static("", classes="welcome-location", markup=False)
        yield Static(self._shortcut_rows(), classes="welcome-hints")

    def on_resize(self) -> None:
        self.query_one(".welcome-title", Static).update(self._title())
        location = self.query_one(".welcome-location", Static)
        path = sanitize_terminal(self._cwd_label)
        branch = sanitize_terminal(self._branch or "")
        full = f"{path}  ·  {branch}" if branch else path
        location.update(full if cell_len(full) <= self.size.width else path)
        self.query_one(".welcome-hints", Static).update(self._shortcut_rows())

    def set_hints(self, hints: list[tuple[str, str]]) -> None:
        self._hints = hints
        if self.is_mounted:
            self.query_one(".welcome-hints", Static).update(self._shortcut_rows())


class UserPromptBlock(Vertical):
    """Full-width subtly tinted user turn rendered as Markdown after submission."""

    DEFAULT_CLASSES = "block user-block"

    def __init__(self, item: UserPromptItem, *, widget_id: str | None = None) -> None:
        super().__init__(id=widget_id)
        self._item = item

    def compose(self) -> ComposeResult:
        if self._item.attachments:
            from ara.core.attachments import format_byte_size

            badges: list[str] = []
            for att in self._item.attachments:
                icon = "🖼" if att.kind == "image" else "📎"
                size_part = f" ({format_byte_size(att.size_bytes)})" if att.size_bytes else ""
                badges.append(
                    f"[bold][$accent]{icon}[/] {escape(sanitize_terminal(att.name))}[dim]{escape(size_part)}[/dim]"
                )
            yield Static("  ·  ".join(badges), classes="user-attachments")
        if self._item.text.strip():
            yield Markdown(sanitize_terminal(self._item.text), classes="user-markdown")


class _MeasuredMarkdown(Markdown):
    def __init__(
        self,
        markdown: str,
        *,
        on_start: Callable[[], None],
        on_complete: Callable[[Markdown, float, bool, bool], None],
    ) -> None:
        super().__init__(markdown, classes="assistant-markdown")
        self._on_update_start = on_start
        self._on_update_complete = on_complete

    def append(self, markdown: str) -> AwaitComplete:
        started = time.monotonic()
        return self._measure(super().append(markdown), started, bool(markdown.strip()))

    def update(self, markdown: str) -> AwaitComplete:
        started = time.monotonic()
        return self._measure(super().update(markdown), started, bool(markdown.strip()))

    def _measure(self, inner: AwaitComplete, started: float, nonempty: bool) -> AwaitComplete:
        self._on_update_start()

        async def timed() -> None:
            completed = False
            try:
                await inner
                completed = True
            finally:
                self._on_update_complete(self, (time.monotonic() - started) * 1000, nonempty, completed)

        return AwaitComplete(timed())


class AssistantMarkdownBlock(Vertical):
    """Streaming assistant markdown block backed directly by Textual's `MarkdownStream`."""

    DEFAULT_CLASSES = "block assistant-block"

    def __init__(
        self,
        item: AssistantMessageItem,
        *,
        widget_id: str | None = None,
        on_update_start: Callable[[], None] | None = None,
        on_update_complete: Callable[[Markdown, float, bool, bool], None] | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._markdown = (
            _MeasuredMarkdown(
                sanitize_terminal(item.text),
                on_start=on_update_start,
                on_complete=on_update_complete,
            )
            if on_update_start is not None and on_update_complete is not None
            else Markdown(sanitize_terminal(item.text), classes="assistant-markdown")
        )
        self._stream: MarkdownStream | None = None

    def compose(self) -> ComposeResult:
        yield self._markdown

    def on_mount(self) -> None:
        if not self._item.done:
            self._stream = Markdown.get_stream(self._markdown)

    async def push_delta(self, delta: str) -> None:
        if not delta:
            return
        if self._stream is not None:
            await self._stream.write(sanitize_terminal(delta))
        else:
            await self._markdown.update(sanitize_terminal(self._item.text))

    async def on_unmount(self) -> None:
        await self.finish()

    async def finish(self) -> None:
        if self._stream is not None:
            await self._stream.stop()
            self._stream = None


class _DisclosureHeader(Horizontal):
    """Clickable, non-focusable 1-line header with left summary and optional right peek."""

    DEFAULT_CLASSES = "disclosure-header"

    def __init__(self, left: Any, right: Any = "") -> None:
        super().__init__()
        self._left = Static(left, classes="disclosure-left")
        self._right = Static(right, classes="disclosure-right")

    def compose(self) -> ComposeResult:
        yield self._left
        yield self._right

    def set_text(self, left: Any, right: Any = "") -> None:
        self._left.update(left)
        self._right.update(right)

    def contains_widget(self, widget: Widget | None) -> bool:
        return widget in (self, self._left, self._right)


class _DisclosureBlock(Vertical):
    """Base class for clickable 1-line disclosure rows (thinking, tools, MCP Apps)."""

    _body_classes: str = "disclosure-body"

    def __init__(
        self,
        *,
        expanded: bool = False,
        lazy_body: bool = False,
        placeholder_body: Any = "",
        widget_id: str | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._expanded = expanded
        self._body_dirty = not expanded if lazy_body else False
        self._header = _DisclosureHeader(*self._format_header())
        initial_body = self._render_body() if (expanded or not lazy_body) else placeholder_body
        self._body = Static(initial_body, classes=self._body_classes)
        self._body.display = expanded

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._body

    def on_click(self, event: Click) -> None:
        if self._header.contains_widget(event.widget):
            self.set_expanded(not self._expanded)
            event.stop()

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._body.display = expanded
        if expanded and self._body_dirty:
            self._body.update(self._render_body())
            self._body_dirty = False
        elif expanded:
            self._body.update(self._render_body())
        self._header.set_text(*self._format_header())

    def _format_header(self) -> tuple[Any, Any]:  # pragma: no cover
        raise NotImplementedError

    def _render_body(self) -> Any:  # pragma: no cover
        raise NotImplementedError


class ReasoningBlock(_DisclosureBlock):
    """Quiet italic thinking row (`∴ thinking 1.2s  <live peek>`) toggled by click or Ctrl+T."""

    DEFAULT_CLASSES = "block reasoning-block"
    _body_classes = "disclosure-body reasoning-body"

    def __init__(
        self,
        item: ReasoningItem,
        *,
        expanded: bool = False,
        widget_id: str | None = None,
    ) -> None:
        self._item = item
        super().__init__(expanded=expanded, widget_id=widget_id)

    def refresh_from_item(self, item: ReasoningItem | None = None) -> None:
        if item is not None:
            self._item = item
        self._header.set_text(*self._format_header())
        if self._expanded:
            self._body.update(self._render_body())

    def _format_header(self) -> tuple[str, str]:
        dur = self._item.duration_seconds
        label = (
            "thinking…"
            if not self._item.done
            else (f"thinking {dur:.1f}s" if dur is not None and dur >= 0.05 else "thinking")
        )
        peek = ""
        if not self._expanded and self._item.text.strip():
            last_line = next(
                (ln.strip() for ln in reversed(self._item.text.splitlines()) if ln.strip()),
                "",
            )
            if last_line:
                peek = f"  [dim italic]{escape(_truncate(sanitize_terminal(last_line), 64))}[/dim italic]"
        left = f"[dim]∴[/dim] [dim italic]{label}[/dim italic]{peek}"
        return left, ""

    def _render_body(self) -> Text:
        text = self._item.text.strip() or "(empty)"
        return Text(_clamp_lines(sanitize_terminal(text), _MAX_EXPANDED_LINES), style="dim italic")


class ToolCallBlock(_DisclosureBlock):
    """Compact Pi-style tool row (`✓ run_code  <args>     <result peek>`) toggled by click or Ctrl+O."""

    DEFAULT_CLASSES = "block tool-block"
    _body_classes = "disclosure-body tool-body"

    def __init__(
        self,
        item: ToolCallItem,
        *,
        expanded: bool = False,
        widget_id: str | None = None,
    ) -> None:
        self._item = item
        super().__init__(
            expanded=expanded,
            lazy_body=True,
            placeholder_body=Text("running…", style="dim italic"),
            widget_id=widget_id,
        )

    def refresh_from_item(
        self,
        item: ToolCallItem | None = None,
        *,
        render_body: bool = True,
    ) -> None:
        if item is not None:
            self._item = item
        self._header.set_text(*self._format_header())
        self.set_class(self._item.status == "error", "tool-error")
        self.set_class(self._item.status == "done", "tool-done")
        if render_body and self._expanded:
            self._body.update(self._render_body())
            self._body_dirty = False
        elif render_body:
            self._body_dirty = True

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._body.display = expanded
        if expanded and self._body_dirty:
            self._body.update(self._render_body())
            self._body_dirty = False
        self._header.set_text(*self._format_header())

    def _format_header(self) -> tuple[Text, Text]:
        glyph, glyph_style = {
            "running": ("⋯", "#d9a35c"),
            "done": ("✓", "#7fb685"),
            "error": ("✗", "#d7706f"),
        }[self._item.status]
        arg_preview = _tool_arg_preview(self._item)
        left = Text()
        left.append(glyph, style=glyph_style)
        left.append(" ")
        left.append(sanitize_terminal(self._item.name))
        if arg_preview:
            left.append("  ")
            left.append(sanitize_terminal(arg_preview), style="dim")

        right = Text()
        if self._item.result and not self._expanded:
            peek = _tool_result_peek(sanitize_terminal(self._item.result))
            if peek:
                right.append(
                    peek,
                    style="#d7706f" if self._item.status == "error" else "dim",
                )
        return left, right

    def _render_body(self) -> Group:
        parts: list[Any] = []
        parsed = self._item.parsed_args
        if self._item.name == "run_code" and parsed and isinstance(parsed.get("code"), str):
            code = _clamp_lines(sanitize_terminal(parsed["code"]).rstrip(), _MAX_EXPANDED_LINES)
            parts.append(
                Syntax(code, "python", word_wrap=True, theme="ansi_dark", background_color="default")
            )
        elif self._item.name == "edit_file" and parsed and (diff_lines := _build_edit_file_diff(parsed)):
            path_label = str(parsed.get("path") or parsed.get("file_path") or "")
            if path_label:
                parts.append(Text(sanitize_terminal(path_label), style="bold"))
            parts.append(
                _render_unified_diff(_clamp_lines(sanitize_terminal("\n".join(diff_lines)), _MAX_EXPANDED_LINES))
            )
        elif self._item.name == "shell" and parsed and isinstance(parsed.get("command"), str):
            cmd = _clamp_lines(sanitize_terminal(f"$ {parsed['command'].strip()}"), _MAX_EXPANDED_LINES)
            parts.append(Text(cmd, style="bold"))
        elif self._item.args_raw.strip():
            formatted_args = (
                to_json(parsed, indent=2).decode("utf-8") if parsed is not None else self._item.args_raw
            )
            parts.append(
                Syntax(
                    _clamp_lines(sanitize_terminal(formatted_args), _MAX_EXPANDED_LINES),
                    "json",
                    word_wrap=True,
                    theme="ansi_dark",
                    background_color="default",
                )
            )

        if self._item.result:
            raw_result = self._item.result.strip()
            is_json_result = len(raw_result) <= _MAX_RESULT_CHARS and _looks_like_json(raw_result)
            result_text = raw_result
            if len(result_text) > _MAX_RESULT_CHARS:
                result_text = (
                    f"{result_text[:_MAX_RESULT_CHARS]}\n… "
                    f"({len(self._item.result) - _MAX_RESULT_CHARS:,} chars truncated)"
                )
            if parts:
                parts.append(Text("╌" * 24, style="dim"))
            clamped_result = sanitize_terminal(
                _clamp_lines(result_text, _MAX_EXPANDED_LINES), allow_sgr=True
            )
            if _looks_like_unified_diff(result_text):
                parts.append(_render_unified_diff(clamped_result))
            elif is_json_result:
                parts.append(
                    Syntax(
                        clamped_result,
                        "json",
                        word_wrap=True,
                        theme="ansi_dark",
                        background_color="default",
                    )
                )
            else:
                parts.append(Text.from_ansi(clamped_result))

        if not parts:
            parts.append(Text("running…", style="dim italic"))
        return Group(*parts)


class McpAppBlock(_DisclosureBlock):
    """Quiet terminal disclosure row for MCP Apps (`◈ mcp  ui://...`), toggled per-row."""

    DEFAULT_CLASSES = "block mcp-app-block"
    _body_classes = "disclosure-body mcp-app-body"

    def __init__(
        self,
        item: McpAppItem,
        *,
        expanded: bool = False,
        widget_id: str | None = None,
    ) -> None:
        self._item = item
        super().__init__(expanded=expanded, widget_id=widget_id)

    def refresh_from_item(self, item: McpAppItem | None = None) -> None:
        if item is not None:
            self._item = item
        self._header.set_text(*self._format_header())
        if self._expanded:
            self._body.update(self._render_body())

    def _format_header(self) -> tuple[str, str]:
        srv = self._item.server_id or "mcp"
        left = (
            f"[$primary]◈[/] [$text]{escape(sanitize_terminal(srv))}[/]  "
            f"[dim]{escape(sanitize_terminal(self._item.resource_uri))}[/dim]"
        )
        right = "[dim]web app[/dim]" if not self._expanded else ""
        return left, right

    def _render_body(self) -> Group:
        payload = {
            "resourceUri": self._item.resource_uri,
            "toolInput": self._item.tool_input,
            "result": self._item.result,
        }
        return Group(
            Text("Interactive HTML MCP App payload (full UI renders in a web host).", style="dim italic"),
            Syntax(
                _clamp_lines(to_json(payload, indent=2).decode("utf-8"), _MAX_EXPANDED_LINES),
                "json",
                word_wrap=True,
                theme="ansi_dark",
                background_color="default",
            ),
        )


class NoticeBlock(Static):
    """Subtle inline info, warning, receipt, or error notice."""

    DEFAULT_CLASSES = "block notice-block"

    def __init__(self, item: NoticeItem, *, widget_id: str | None = None) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self.add_class(f"notice-{item.level}")

    def on_mount(self) -> None:
        glyph = {
            "info": "[dim]·[/dim]",
            "warning": "[$warning]![/]",
            "error": "[$error]✗[/]",
        }[self._item.level]
        self.update(f"{glyph} {escape(sanitize_terminal(self._item.text))}")
