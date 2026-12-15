"""Icon glyphs and safe text/URL/widget-ID helpers for A2UI rendering in `ara-tui`."""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from rich.text import Text

from ara.tui.terminal import sanitize_terminal

if TYPE_CHECKING:
    from a2ui.core.resolution import ComponentNode

SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")

ICON_GLYPHS: dict[str, str] = {
    "accountCircle": "◉",
    "add": "+",
    "arrowBack": "←",
    "arrowForward": "→",
    "attachFile": "📎",
    "calendarToday": "📅",
    "call": "☎",
    "camera": "📷",
    "check": "✓",
    "close": "✕",
    "delete": "⌫",
    "download": "↓",
    "edit": "✎",
    "error": "✗",
    "event": "◈",
    "fastForward": "⏩",
    "favorite": "♥",
    "favoriteOff": "♡",
    "folder": "📁",
    "help": "?",
    "home": "⌂",
    "info": "ℹ",
    "locationOn": "📍",
    "lock": "🔒",
    "lockOpen": "🔓",
    "mail": "✉",
    "menu": "☰",
    "moreHoriz": "…",
    "moreVert": "⋮",
    "notifications": "🔔",
    "notificationsOff": "🔕",
    "pause": "⏸",
    "payment": "💳",
    "person": "●",
    "phone": "☎",
    "photo": "🖼",
    "play": "▶",
    "print": "🖨",
    "refresh": "↻",
    "rewind": "⏪",
    "search": "⌕",
    "send": "➤",
    "settings": "⚙",
    "share": "↗",
    "shoppingCart": "🛒",
    "skipNext": "⏭",
    "skipPrevious": "⏮",
    "star": "★",
    "starHalf": "⯪",
    "starOff": "☆",
    "stop": "■",
    "upload": "↑",
    "visibility": "👁",
    "visibilityOff": "⊘",
    "volumeDown": "🔉",
    "volumeMute": "🔇",
    "volumeOff": "🔇",
    "volumeUp": "🔊",
    "warning": "⚠",
}


def safe_widget_id(raw: str) -> str:
    cleaned = SAFE_ID_RE.sub("-", raw).strip("-")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"w-{cleaned}"
    return cleaned


def unwrap_value(val: Any) -> Any:
    """Unwrap an `a2ui-core` `ResolvedBinding` / `WritableBinding` to its plain value."""
    if hasattr(val, "value") and not isinstance(val, (dict, list, str, bytes, int, float, bool)):
        return val.value
    return val


def safe_float(val: Any, default: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError):
        return default


def safe_open_url(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    parsed = urlparse(trimmed)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return trimmed
    return None


def plain_text(value: str, *, style: str = "") -> Text:
    return Text(sanitize_terminal(value), style=style)


def extract_node_text(node: ComponentNode | None, *, depth: int = 0) -> str:
    """Extract a concise plain-text label from a Button/Modal trigger component node."""
    if node is None or depth > 8:
        return ""
    if node.type == "Text":
        return str(unwrap_value(node.props.get("text")) or "").strip()
    if node.type == "Icon":
        name = unwrap_value(node.props.get("name"))
        if isinstance(name, str):
            return ICON_GLYPHS.get(name, name)
        return "◈"
    if node.type in ("Row", "Column"):
        children = node.props.get("children")
        if isinstance(children, list):
            parts = [
                extract_node_text(c, depth=depth + 1)
                for c in children
                if hasattr(c, "type") and hasattr(c, "props")
            ]
            return " ".join(p for p in parts if p)
    child = node.props.get("child")
    if hasattr(child, "type") and hasattr(child, "props"):
        return extract_node_text(child, depth=depth + 1)
    return ""
