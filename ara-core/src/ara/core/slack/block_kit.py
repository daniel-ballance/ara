"""Pure, non-throwing A2UI v1.0 & AG-UI Interrupt compiler for Slack Block Kit and App Home."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

MAX_MESSAGE_BLOCKS = 50
MAX_HOME_BLOCKS = 100
_MAX_MRKDWN_CHARS = 2900
_MAX_HEADER_CHARS = 148
_MAX_BUTTON_CHARS = 72
_MAX_DEPTH = 12

_RICH_COMPONENTS = frozenset(
    {
        "DataGrid",
        "MetricCard",
        "MetricStrip",
        "BarChart",
        "LineChart",
        "AreaChart",
        "DonutChart",
        "Sparkline",
        "LogStream",
        "Timeline",
        "SplitPane",
    }
)


@dataclass
class CompiledSlackBlocks:
    """Result of compiling A2UI surface(s) into Slack Block Kit JSON."""

    blocks: list[dict[str, Any]] = field(default_factory=list)
    fallback_text: str = "Updated board"
    warnings: list[str] = field(default_factory=list)
    has_rich_board: bool = False


def _clip(text: str, limit: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _resolve_pointer(data_model: dict[str, Any], pointer: str) -> Any:
    if not pointer or pointer == "/":
        return data_model
    cur: Any = data_model
    for raw_seg in pointer.lstrip("/").split("/"):
        seg = raw_seg.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.isdigit() and int(seg) < len(cur):
            cur = cur[int(seg)]
        else:
            return None
    return cur


def _resolve_value(value: Any, data_model: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if "path" in value and isinstance(value["path"], str):
            resolved = _resolve_pointer(data_model, value["path"])
            if resolved is not None:
                return resolved
        for literal_key in ("literalString", "literalNumber", "literalBoolean", "literal"):
            if literal_key in value:
                return value[literal_key]
        if "value" in value:
            return _resolve_value(value["value"], data_model)
    return value


def _as_text(value: Any, data_model: dict[str, Any]) -> str:
    resolved = _resolve_value(value, data_model)
    if resolved is None:
        return ""
    if isinstance(resolved, bool):
        return "Yes" if resolved else "No"
    return str(resolved)


def _component_kind_and_props(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    # Supports both A2UI v1.0 flat `{id, component: "Text", ...}` and nested `{id, component: {"Text": {...}}}`.
    comp = raw.get("component")
    if isinstance(comp, str):
        props = {k: v for k, v in raw.items() if k not in ("id", "component", "weight")}
        return comp, props
    if isinstance(comp, dict) and len(comp) == 1:
        kind, props = next(iter(comp.items()))
        return str(kind), dict(props) if isinstance(props, dict) else {}
    kind = str(raw.get("type") or raw.get("$type") or "")
    props = {k: v for k, v in raw.items() if k not in ("id", "type", "$type")}
    return kind, props


def _child_ids(props: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if isinstance(props.get("child"), str):
        out.append(props["child"])
    children = props.get("children")
    if isinstance(children, list):
        out.extend(str(c) for c in children if isinstance(c, str))
    elif isinstance(children, dict):
        explicit = children.get("explicitList")
        if isinstance(explicit, list):
            out.extend(str(c) for c in explicit if isinstance(c, str))
    return out


def encode_a2ui_action_id(
    *, bot_id: str, scope_id: str, surface_id: str, action_name: str, component_id: str = "root"
) -> str:
    """Encode an A2UI button/checkbox callback into a Slack `action_id` (<= 255 chars)."""
    raw = f"ara_a2ui:{bot_id}:{scope_id}:{surface_id}:{component_id}:{action_name}"
    return raw[:255]


def encode_interrupt_action_id(
    *, bot_id: str, thread_id: str, interrupt_id: str, decision: str
) -> str:
    """Encode an AG-UI approval / AskUser reply into a Slack `action_id`."""
    return f"ara_int:{bot_id}:{thread_id}:{interrupt_id}:{decision}"[:255]


def parse_slack_action_id(action_id: str) -> dict[str, str] | None:
    """Parse an `ara_a2ui:*` or `ara_int:*` Slack `action_id`."""
    if action_id.startswith("ara_a2ui:"):
        parts = action_id.split(":", 5)
        if len(parts) == 6:
            return {
                "kind": "a2ui",
                "bot_id": parts[1],
                "scope_id": parts[2],
                "surface_id": parts[3],
                "component_id": parts[4],
                "action_name": parts[5],
            }
    if action_id.startswith("ara_int:"):
        parts = action_id.split(":", 4)
        if len(parts) == 5:
            return {
                "kind": "interrupt",
                "bot_id": parts[1],
                "thread_id": parts[2],
                "interrupt_id": parts[3],
                "decision": parts[4],
            }
    return None


def live_board_url(public_base_url: str | None, *, bot_id: str, board_id: str) -> str | None:
    if not public_base_url or not public_base_url.strip():
        return None
    base = public_base_url.strip().rstrip("/")
    return f"{base}/?bot={quote(bot_id, safe='')}&board={quote(board_id, safe='')}"


def _format_datagrid_summary(props: dict[str, Any], data_model: dict[str, Any]) -> str:
    title = _as_text(props.get("title"), data_model) or "Table"
    raw_columns = props.get("columns")
    columns: list[Any] = raw_columns if isinstance(raw_columns, list) else []
    rows = _resolve_value(props.get("rows"), data_model)
    if not isinstance(rows, list):
        rows = []
    col_keys = [
        str(c.get("key") or c.get("field") or c.get("id") or "")
        for c in columns
        if isinstance(c, dict)
    ]
    lines = [f"*{title}* ({len(rows)} rows)"]
    for row in rows[:5]:
        if isinstance(row, dict):
            vals = [str(row.get(k, "")) for k in col_keys[:3] if k and row.get(k) is not None]
            if not vals:
                vals = [str(v) for v in list(row.values())[:3]]
            lines.append("• " + " — ".join(vals))
    if len(rows) > 5:
        lines.append(f"_…and {len(rows) - 5} more rows_")
    return _clip("\n".join(lines), _MAX_MRKDWN_CHARS)


def _format_metric_summary(props: dict[str, Any], data_model: dict[str, Any]) -> str:
    label = _as_text(props.get("label") or props.get("title"), data_model) or "Metric"
    value = _as_text(props.get("value"), data_model) or "—"
    delta = _as_text(props.get("delta") or props.get("subtitle"), data_model)
    suffix = f" ({delta})" if delta else ""
    return _clip(f"*{label}:* `{value}`{suffix}", _MAX_MRKDWN_CHARS)


class _SurfaceCompiler:
    def __init__(
        self,
        *,
        bot_id: str,
        scope_id: str,
        surface_id: str,
        components: dict[str, dict[str, Any]],
        data_model: dict[str, Any],
        max_blocks: int,
    ) -> None:
        self.bot_id = bot_id
        self.scope_id = scope_id
        self.surface_id = surface_id
        self.components = components
        self.data_model = data_model
        self.max_blocks = max_blocks
        self.blocks: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.has_rich_board = False
        self.first_heading = ""
        self._pending_buttons: list[dict[str, Any]] = []
        self._pending_checkboxes: list[tuple[dict[str, Any], bool]] = []
        self._visited: set[str] = set()

    def _emit(self, block: dict[str, Any]) -> None:
        if len(self.blocks) < self.max_blocks:
            self.blocks.append(block)
        else:
            self.warnings.append(f"Truncated blocks at Slack cap ({self.max_blocks}).")

    def _flush_grouped(self) -> None:
        if self._pending_checkboxes:
            options = [opt for opt, _checked in self._pending_checkboxes[:10]]
            initial = [opt for opt, checked in self._pending_checkboxes[:10] if checked]
            element: dict[str, Any] = {
                "type": "checkboxes",
                "action_id": encode_a2ui_action_id(
                    bot_id=self.bot_id,
                    scope_id=self.scope_id,
                    surface_id=self.surface_id,
                    component_id="checklist",
                    action_name="toggle_checkboxes",
                ),
                "options": options,
            }
            if initial:
                element["initial_options"] = initial
            self._emit({"type": "actions", "elements": [element]})
            self._pending_checkboxes.clear()

        if self._pending_buttons:
            self._emit({"type": "actions", "elements": self._pending_buttons[:5]})
            self._pending_buttons.clear()

    def visit(self, comp_id: str, *, depth: int = 0) -> None:
        if depth > _MAX_DEPTH or comp_id in self._visited or len(self.blocks) >= self.max_blocks:
            return
        raw = self.components.get(comp_id)
        if not raw:
            return
        self._visited.add(comp_id)
        kind, props = _component_kind_and_props(raw)

        if kind == "Text":
            self._flush_grouped()
            text = _as_text(props.get("text") or props.get("value"), self.data_model)
            if not text:
                return
            hint = str(props.get("usageHint") or props.get("variant") or "body").lower()
            if hint in ("h1", "h2"):
                if not self.first_heading:
                    self.first_heading = text
                self._emit({"type": "header", "text": {"type": "plain_text", "text": _clip(text, _MAX_HEADER_CHARS)}})
            elif hint == "caption":
                self._emit({"type": "context", "elements": [{"type": "mrkdwn", "text": _clip(text, _MAX_MRKDWN_CHARS)}]})
            else:
                formatted = f"*{text}*" if hint == "h3" else text
                self._emit({"type": "section", "text": {"type": "mrkdwn", "text": _clip(formatted, _MAX_MRKDWN_CHARS)}})
            return

        if kind == "CheckBox":
            label = _as_text(props.get("label"), self.data_model) or comp_id
            checked = bool(_resolve_value(props.get("value"), self.data_model))
            path = props.get("value", {}).get("path", "") if isinstance(props.get("value"), dict) else ""
            val = json.dumps({"componentId": comp_id, "path": path})[:75]
            opt = {"text": {"type": "plain_text", "text": _clip(label, 75)}, "value": val}
            self._pending_checkboxes.append((opt, checked))
            if len(self._pending_checkboxes) >= 10:
                self._flush_grouped()
            return

        if kind == "Button":
            label = _as_text(props.get("label") or props.get("text"), self.data_model)
            if not label and isinstance(props.get("child"), str):
                child_raw = self.components.get(props["child"])
                if child_raw:
                    _, child_props = _component_kind_and_props(child_raw)
                    label = _as_text(child_props.get("text") or child_props.get("value"), self.data_model)
            label = label or comp_id
            raw_action = props.get("action")
            action: dict[str, Any] = raw_action if isinstance(raw_action, dict) else {}
            action_name = str(action.get("name") or props.get("actionId") or comp_id)
            btn: dict[str, Any] = {
                "type": "button",
                "text": {"type": "plain_text", "text": _clip(label, _MAX_BUTTON_CHARS)},
                "action_id": encode_a2ui_action_id(
                    bot_id=self.bot_id,
                    scope_id=self.scope_id,
                    surface_id=self.surface_id,
                    component_id=comp_id,
                    action_name=action_name,
                ),
                "value": json.dumps({"action": action_name, "componentId": comp_id})[:1900],
            }
            if props.get("primary") or props.get("variant") == "primary":
                btn["style"] = "primary"
            elif props.get("variant") == "danger":
                btn["style"] = "danger"
            self._pending_buttons.append(btn)
            if len(self._pending_buttons) >= 5:
                self._flush_grouped()
            return

        if kind == "Divider":
            self._flush_grouped()
            self._emit({"type": "divider"})
            return

        if kind == "Image":
            self._flush_grouped()
            url = _as_text(props.get("url") or props.get("src"), self.data_model)
            alt = _as_text(props.get("alt") or props.get("altText"), self.data_model) or "Image"
            if url.startswith("https://"):
                self._emit({"type": "image", "image_url": url, "alt_text": _clip(alt, 200)})
            return

        if kind in _RICH_COMPONENTS:
            self._flush_grouped()
            self.has_rich_board = True
            if kind == "DataGrid":
                summary = _format_datagrid_summary(props, self.data_model)
            elif kind in ("MetricCard", "MetricStrip"):
                summary = _format_metric_summary(props, self.data_model)
            else:
                title = _as_text(props.get("title") or props.get("label"), self.data_model) or kind
                summary = f"*{title}* _(interactive {kind} — open Live Board for full view)_"
            self._emit({"type": "section", "text": {"type": "mrkdwn", "text": summary}})
            return

        if kind in ("Card", "Column", "Row", "List", "Tabs", "Modal"):
            if kind == "Card" and self.blocks:
                self._flush_grouped()
            for child in _child_ids(props):
                self.visit(child, depth=depth + 1)
            self._flush_grouped()
            return

        # Unknown / container fallback: traverse any declared children cleanly.
        children = _child_ids(props)
        if children:
            for child in children:
                self.visit(child, depth=depth + 1)
            self._flush_grouped()
        elif kind:
            self.warnings.append(f"Unsupported A2UI component {kind!r} skipped.")


def _extract_surfaces(projection: dict[str, Any]) -> list[dict[str, Any]]:
    raw = projection.get("surfaces")
    if isinstance(raw, list):
        return [s for s in raw if isinstance(s, dict)]
    if isinstance(raw, dict):
        return [s for s in raw.values() if isinstance(s, dict)]
    tiles = projection.get("tiles")
    if isinstance(tiles, list):
        return [t for t in tiles if isinstance(t, dict)]
    return []


def compile_a2ui_to_blocks(
    projection: dict[str, Any],
    *,
    bot_id: str,
    scope_id: str,
    public_base_url: str | None = None,
    max_blocks: int = MAX_MESSAGE_BLOCKS,
    include_open_board_button: bool = True,
) -> CompiledSlackBlocks:
    """Compile an Ara A2UI surface projection into valid Slack Block Kit blocks."""
    surfaces = _extract_surfaces(projection)
    result = CompiledSlackBlocks()
    budget = max_blocks - (1 if include_open_board_button and public_base_url else 0)

    for surface in surfaces:
        if len(result.blocks) >= budget:
            break
        surface_id = str(surface.get("surfaceId") or surface.get("id") or "surface")
        raw_dm = surface.get("dataModel")
        data_model: dict[str, Any] = raw_dm if isinstance(raw_dm, dict) else {}
        raw_components = surface.get("components")
        comp_map: dict[str, dict[str, Any]] = {}
        root_id = str(surface.get("rootId") or surface.get("root") or "root")
        if isinstance(raw_components, list):
            for idx, item in enumerate(raw_components):
                if isinstance(item, dict):
                    cid = str(item.get("id") or f"c-{idx}")
                    comp_map[cid] = item
            if root_id not in comp_map and comp_map:
                root_id = next(iter(comp_map))
        elif isinstance(raw_components, dict):
            comp_map = {str(k): v for k, v in raw_components.items() if isinstance(v, dict)}
            if root_id not in comp_map and comp_map:
                root_id = next(iter(comp_map))

        if not comp_map:
            continue
        compiler = _SurfaceCompiler(
            bot_id=bot_id,
            scope_id=scope_id,
            surface_id=surface_id,
            components=comp_map,
            data_model=data_model,
            max_blocks=budget - len(result.blocks),
        )
        compiler.visit(root_id)
        compiler._flush_grouped()
        if compiler.blocks:
            if result.blocks and len(result.blocks) < budget:
                result.blocks.append({"type": "divider"})
            result.blocks.extend(compiler.blocks)
        if compiler.first_heading and result.fallback_text == "Updated board":
            result.fallback_text = compiler.first_heading
        result.warnings.extend(compiler.warnings)
        result.has_rich_board = result.has_rich_board or compiler.has_rich_board

    board_link = live_board_url(public_base_url, bot_id=bot_id, board_id=scope_id)
    if include_open_board_button and board_link and (result.blocks or result.has_rich_board):
        result.blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Open Live Board →"},
                        "url": board_link,
                        "action_id": f"ara_open_board:{bot_id}:{scope_id}"[:255],
                    }
                ],
            }
        )
    return result


def build_interrupt_blocks(
    *,
    bot_id: str,
    thread_id: str,
    interrupt_id: str,
    title: str,
    summary: str,
    options: list[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Build interactive Slack Block Kit buttons for an AG-UI approval or AskUser interrupt."""
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": _clip(title, _MAX_HEADER_CHARS)}},
        {"type": "section", "text": {"type": "mrkdwn", "text": _clip(summary, _MAX_MRKDWN_CHARS)}},
    ]
    if options:
        elements = [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": _clip(label, _MAX_BUTTON_CHARS)},
                "action_id": encode_interrupt_action_id(
                    bot_id=bot_id, thread_id=thread_id, interrupt_id=interrupt_id, decision=value
                ),
                "value": value[:1900],
            }
            for value, label in options[:5]
        ]
    else:
        elements = [
            {
                "type": "button",
                "style": "primary",
                "text": {"type": "plain_text", "text": "Approve"},
                "action_id": encode_interrupt_action_id(
                    bot_id=bot_id, thread_id=thread_id, interrupt_id=interrupt_id, decision="approve"
                ),
                "value": "approve",
            },
            {
                "type": "button",
                "style": "danger",
                "text": {"type": "plain_text", "text": "Deny"},
                "action_id": encode_interrupt_action_id(
                    bot_id=bot_id, thread_id=thread_id, interrupt_id=interrupt_id, decision="deny"
                ),
                "value": "deny",
            },
        ]
    blocks.append({"type": "actions", "elements": elements})
    return blocks


def build_app_home_view(
    *,
    bot_id: str,
    display_name: str,
    description: str,
    board_id: str,
    projection: dict[str, Any] | None = None,
    routines: list[dict[str, Any]] | None = None,
    public_base_url: str | None = None,
) -> dict[str, Any]:
    """Build a Slack App Home `home` view compiling the bot's Live Board and routines."""
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": _clip(display_name, _MAX_HEADER_CHARS)}},
    ]
    if description:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": _clip(description, _MAX_MRKDWN_CHARS)}})
    board_link = live_board_url(public_base_url, bot_id=bot_id, board_id=board_id)
    if board_link:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "style": "primary",
                        "text": {"type": "plain_text", "text": "Open Live Board in Ara →"},
                        "url": board_link,
                        "action_id": f"ara_open_home_board:{bot_id}"[:255],
                    }
                ],
            }
        )
    if projection:
        compiled = compile_a2ui_to_blocks(
            projection,
            bot_id=bot_id,
            scope_id=board_id,
            public_base_url=None,
            max_blocks=MAX_HOME_BLOCKS - len(blocks) - 6,
            include_open_board_button=False,
        )
        if compiled.blocks:
            blocks.append({"type": "divider"})
            blocks.extend(compiled.blocks)
    if routines:
        blocks.append({"type": "divider"})
        lines = ["*Scheduled Routines*"]
        for r in routines[:10]:
            state = "On" if r.get("enabled", True) else "Paused"
            sched = r.get("cron") or f"every {r.get('intervalSeconds')}s"
            lines.append(f"• *{r.get('name', 'Routine')}* (`{sched}`) — {state}")
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": _clip("\n".join(lines), _MAX_MRKDWN_CHARS)}})
    return {"type": "home", "blocks": blocks[:MAX_HOME_BLOCKS]}
