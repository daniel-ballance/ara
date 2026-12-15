"""Tool argument previews, unified-diff formatting, and JSON helpers for transcript blocks."""

from __future__ import annotations

import difflib
import re
from typing import Any

from pydantic_core import from_json
from rich.text import Text

from ara.tui.models import ToolCallItem, truncate_text

MAX_EXPANDED_LINES = 14
MAX_RESULT_CHARS = 8_000
_MAX_DIFF_SIDE_CHARS = 32_000

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")

_CANVAS_TOOL_VERBS: dict[str, str] = {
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


def _extract_edit_pairs(parsed: dict[str, Any]) -> list[tuple[str, str]]:
    """Extract `(old, new)` replacement pairs from single or batch `edit_file` arguments."""
    key_pairs = (
        ("old_string", "new_string"),
        ("old_text", "new_text"),
        ("target", "replacement"),
        ("search", "replace"),
    )
    pairs: list[tuple[str, str]] = []
    reps = parsed.get("replacements")
    if isinstance(reps, list):
        for entry in reps[:8]:
            if isinstance(entry, dict):
                for old_key, new_key in key_pairs:
                    if isinstance(entry.get(old_key), str) and isinstance(entry.get(new_key), str):
                        pairs.append((entry[old_key], entry[new_key]))
                        break
    if pairs:
        return pairs
    for old_key, new_key in key_pairs:
        if isinstance(parsed.get(old_key), str) and isinstance(parsed.get(new_key), str):
            return [(parsed[old_key], parsed[new_key])]
    return []


def build_edit_file_diff(parsed: dict[str, Any]) -> list[str]:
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
        if len(out) >= MAX_EXPANDED_LINES + 4:
            break
    return out


def looks_like_unified_diff(text: str) -> bool:
    lines = text.splitlines()[:25]
    has_hunk = any(_HUNK_HEADER_RE.match(ln) for ln in lines)
    has_hdr = any(ln.startswith(("--- ", "+++ ", "diff --git ")) for ln in lines)
    has_change = any(
        ln.startswith(("+", "-")) and not ln.startswith(("+++ ", "--- ")) for ln in lines
    )
    return (has_hunk and has_change) or (has_hdr and has_change)


def looks_like_json(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 2 or len(stripped) > MAX_RESULT_CHARS or not (
        (stripped.startswith("{") and stripped.endswith("}"))
        or (stripped.startswith("[") and stripped.endswith("]"))
    ):
        return False
    try:
        from_json(stripped)
        return True
    except ValueError:
        return False


def render_unified_diff(diff_text: str) -> Text:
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


def tool_arg_preview(item: ToolCallItem) -> str:
    parsed = item.parsed_args if item.args_complete else None
    if parsed is not None:
        if verb := _CANVAS_TOOL_VERBS.get(item.name):
            target = (
                parsed.get("name")
                or parsed.get("query")
                or parsed.get("surface_id")
                or ("Canvas" if item.name.endswith("_canvas") else "surface")
            )
            return truncate_text(f"{verb} {target}", 56)
        if item.name == "a2ui_create_surface" and isinstance(parsed.get("surface_id"), str):
            comps = parsed.get("components")
            n = len(comps) if isinstance(comps, list) else 0
            return truncate_text(f"{parsed['surface_id']} · {n} components", 56)
        if item.name == "a2ui_update_components" and isinstance(parsed.get("surface_id"), str):
            comps = parsed.get("components")
            n = len(comps) if isinstance(comps, list) else 0
            return truncate_text(f"{parsed['surface_id']} · +{n} components", 56)
        if item.name == "a2ui_update_data_model" and isinstance(parsed.get("surface_id"), str):
            path = parsed.get("path") or "/"
            return truncate_text(f"{parsed['surface_id']} · {path}", 56)
        if item.name == "a2ui_delete_surface" and isinstance(parsed.get("surface_id"), str):
            return truncate_text(f"{parsed['surface_id']} · delete", 56)
        if item.name == "shell" and isinstance(parsed.get("command"), str):
            first = _first_nonempty_line(parsed["command"])
            return truncate_text(f"$ {first}", 62)
        if item.name == "read_file" and isinstance(parsed.get("path"), str):
            path = parsed["path"]
            start = parsed.get("start_line") or parsed.get("offset")
            end = parsed.get("end_line") or parsed.get("limit")
            rng = f":{start}-{end}" if start and end else ""
            return truncate_text(f"{path}{rng}", 62)
        if item.name in ("edit_file", "write_file") and isinstance(parsed.get("path"), str):
            return truncate_text(parsed["path"], 62)
        if item.name == "run_code" and isinstance(parsed.get("code"), str):
            lines = [ln.strip() for ln in parsed["code"].splitlines() if ln.strip()]
            if lines:
                first = lines[0]
                m = re.search(r'shell\(\s*(?:command\s*=\s*)?["\']([^"\']+)["\']', first)
                label = f"$ {m.group(1)}" if m else first
                extra = f"  (+{len(lines) - 1}L)" if len(lines) > 1 else ""
                return truncate_text(f"{label}{extra}", 62)
    return truncate_text(item.summary, 62)


def tool_result_peek(result: str) -> str:
    lines = [ln.strip() for ln in result.splitlines() if ln.strip()]
    if not lines:
        return ""
    return truncate_text(lines[-1], 32)


def _first_nonempty_line(text: str) -> str:
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), "")


def clamp_lines(text: str, max_lines: int) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    kept = "\n".join(lines[:max_lines])
    return f"{kept}\n… {len(lines) - max_lines} more lines"
