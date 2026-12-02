"""Transcript block widgets for Ara's Pi-inspired Textual TUI.

Follows a single 2-column gutter:
  - Col 0 holds status/disclosure glyphs (`∴`, `✓`, `✗`, `⋯`, `◈`)
  - Col 2 holds all text (user turns, assistant prose, tool names, expanded bodies)

Replaces stock `Collapsible` with a lightweight non-focusable `DisclosureBlock`
so Tab never walks through transcript rows, there are no double glyphs, and
expanded bodies align cleanly with zero stray vertical padding.
"""

from __future__ import annotations

import json
import re
from typing import Any

from rich.console import Group
from rich.markup import escape
from rich.syntax import Syntax
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.events import Click
from textual.widgets import Markdown, Static
from textual.widgets._markdown import MarkdownStream

from ara.tui.models import (
    AssistantMessageItem,
    McpAppItem,
    NoticeItem,
    ReasoningItem,
    ToolCallItem,
    UserPromptItem,
)

_MAX_EXPANDED_LINES = 14
_MAX_RESULT_CHARS = 8_000


class WelcomeBlock(Vertical):
    """Quiet transient startup header removed automatically on the first prompt."""

    DEFAULT_CLASSES = "welcome-block"

    def __init__(self, *, model_label: str, branch: str | None, cwd_label: str) -> None:
        super().__init__()
        self._model_label = model_label
        self._branch = branch
        self._cwd_label = cwd_label

    def compose(self) -> ComposeResult:
        loc = f"{self._branch}  ·  {self._cwd_label}" if self._branch else self._cwd_label
        yield Static(
            f"[bold]ara[/bold]  [dim]·  {escape(self._model_label)}  ·  {escape(loc)}[/dim]",
            classes="welcome-title",
        )
        yield Static(
            "[dim]enter send  ·  ctrl+j newline  ·  ctrl+o tools  ·  ctrl+t thinking  ·  ctrl+p palette  ·  /help[/dim]",
            classes="welcome-hints",
        )


class UserPromptBlock(Vertical):
    """Full-width subtly tinted user turn (regular weight, single calm visual cue)."""

    DEFAULT_CLASSES = "block user-block"

    def __init__(self, item: UserPromptItem, *, widget_id: str | None = None) -> None:
        super().__init__(id=widget_id)
        self._item = item

    def compose(self) -> ComposeResult:
        yield Static(Text(self._item.text), classes="user-text")


class AssistantMarkdownBlock(Vertical):
    """Streaming assistant markdown block backed directly by Textual's `MarkdownStream`."""

    DEFAULT_CLASSES = "block assistant-block"

    def __init__(self, item: AssistantMessageItem, *, widget_id: str | None = None) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._markdown = Markdown(item.text, classes="assistant-markdown")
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
            await self._stream.write(delta)
        else:
            await self._markdown.update(self._item.text)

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


class ReasoningBlock(Vertical):
    """Quiet italic thinking row (`∴ thinking 1.2s  <live peek>`) toggled by click or Ctrl+T."""

    DEFAULT_CLASSES = "block reasoning-block"

    def __init__(
        self,
        item: ReasoningItem,
        *,
        expanded: bool = False,
        widget_id: str | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._expanded = expanded
        self._header = _DisclosureHeader(*self._format_header())
        self._body = Static(self._render_body(), classes="disclosure-body reasoning-body")
        self._body.display = expanded

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._body

    def on_click(self, event: Click) -> None:
        if event.widget in (self._header, self._header._left, self._header._right):
            self.set_expanded(not self._expanded)
            event.stop()

    def refresh_from_item(self, item: ReasoningItem | None = None) -> None:
        if item is not None:
            self._item = item
        self._header.set_text(*self._format_header())
        if self._expanded:
            self._body.update(self._render_body())

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._body.display = expanded
        if expanded:
            self._body.update(self._render_body())
        self._header.set_text(*self._format_header())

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
                peek = f"  [dim italic]{escape(_truncate(last_line, 64))}[/dim italic]"
        left = f"[dim]∴[/dim] [dim italic]{label}[/dim italic]{peek}"
        return left, ""

    def _render_body(self) -> Text:
        text = self._item.text.strip() or "(empty)"
        return Text(_clamp_lines(text, _MAX_EXPANDED_LINES), style="dim italic")


class ToolCallBlock(Vertical):
    """Compact Pi-style tool row (`✓ run_code  <args>     <result peek>`) toggled by click or Ctrl+O."""

    DEFAULT_CLASSES = "block tool-block"

    def __init__(
        self,
        item: ToolCallItem,
        *,
        expanded: bool = False,
        widget_id: str | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._expanded = expanded
        self._body_dirty = not expanded
        self._header = _DisclosureHeader(*self._format_header())
        initial_body = self._render_body() if expanded else Text("running…", style="dim italic")
        self._body = Static(initial_body, classes="disclosure-body tool-body")
        self._body.display = expanded

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._body

    def on_click(self, event: Click) -> None:
        if event.widget in (self._header, self._header._left, self._header._right):
            self.set_expanded(not self._expanded)
            event.stop()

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
        left.append(self._item.name)
        if arg_preview:
            left.append("  ")
            left.append(arg_preview, style="dim")

        right = Text()
        if self._item.result and not self._expanded:
            peek = _tool_result_peek(self._item.result)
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
            code = _clamp_lines(parsed["code"].rstrip(), _MAX_EXPANDED_LINES)
            parts.append(
                Syntax(
                    code,
                    "python",
                    word_wrap=True,
                    theme="ansi_dark",
                    background_color="default",
                )
            )
        elif self._item.name == "shell" and parsed and isinstance(parsed.get("command"), str):
            cmd = _clamp_lines(f"$ {parsed['command'].strip()}", _MAX_EXPANDED_LINES)
            parts.append(Text(cmd, style="bold"))
        elif self._item.args_raw.strip():
            formatted_args = (
                json.dumps(parsed, indent=2, ensure_ascii=False)
                if parsed is not None
                else self._item.args_raw
            )
            parts.append(
                Syntax(
                    _clamp_lines(formatted_args, _MAX_EXPANDED_LINES),
                    "json",
                    word_wrap=True,
                    theme="ansi_dark",
                    background_color="default",
                )
            )

        if self._item.result:
            result_text = self._item.result.strip()
            if len(result_text) > _MAX_RESULT_CHARS:
                result_text = (
                    f"{result_text[:_MAX_RESULT_CHARS]}\n… "
                    f"({len(self._item.result) - _MAX_RESULT_CHARS:,} chars truncated)"
                )
            if parts:
                parts.append(Text("╌" * 24, style="dim"))
            parts.append(Text(_clamp_lines(result_text, _MAX_EXPANDED_LINES)))

        if not parts:
            parts.append(Text("running…", style="dim italic"))
        return Group(*parts)


class McpAppBlock(Vertical):
    """Quiet terminal disclosure row for MCP Apps (`◈ mcp  ui://...`), toggled per-row."""

    DEFAULT_CLASSES = "block mcp-app-block"

    def __init__(
        self,
        item: McpAppItem,
        *,
        expanded: bool = False,
        widget_id: str | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._expanded = expanded
        self._header = _DisclosureHeader(*self._format_header())
        self._body = Static(self._render_body(), classes="disclosure-body mcp-app-body")
        self._body.display = expanded

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._body

    def on_click(self, event: Click) -> None:
        if event.widget in (self._header, self._header._left, self._header._right):
            self.set_expanded(not self._expanded)
            event.stop()

    def refresh_from_item(self, item: McpAppItem | None = None) -> None:
        if item is not None:
            self._item = item
        self._header.set_text(*self._format_header())
        if self._expanded:
            self._body.update(self._render_body())

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._body.display = expanded
        if expanded:
            self._body.update(self._render_body())
        self._header.set_text(*self._format_header())

    def _format_header(self) -> tuple[str, str]:
        srv = self._item.server_id or "mcp"
        left = f"[$primary]◈[/] [$text]{escape(srv)}[/]  [dim]{escape(self._item.resource_uri)}[/dim]"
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
                _clamp_lines(json.dumps(payload, indent=2, ensure_ascii=False), _MAX_EXPANDED_LINES),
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
        self.update(f"{glyph} {escape(self._item.text)}")


def _tool_arg_preview(item: ToolCallItem) -> str:
    parsed = item.parsed_args if item.args_complete else None
    if parsed is not None:
        if item.name == "render_surface" and isinstance(parsed.get("surface_id"), str):
            title = parsed.get("title")
            suffix = f" · {title}" if isinstance(title, str) and title else ""
            return _truncate(f"{parsed['surface_id']}{suffix}", 56)
        if item.name == "patch_surface" and isinstance(parsed.get("surface_id"), str):
            ops = parsed.get("patch")
            n = len(ops) if isinstance(ops, list) else 0
            return _truncate(f"{parsed['surface_id']} · {n} ops", 56)
        if item.name == "shell" and isinstance(parsed.get("command"), str):
            first = _first_nonempty_line(parsed["command"])
            return _truncate(f"$ {first}", 62)
        if item.name == "read_file" and isinstance(parsed.get("path"), str):
            path = parsed["path"]
            start = parsed.get("start_line") or parsed.get("offset")
            end = parsed.get("end_line") or parsed.get("limit")
            rng = f":{start}-{end}" if start and end else ""
            return _truncate(f"{path}{rng}", 62)
        if item.name in ("edit_file", "write_file") and isinstance(parsed.get("path"), str):
            return _truncate(parsed["path"], 62)
        if item.name == "run_code" and isinstance(parsed.get("code"), str):
            lines = [ln.strip() for ln in parsed["code"].splitlines() if ln.strip()]
            if lines:
                first = lines[0]
                # Unwrap common `shell(command="...")` call inside run_code for cleaner scanning.
                m = re.search(r'shell\(\s*(?:command\s*=\s*)?["\']([^"\']+)["\']', first)
                label = f"$ {m.group(1)}" if m else first
                extra = f"  (+{len(lines) - 1}L)" if len(lines) > 1 else ""
                return _truncate(f"{label}{extra}", 62)
    return _truncate(item.summary, 62)


def _tool_result_peek(result: str) -> str:
    lines = [ln.strip() for ln in result.splitlines() if ln.strip()]
    if not lines:
        return ""
    last = lines[-1]
    return _truncate(last, 32)


def _first_nonempty_line(text: str) -> str:
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), "")


def _clamp_lines(text: str, max_lines: int) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    kept = "\n".join(lines[:max_lines])
    return f"{kept}\n… {len(lines) - max_lines} more lines"


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1]}…"
