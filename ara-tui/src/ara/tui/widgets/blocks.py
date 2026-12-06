"""Transcript block widgets for Ara's Pi-inspired Textual TUI.

Follows a single 2-column gutter:
  - Col 0 holds status/disclosure glyphs (`∴`, `✓`, `✗`, `⋯`, `◈`)
  - Col 2 holds all text (user turns, assistant prose, tool names, expanded bodies)

Replaces stock `Collapsible` with a lightweight non-focusable `DisclosureBlock`
so Tab never walks through transcript rows, there are no double glyphs, and
expanded bodies align cleanly with zero stray vertical padding.
"""

from __future__ import annotations

import difflib
import json
import re
import time
from collections.abc import Callable
from typing import Any

from pydantic_core import from_json
from rich.console import Group
from rich.markup import escape
from rich.syntax import Syntax
from rich.text import Text
from textual.app import ComposeResult
from textual.await_complete import AwaitComplete
from textual.containers import Horizontal, Vertical
from textual.events import Click
from textual.widgets import Markdown, Static
from textual.widgets._markdown import MarkdownStream

from ara.providers import format_model_display_name
from ara.tui.models import (
    AssistantMessageItem,
    McpAppItem,
    NoticeItem,
    ReasoningItem,
    ToolCallItem,
    UserPromptItem,
)

from ara.tui.terminal import sanitize_terminal

_MAX_EXPANDED_LINES = 14
_MAX_RESULT_CHARS = 8_000



class WelcomeBlock(Vertical):
    """Quiet transient startup header removed automatically on the first prompt."""

    DEFAULT_CLASSES = "welcome-block"

    def __init__(self, *, model_label: str, branch: str | None, cwd_label: str, agent_name: str | None = None) -> None:
        super().__init__()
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
        loc = f"{self._branch}  ·  {self._cwd_label}" if self._branch else self._cwd_label
        return f"[bold]{escape(self._agent)}[/bold]  [dim]·  {escape(self._model)}  ·  {escape(loc)}[/dim]"

    def compose(self) -> ComposeResult:
        yield Static(
            self._title(),
            classes="welcome-title",
        )
        yield Static(
            "[dim]enter send  ·  ctrl+j newline  ·  ctrl+o tools  ·  ctrl+t thinking  ·  ctrl+p palette  ·  /effort  ·  /help[/dim]",
            classes="welcome-hints",
        )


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
                badges.append(f"[bold][$accent]{icon}[/] {escape(sanitize_terminal(att.name))}[dim]{escape(size_part)}[/dim]")
            yield Static("  ·  ".join(badges), classes="user-attachments")
        if self._item.text.strip():
            yield Markdown(sanitize_terminal(self._item.text), classes="user-markdown")


class _MeasuredMarkdown(Markdown):
    def __init__(
        self, markdown: str, *, on_start: Callable[[], None],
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
        self, item: AssistantMessageItem, *, widget_id: str | None = None,
        on_update_start: Callable[[], None] | None = None,
        on_update_complete: Callable[[Markdown, float, bool, bool], None] | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._markdown = (
            _MeasuredMarkdown(sanitize_terminal(item.text), on_start=on_update_start, on_complete=on_update_complete)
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
                peek = f"  [dim italic]{escape(_truncate(sanitize_terminal(last_line), 64))}[/dim italic]"
        left = f"[dim]∴[/dim] [dim italic]{label}[/dim italic]{peek}"
        return left, ""

    def _render_body(self) -> Text:
        text = self._item.text.strip() or "(empty)"
        return Text(_clamp_lines(sanitize_terminal(text), _MAX_EXPANDED_LINES), style="dim italic")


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
                Syntax(
                    code,
                    "python",
                    word_wrap=True,
                    theme="ansi_dark",
                    background_color="default",
                )
            )
        elif self._item.name == "edit_file" and parsed and (diff_lines := _build_edit_file_diff(parsed)):
            path_label = str(parsed.get("path") or parsed.get("file_path") or "")
            if path_label:
                parts.append(Text(sanitize_terminal(path_label), style="bold"))
            parts.append(_render_unified_diff(_clamp_lines(sanitize_terminal("\n".join(diff_lines)), _MAX_EXPANDED_LINES)))
        elif self._item.name == "shell" and parsed and isinstance(parsed.get("command"), str):
            cmd = _clamp_lines(sanitize_terminal(f"$ {parsed['command'].strip()}"), _MAX_EXPANDED_LINES)
            parts.append(Text(cmd, style="bold"))
        elif self._item.args_raw.strip():
            formatted_args = (
                json.dumps(parsed, indent=2, ensure_ascii=False)
                if parsed is not None
                else self._item.args_raw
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
        left = f"[$primary]◈[/] [$text]{escape(sanitize_terminal(srv))}[/]  [dim]{escape(sanitize_terminal(self._item.resource_uri))}[/dim]"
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
        self.update(f"{glyph} {escape(sanitize_terminal(self._item.text))}")


_MAX_DIFF_SIDE_CHARS = 32_000


def _extract_edit_pairs(parsed: dict[str, Any]) -> list[tuple[str, str]]:
    """Extract `(old, new)` replacement pairs from single or batch `edit_file` arguments."""
    pairs: list[tuple[str, str]] = []
    reps = parsed.get("replacements")
    if isinstance(reps, list):
        for entry in reps[:8]:
            if isinstance(entry, dict):
                for old_key, new_key in (
                    ("old_string", "new_string"),
                    ("old_text", "new_text"),
                    ("target", "replacement"),
                    ("search", "replace"),
                ):
                    if isinstance(entry.get(old_key), str) and isinstance(entry.get(new_key), str):
                        pairs.append((entry[old_key], entry[new_key]))
                        break
    if pairs:
        return pairs
    for old_key, new_key in (
        ("old_string", "new_string"),
        ("old_text", "new_text"),
        ("target", "replacement"),
        ("search", "replace"),
    ):
        if isinstance(parsed.get(old_key), str) and isinstance(parsed.get(new_key), str):
            return [(parsed[old_key], parsed[new_key])]
    return []


def _build_edit_file_diff(parsed: dict[str, Any]) -> list[str]:
    """Generate bounded unified diff lines from single or batch `edit_file` arguments."""
    pairs = _extract_edit_pairs(parsed)
    if not pairs:
        return []
    path = str(parsed.get("path") or parsed.get("file_path") or "file")
    out: list[str] = []
    for idx, (old_val, new_val) in enumerate(pairs):
        if len(old_val) > _MAX_DIFF_SIDE_CHARS or len(new_val) > _MAX_DIFF_SIDE_CHARS:
            out.append(f"@@ edit {idx + 1}: diff omitted ({len(old_val):,} -> {len(new_val):,} chars) @@")
            continue
        old_lines = old_val.splitlines()
        new_lines = new_val.splitlines()
        diff = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{path}" if idx == 0 else "",
                tofile=f"b/{path}" if idx == 0 else "",
                lineterm="",
                n=2,
            )
        )
        if not diff and old_val != new_val:
            diff = [f"@@ trailing newline / whitespace changed ({len(old_val)} -> {len(new_val)} chars) @@"]
        out.extend(diff)
        if len(out) >= _MAX_EXPANDED_LINES + 4:
            break
    return out


_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")


def _looks_like_unified_diff(text: str) -> bool:
    lines = text.splitlines()[:25]
    has_hunk = any(_HUNK_HEADER_RE.match(ln) for ln in lines)
    has_hdr = any(ln.startswith(("--- ", "+++ ", "diff --git ")) for ln in lines)
    has_change = any(
        ln.startswith(("+", "-")) and not ln.startswith(("+++ ", "--- ")) for ln in lines
    )
    return (has_hunk and has_change) or (has_hdr and has_change)


def _looks_like_json(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 2 or len(stripped) > _MAX_RESULT_CHARS or not (
        (stripped.startswith("{") and stripped.endswith("}"))
        or (stripped.startswith("[") and stripped.endswith("]"))
    ):
        return False
    try:
        from_json(stripped)
        return True
    except Exception:
        return False


def _render_unified_diff(diff_text: str) -> Text:
    """Colorize unified diff lines cleanly without mistaking hunk content for file headers."""
    rendered = Text()
    in_hunk = False
    for idx, line in enumerate(diff_text.splitlines()):
        if idx > 0:
            rendered.append("\n")
        if line.startswith("diff --git "):
            in_hunk = False
            rendered.append(line, style="bold dim")
        elif not in_hunk and line.startswith(("--- ", "+++ ")):
            rendered.append(line, style="bold dim")
        elif line.startswith("@@"):
            in_hunk = True
            rendered.append(line, style="#8aa4c8")
        elif line.startswith("+"):
            rendered.append(line, style="#7fb685")
        elif line.startswith("-"):
            rendered.append(line, style="#d7706f")
        else:
            rendered.append(line, style="dim")
    return rendered


_CANVAS_TOOL_VERBS = {
    "render_surface": "Render",
    "update_surface": "Update",
    "promote_surface": "Promote",
    "arrange_canvas": "Arrange",
    "manage_canvas_pages": "Pages",
    "remove_surface": "Remove",
    "read_canvas": "Read",
    "apply_canvas_template": "Open template",
    "save_canvas_template": "Save template",
    "describe_canvas_template": "Describe template",
    "search_canvas_templates": "Search templates",
}


def _tool_arg_preview(item: ToolCallItem) -> str:
    parsed = item.parsed_args if item.args_complete else None
    if parsed is not None:
        if verb := _CANVAS_TOOL_VERBS.get(item.name):
            target = (
                parsed.get("name")
                or parsed.get("query")
                or parsed.get("surface_id")
                or ("Canvas" if item.name.endswith("_canvas") else "surface")
            )
            return _truncate(f"{verb} {target}", 56)
        if item.name == "a2ui_create_surface" and isinstance(parsed.get("surface_id"), str):
            comps = parsed.get("components")
            n = len(comps) if isinstance(comps, list) else 0
            return _truncate(f"{parsed['surface_id']} · {n} components", 56)
        if item.name == "a2ui_update_components" and isinstance(parsed.get("surface_id"), str):
            comps = parsed.get("components")
            n = len(comps) if isinstance(comps, list) else 0
            return _truncate(f"{parsed['surface_id']} · +{n} components", 56)
        if item.name == "a2ui_update_data_model" and isinstance(parsed.get("surface_id"), str):
            path = parsed.get("path") or "/"
            return _truncate(f"{parsed['surface_id']} · {path}", 56)
        if item.name == "a2ui_delete_surface" and isinstance(parsed.get("surface_id"), str):
            return _truncate(f"{parsed['surface_id']} · delete", 56)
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
