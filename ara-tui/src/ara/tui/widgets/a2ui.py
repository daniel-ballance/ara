"""Official Google A2UI v1.0 Basic Catalog renderer for Ara's Textual TUI.

Processes canonical A2UI v1.0 `a2ui_operations` (`createSurface`,
`updateComponents`, `updateDataModel`, `deleteSurface`) using `a2ui-core`'s
`MessageProcessor` + `NodeResolver` + `BasicCatalog()`, rendering all 18 Basic
Catalog components natively into Textual widgets with reactive two-way data
binding, `@checks` validation enforcement, cycle/node-budget guards, and
canonical v1.0 `action` dispatch.
"""

from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

lazy from a2ui.core.processing import MessageProcessor
lazy from a2ui.core.resolution import ComponentNode, NodeResolver
lazy from a2ui.core.state.data_model import DataModel
from rich.markup import escape
from rich.syntax import Syntax
from rich.table import Table as RichTable
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, HorizontalScroll, Vertical
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Markdown, Rule, Static, TextArea

from ara.core.a2ui import MAX_SURFACE_DEPTH, MAX_SURFACE_NODES, get_supported_catalogs
from ara.tui.models import A2UISurfaceItem
from ara.tui.terminal import sanitize_terminal

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")

_ICON_GLYPHS: dict[str, str] = {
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


def _safe_widget_id(raw: str) -> str:
    cleaned = _SAFE_ID_RE.sub("-", raw).strip("-")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"w-{cleaned}"
    return cleaned


def _unwrap(val: Any) -> Any:
    """Unwrap an `a2ui-core` `ResolvedBinding` / `WritableBinding` to its plain value."""
    if hasattr(val, "value") and not isinstance(val, (dict, list, str, bytes, int, float, bool)):
        return val.value
    return val


def _safe_float(val: Any, default: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError):
        return default


def _safe_open_url(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    parsed = urlparse(trimmed)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return trimmed
    return None


def _plain_text(value: str, *, style: str = "") -> Text:
    return Text(sanitize_terminal(value), style=style)


def _extract_node_text(node: ComponentNode | None, *, depth: int = 0) -> str:
    """Extract a concise plain-text label from a Button/Modal trigger component node."""
    if node is None or depth > 8:
        return ""
    if node.type == "Text":
        return str(_unwrap(node.props.get("text")) or "").strip()
    if node.type == "Icon":
        name = _unwrap(node.props.get("name"))
        if isinstance(name, str):
            return _ICON_GLYPHS.get(name, name)
        return "◈"
    if node.type in ("Row", "Column"):
        children = node.props.get("children")
        if isinstance(children, list):
            parts = [
                _extract_node_text(c, depth=depth + 1)
                for c in children
                if isinstance(c, ComponentNode)
            ]
            return " ".join(p for p in parts if p)
    child = node.props.get("child")
    if isinstance(child, ComponentNode):
        return _extract_node_text(child, depth=depth + 1)
    return ""


class A2UIActionTriggered(Message):
    """Posted when the user triggers an A2UI v1.0 component action."""

    def __init__(
        self,
        *,
        name: str,
        surface_id: str,
        source_component_id: str = "root",
        timestamp: str | None = None,
        context: dict[str, Any] | None = None,
        user_message: str | None = None,
        instance_id: str | None = None,
        data_model: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.name = name
        self.surface_id = surface_id
        self.source_component_id = source_component_id
        self.timestamp = timestamp or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.context = dict(context or {})
        self.user_message = user_message
        self.instance_id = instance_id
        self.data_model = dict(data_model) if isinstance(data_model, dict) else None


class A2UIPinRequested(Message):
    """Posted when the user pins an inline A2UI card to Canvas."""

    def __init__(self, *, instance_id: str) -> None:
        super().__init__()
        self.instance_id = instance_id


class A2UICanvasControlRequested(Message):
    """Posted for Canvas tile controls (`jump`, `move_up`, `move_down`, `dismiss`)."""

    def __init__(self, *, instance_id: str, op: str) -> None:
        super().__init__()
        self.instance_id = instance_id
        self.op = op


class A2UISurfaceBlock(Vertical):
    """Container widget that executes and renders an A2UI v1.0 surface via `a2ui-core`."""

    DEFAULT_CLASSES = "block a2ui-surface"

    def __init__(
        self,
        item: A2UISurfaceItem,
        *,
        custom_renderers: Mapping[str, Callable[[dict[str, Any]], Widget]] | None = None,
        widget_id: str | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._custom_renderers: dict[str, Callable[[dict[str, Any]], Widget]] = {
            k.lower(): v
            for k, v in (custom_renderers or {}).items()
            if k.lower() not in ("button", "action")
        }
        self._processor: MessageProcessor | None = None
        self._resolver: NodeResolver | None = None
        self._rendered_revision: int = -1
        self._rendered_item_id: int = -1
        self._action_callbacks: dict[
            str,
            tuple[ComponentNode, Callable[[], None] | None, str | None, Mapping[str, Any]],
        ] = {}
        self._field_errors: list[tuple[Static, ComponentNode]] = []
        self._focus_keys: dict[str, tuple[str, str]] = {}
        self._drafts: dict[str, Any] = {}
        self._server_model: Any = None
        self._initial_data_model: dict[str, Any] | None = None
        self._bound_text_widgets: list[tuple[Widget, ComponentNode, bool]] = []
        self._bound_buttons: list[tuple[Button, ComponentNode]] = []
        self._input_bindings: dict[str, tuple[Any, str]] = {}
        self._choice_meta: dict[str, tuple[Any, str, str]] = {}
        self._slider_meta: dict[str, tuple[Any, float, float, float]] = {}
        self._tab_state: dict[str, int] = {}
        self._tab_buttons: dict[str, tuple[str, int]] = {}
        self._modal_open: dict[str, bool] = {}
        self._modal_buttons: dict[str, str] = {}
        self._last_error: str | None = None
        self._sync_processor(reset=True)

    @property
    def _effective_surface_id(self) -> str:
        return self._item.surface_id or self._item.id

    def _on_processor_action(self, action: dict[str, Any]) -> None:
        dm: dict[str, Any] | None = None
        if self._processor is not None:
            surf = self._processor.model.get_surface(self._effective_surface_id)
            if surf is not None:
                raw_dm = surf.data_model.get("/")
                if isinstance(raw_dm, dict):
                    dm = copy.deepcopy(raw_dm)
        self.post_message(
            A2UIActionTriggered(
                name=str(action.get("name") or ""),
                surface_id=str(action.get("surfaceId") or self._effective_surface_id),
                source_component_id=str(action.get("sourceComponentId") or "root"),
                timestamp=str(action.get("timestamp") or "") or None,
                context=dict(action.get("context") or {})
                if isinstance(action.get("context"), dict)
                else {},
                user_message=str(action["userMessage"])
                if isinstance(action.get("userMessage"), str)
                else None,
                instance_id=self._item.instance_id,
                data_model=dm,
            )
        )

    def _sync_processor(self, *, reset: bool) -> None:
        ops = self._item.operations
        item_changed = (
            reset
            or self._processor is None
            or self._item.revision != self._rendered_revision
            or id(self._item) != self._rendered_item_id
        )
        if not item_changed:
            return

        if self._resolver is not None:
            self._resolver.dispose()
            self._resolver = None
        if self._processor is not None:
            self._processor.dispose()
            self._processor = None

        self._processor = MessageProcessor(
            catalogs=get_supported_catalogs(),
            action_handler=self._on_processor_action,
        )
        self._last_error = None
        if ops:
            try:
                self._processor.process_messages(ops)
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"

        self._rendered_revision = self._item.revision
        self._rendered_item_id = id(self._item)

        surface = self._processor.model.get_surface(self._effective_surface_id)
        if surface is not None:
            try:
                raw_root_dm = surface.data_model.get("/")
                if self._initial_data_model is None and isinstance(raw_root_dm, dict):
                    self._initial_data_model = copy.deepcopy(raw_root_dm)
                server_model = DataModel(raw_root_dm)
                # Incoming snapshots carry the server's data. Keep local edits on
                # paths whose server value did not change.
                if self._server_model is not None:
                    self._drafts = {
                        path: value for path, value in self._drafts.items()
                        if server_model.get(path) == self._server_model.get(path)
                    }
                    for path, value in self._drafts.items():
                        surface.data_model.set(path, value)
                self._server_model = server_model
                self._resolver = NodeResolver(surface)
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"

    def on_unmount(self) -> None:
        if self._resolver is not None:
            self._resolver.dispose()
            self._resolver = None
        if self._processor is not None:
            self._processor.dispose()
            self._processor = None

    def compose(self) -> ComposeResult:
        yield from self._build_children()

    async def refresh_from_item(
        self,
        item: A2UISurfaceItem | None = None,
        *,
        custom_renderers: Mapping[str, Callable[[dict[str, Any]], Widget]] | None = None,
        reset: bool = False,
    ) -> None:
        if item is not None:
            self._item = item
        if custom_renderers is not None:
            self._custom_renderers = {
                k.lower(): v
                for k, v in custom_renderers.items()
                if k.lower() not in ("button", "action")
            }
        self._sync_processor(reset=reset)
        await self._rerender()

    async def _rerender(self) -> None:
        focused_id: str | None = None
        had_focus = False
        try:
            focused = self.app.focused
            if focused is not None and (focused is self or self in focused.ancestors):
                had_focus = True
                focused_id = focused.id
        except Exception:
            had_focus = False
        focus_key = self._focus_keys.get(focused_id)
        await self.remove_children()
        children = list(self._build_children())
        if children:
            await self.mount(*children)
        if had_focus:
            restored = next((key for key, value in self._focus_keys.items() if value == focus_key), None)
            if restored:
                widget = self.query_one(f"#{restored}")
                if not widget.disabled:
                    widget.focus()
                    return
            composer = self.app.query("#composer-input")
            if composer:
                composer.first().focus()
            else:
                self.screen.set_focus(None)

    def _track_focus(self, widget_id: str, node: ComponentNode, part: str = "") -> None:
        self._focus_keys[widget_id] = (node.instance_id, part)

    def _validation_widget(self, node: ComponentNode) -> Static:
        widget = Static(classes="a2ui-validation-err")
        self._field_errors.append((widget, node))
        self._update_validation(widget, node)
        return widget

    @staticmethod
    def _update_validation(widget: Static, node: ComponentNode) -> None:
        errors = node.validation_errors
        widget.display = bool(errors)
        widget.update(_plain_text("\n".join(f"! {err}" for err in errors), style="red"))

    def _write_binding(self, binding: Any, value: Any) -> None:
        if hasattr(binding, "set") and _unwrap(binding) != value:
            self._drafts[binding.path] = value
            binding.set(value)

    def _clear_bindings(self) -> None:
        self._field_errors.clear()
        self._focus_keys.clear()
        self._action_callbacks.clear()
        self._bound_text_widgets.clear()
        self._bound_buttons.clear()
        self._input_bindings.clear()
        self._choice_meta.clear()
        self._slider_meta.clear()
        self._tab_buttons.clear()
        self._modal_buttons.clear()

    def _refresh_live_bindings_in_place(self) -> None:
        """Update bound Text widgets and Button validity without tearing down focused inputs."""
        for widget, node, is_caption in self._bound_text_widgets:
            try:
                raw_text = sanitize_terminal(str(_unwrap(node.props.get("text")) or ""))
                if isinstance(widget, Static) and not isinstance(widget, Markdown):
                    widget.update(_plain_text(raw_text, style="dim" if is_caption else ""))
                elif isinstance(widget, Markdown):
                    self.app.call_later(widget.update, raw_text)
            except Exception:
                pass
        for btn, node in self._bound_buttons:
            try:
                btn.disabled = self._item.stale or (not bool(node.is_valid))
                btn.label = _plain_text(_extract_node_text(node.props.get("child")) or node.component_id)
            except Exception:
                pass

        for widget, node in self._field_errors:
            self._update_validation(widget, node)

    def _build_children(self) -> list[Widget]:
        self._clear_bindings()
        safe_key = _SAFE_ID_RE.sub("-", self._item.instance_id or self._item.id).strip("-") or "sf"

        # Promoted inline cards collapse into a compact 1-line pill in the transcript.
        if self._item.promoted:
            title = self._item.title or self._item.surface_id or self._item.id
            if self._item.placement == "canvas":
                btn = Button(
                    _plain_text(f"↗ {title} — Live on Canvas (Ctrl+G)"),
                    id=f"a2ui-jump-{safe_key}",
                    classes="a2ui-button chip-btn",
                    compact=True,
                )
                return [btn]
            return [Static(_plain_text(f"{title} · Removed", style="dim"), classes="a2ui-text")]

        widgets: list[Widget] = []
        header_bits: list[Widget] = []
        title_str = self._item.title or (
            (self._item.surface_id or self._item.id) if self._item.placement == "canvas" else ""
        )
        if title_str:
            title_text = _plain_text(title_str, style="bold")
            if self._item.stale:
                title_text.append("  [Expired]", style="yellow")
            header_bits.append(Static(title_text, classes="a2ui-title"))

        if self._item.placement == "inline" and self._item.instance_id:
            header_bits.append(
                Button(
                    "Pin to Canvas",
                    id=f"a2ui-pin-{safe_key}",
                    classes="a2ui-button chip-btn a2ui-canvas-chrome",
                    compact=True,
                )
            )
        elif self._item.placement == "canvas" and self._item.instance_id:
            header_bits.extend(
                [
                    Button("↑", id=f"a2ui-up-{safe_key}", classes="a2ui-button chip-btn a2ui-canvas-chrome", compact=True),
                    Button("↓", id=f"a2ui-dn-{safe_key}", classes="a2ui-button chip-btn a2ui-canvas-chrome", compact=True),
                    Button("✕", id=f"a2ui-rm-{safe_key}", classes="a2ui-button chip-btn a2ui-canvas-chrome", compact=True),
                ]
            )
        if header_bits:
            widgets.append(Horizontal(*header_bits, classes="a2ui-row"))

        if self._last_error:
            widgets.append(
                Static(
                    _plain_text(f"A2UI surface error: {self._last_error}", style="bold red"),
                    classes="a2ui-fallback a2ui-custom-error",
                )
            )
        elif self._resolver is not None and self._resolver.root is not None:
            try:
                budget = [0]
                widgets.append(
                    self._render_node(
                        self._resolver.root,
                        path="root",
                        ancestors=frozenset(),
                        depth=0,
                        budget=budget,
                    )
                )
            except Exception as exc:
                widgets.append(
                    Static(
                        _plain_text(f"A2UI render error ({type(exc).__name__}): {exc}", style="bold red"),
                        classes="a2ui-fallback a2ui-custom-error",
                    )
                )
        elif self._item.operations:
            widgets.append(
                Static(
                    Syntax(
                        # ensure_ascii=False leaves C1 controls (e.g. U+009B CSI) raw.
                        sanitize_terminal(json.dumps(self._item.operations, indent=2, ensure_ascii=False)),
                        "json",
                        theme="ansi_dark",
                        background_color="default",
                    ),
                    classes="a2ui-fallback",
                )
            )

        if self._item.last_interaction:
            lbl = str(self._item.last_interaction.get("label") or self._item.last_interaction.get("actionId") or "")
            st = str(self._item.last_interaction.get("status") or "sent")
            status_label = "Failed" if st == "failed" else st
            widgets.append(Static(_plain_text(f"↳ {status_label}: {lbl}", style="dim"), classes="a2ui-text"))
        return widgets

    def _raw_button_action(self, node: ComponentNode) -> Mapping[str, Any]:
        surface = self._processor.model.get_surface(self._effective_surface_id) if self._processor is not None else None
        component = surface.components_model.get(node.component_id) if surface else None
        action = component.properties.get("action") if component else None
        return action if isinstance(action, Mapping) else {}

    def _extract_open_url(self, node: ComponentNode, raw_action: Mapping[str, Any]) -> str | None:
        """Check whether a Button's raw model action is an `openUrl` functionCall."""
        fn_call = raw_action.get("functionCall")
        if isinstance(fn_call, Mapping) and fn_call.get("@call") == "openUrl":
            args = fn_call.get("args")
            if isinstance(args, Mapping):
                resolved = node.data_context.resolve_dynamic_value(args.get("url"))
                return _safe_open_url(resolved)
        return None

    def _apply_client_function_call(self, node: ComponentNode, fn_call: Mapping[str, Any]) -> tuple[bool, str | None]:
        """Execute Ara client-side state functionCalls (`setData`, `mergeData`, `toggleData`, `resetData`, `batch`)."""
        if self._processor is None:
            return False, None
        surface = self._processor.model.get_surface(self._effective_surface_id)
        if surface is None:
            return False, None

        def _exec_one(call_obj: Mapping[str, Any]) -> tuple[bool, str | None]:
            name = call_obj.get("@call")
            args = call_obj.get("args") if isinstance(call_obj.get("args"), Mapping) else {}
            if name == "openUrl":
                return False, _safe_open_url(node.data_context.resolve_dynamic_value(args.get("url")))
            if name == "setData" and isinstance(args.get("path"), str) and args["path"]:
                val = node.data_context.resolve_dynamic_value(args.get("value"))
                surface.data_model.set(args["path"], copy.deepcopy(val))
                self._drafts[args["path"]] = copy.deepcopy(val)
                return True, None
            if name == "toggleData" and isinstance(args.get("path"), str) and args["path"]:
                cur = surface.data_model.get(args["path"])
                nxt = not bool(cur)
                surface.data_model.set(args["path"], nxt)
                self._drafts[args["path"]] = nxt
                return True, None
            if name == "mergeData" and isinstance(args.get("values"), Mapping):
                resolved_vals = {
                    str(k): copy.deepcopy(node.data_context.resolve_dynamic_value(v))
                    for k, v in args["values"].items()
                    if k not in ("__proto__", "constructor", "prototype")
                }
                target_path = str(args.get("path") or "/").strip() or "/"
                existing = surface.data_model.get(target_path)
                merged = {**(existing if isinstance(existing, dict) else {}), **resolved_vals}
                surface.data_model.set(target_path, merged)
                if target_path == "/":
                    self._drafts.update(resolved_vals)
                else:
                    self._drafts[target_path] = copy.deepcopy(merged)
                return True, None
            if name == "resetData":
                src = (
                    copy.deepcopy(dict(args["values"]))
                    if isinstance(args.get("values"), Mapping)
                    else copy.deepcopy(self._initial_data_model or {})
                )
                paths = args.get("paths")
                if isinstance(paths, list) and paths:
                    src_model = DataModel(src)
                    for raw_p in paths[:64]:
                        if isinstance(raw_p, str) and raw_p:
                            val = copy.deepcopy(src_model.get(raw_p))
                            surface.data_model.set(raw_p, val)
                            self._drafts[raw_p] = val
                else:
                    surface.data_model.set("/", src)
                    self._drafts.clear()
                return True, None
            return False, None

        call_name = fn_call.get("@call")
        if call_name == "batch":
            args = fn_call.get("args") if isinstance(fn_call.get("args"), Mapping) else {}
            calls = args.get("calls") if isinstance(args.get("calls"), list) else []
            changed = False
            open_url: str | None = None
            for sub in calls[:16]:
                if isinstance(sub, Mapping) and sub.get("@call") != "batch":
                    sub_changed, sub_url = _exec_one(sub)
                    changed = changed or sub_changed
                    if sub_url:
                        open_url = sub_url
            return changed, open_url
        return _exec_one(fn_call)

    def _render_node(
        self,
        node: ComponentNode,
        *,
        path: str,
        ancestors: frozenset[str],
        depth: int,
        budget: list[int],
    ) -> Widget:
        if node.component_id in ancestors:
            return Static(
                _plain_text(f"[A2UI cycle detected at {node.component_id}]", style="dim"),
                classes="a2ui-fallback",
            )
        if depth > MAX_SURFACE_DEPTH or budget[0] >= MAX_SURFACE_NODES:
            return Static(
                _plain_text("[A2UI surface truncated: size limit reached]", style="dim"),
                classes="a2ui-fallback",
            )
        budget[0] += 1
        next_anc = ancestors | {node.component_id}
        kind = node.type
        kind_lower = kind.lower()

        if kind_lower in self._custom_renderers and kind_lower not in ("button", "action"):
            try:
                plain_props = {k: _unwrap(v) for k, v in node.props.items()}
                rendered = self._custom_renderers[kind_lower](
                    {"id": node.component_id, "component": kind, **plain_props}
                )
                if isinstance(rendered, Widget):
                    return rendered
                return Static(_plain_text(str(rendered)), classes="a2ui-custom")
            except Exception as exc:
                return Static(
                    _plain_text(f"[custom renderer {kind!r} failed: {type(exc).__name__}: {exc}]", style="dim"),
                    classes="a2ui-fallback a2ui-custom-error",
                )

        if kind == "Show":
            show_child = bool(_unwrap(node.props.get("when")))
            target = node.props.get("child") if show_child else node.props.get("fallback")
            if isinstance(target, ComponentNode):
                return self._render_node(
                    target, path=f"{path}-s", ancestors=next_anc, depth=depth + 1, budget=budget
                )
            return Static("", classes="a2ui-empty")

        if kind == "Card":
            child = node.props.get("child")
            inner = (
                [self._render_node(child, path=f"{path}-c", ancestors=next_anc, depth=depth + 1, budget=budget)]
                if isinstance(child, ComponentNode)
                else []
            )
            return Vertical(*inner, classes="a2ui-card")

        if kind == "Column":
            children = node.props.get("children") or []
            inner = [
                self._render_node(ch, path=f"{path}-{i}", ancestors=next_anc, depth=depth + 1, budget=budget)
                for i, ch in enumerate(children)
                if isinstance(ch, ComponentNode)
            ]
            return Vertical(*inner, classes="a2ui-column")

        if kind == "Row":
            children = node.props.get("children") or []
            inner = [
                self._render_node(ch, path=f"{path}-{i}", ancestors=next_anc, depth=depth + 1, budget=budget)
                for i, ch in enumerate(children)
                if isinstance(ch, ComponentNode)
            ]
            return Horizontal(*inner, classes="a2ui-row")

        if kind == "List":
            direction = str(_unwrap(node.props.get("direction")) or "vertical")
            children = node.props.get("children") or []
            inner = [
                self._render_node(ch, path=f"{path}-{i}", ancestors=next_anc, depth=depth + 1, budget=budget)
                for i, ch in enumerate(children)
                if isinstance(ch, ComponentNode)
            ]
            if direction == "horizontal":
                return Horizontal(*inner, classes="a2ui-row a2ui-list")
            return Vertical(*inner, classes="a2ui-column a2ui-list")

        if kind == "Divider":
            axis = str(_unwrap(node.props.get("axis")) or "horizontal")
            return Rule(orientation="vertical" if axis == "vertical" else "horizontal", classes="a2ui-divider")

        if kind == "Text":
            raw_text = sanitize_terminal(str(_unwrap(node.props.get("text")) or ""))
            variant = str(_unwrap(node.props.get("variant")) or "body")
            is_caption = variant == "caption"
            cls = "a2ui-text a2ui-caption" if is_caption else "a2ui-md"
            if is_caption and not any(tok in raw_text for tok in ("**", "`", "|", "\n", "# ")):
                w: Widget = Static(_plain_text(raw_text, style="dim"), classes=cls)
            else:
                w = Markdown(raw_text, classes=cls)
            self._bound_text_widgets.append((w, node, is_caption))
            return w

        if kind == "Icon":
            name_val = _unwrap(node.props.get("name"))
            if isinstance(name_val, str):
                glyph = _ICON_GLYPHS.get(name_val, f"[{name_val}]")
            else:
                glyph = "◈"
            return Static(_plain_text(glyph), classes="a2ui-icon")

        if kind == "Image":
            url = str(_unwrap(node.props.get("url")) or "")
            desc = str(_unwrap(node.props.get("description")) or url or "Image")
            return Static(
                _plain_text(f"🖼 {desc} ({url})" if url and desc != url else f"🖼 {desc}", style="dim"),
                classes="a2ui-media",
            )

        if kind == "Video":
            url = str(_unwrap(node.props.get("url")) or "")
            return Static(_plain_text(f"🎬 Video: {url}", style="dim"), classes="a2ui-media")

        if kind == "AudioPlayer":
            url = str(_unwrap(node.props.get("url")) or "")
            desc = str(_unwrap(node.props.get("description")) or url or "Audio")
            return Static(
                _plain_text(f"🔊 {desc}" + (f" ({url})" if url and desc != url else ""), style="dim"),
                classes="a2ui-media",
            )

        if kind == "Button":
            child_node = node.props.get("child")
            label = (
                _extract_node_text(child_node if isinstance(child_node, ComponentNode) else None)
                or node.component_id
            )
            variant = str(_unwrap(node.props.get("variant")) or "default")
            action_fn = node.props.get("action")
            raw_action = self._raw_button_action(node)
            open_url = self._extract_open_url(node, raw_action)
            btn_id = _safe_widget_id(f"a2ui-btn-{self._item.id}-{path}")
            # Auto-generated component IDs can be reused for a different
            # button when an extension rebuilds its surface.
            self._track_focus(btn_id, node, json.dumps(raw_action, sort_keys=True))
            self._action_callbacks[btn_id] = (
                node,
                action_fn if callable(action_fn) else None,
                open_url,
                raw_action,
            )
            classes = f"a2ui-button chip-btn a2ui-btn-{variant}"
            btn = Button(
                _plain_text(label),
                id=btn_id,
                classes=classes,
                compact=True,
                disabled=self._item.stale or (not bool(node.is_valid)),
            )
            self._bound_buttons.append((btn, node))
            return btn

        if kind == "TextField":
            label = str(_unwrap(node.props.get("label")) or "")
            placeholder = sanitize_terminal(str(_unwrap(node.props.get("placeholder")) or ""))
            variant = str(_unwrap(node.props.get("variant")) or "shortText")
            binding = node.props.get("value")
            value = _unwrap(binding)
            current = sanitize_terminal(str(value)) if value is not None else ""
            input_id = _safe_widget_id(f"a2ui-in-{self._item.id}-{path}")
            self._track_focus(input_id, node)
            self._input_bindings[input_id] = (binding, variant)
            widgets: list[Widget] = []
            if label:
                widgets.append(Static(_plain_text(label, style="dim"), classes="a2ui-field-label"))
            if variant == "longText":
                widgets.append(TextArea(current, id=input_id, classes="a2ui-textarea"))
            else:
                widgets.append(
                    Input(
                        value=current,
                        placeholder=placeholder,
                        password=(variant == "obscured"),
                        id=input_id,
                        classes="a2ui-input",
                    )
                )
            widgets.append(self._validation_widget(node))
            return Vertical(*widgets, classes="a2ui-field")

        if kind == "CheckBox":
            label = str(_unwrap(node.props.get("label")) or "")
            binding = node.props.get("value")
            checked = bool(_unwrap(binding))
            cb_id = _safe_widget_id(f"a2ui-cb-{self._item.id}-{path}")
            self._track_focus(cb_id, node)
            self._input_bindings[cb_id] = (binding, "checkbox")
            return Vertical(
                Checkbox(_plain_text(label), value=checked, id=cb_id, classes="a2ui-checkbox"),
                self._validation_widget(node),
                classes="a2ui-field",
            )

        if kind == "ChoicePicker":
            label = str(_unwrap(node.props.get("label")) or "")
            variant = str(_unwrap(node.props.get("variant")) or "mutuallyExclusive")
            options = node.props.get("options") or []
            binding = node.props.get("value")
            raw_selected = _unwrap(binding)
            selected = list(raw_selected) if isinstance(raw_selected, list) else []
            widgets = []
            if label:
                widgets.append(Static(_plain_text(label, style="bold"), classes="a2ui-choice-prompt"))
            buttons: list[Widget] = []
            for idx, opt in enumerate(options):
                if not isinstance(opt, dict):
                    continue
                opt_label = str(_unwrap(opt.get("label")) or opt.get("value") or f"Option {idx + 1}")
                opt_val = str(opt.get("value") or opt_label)
                is_sel = opt_val in selected
                mark = "● " if (is_sel and variant == "mutuallyExclusive") else ("✓ " if is_sel else "○ ")
                btn_id = _safe_widget_id(f"a2ui-cp-{self._item.id}-{path}-{idx}")
                self._track_focus(btn_id, node, opt_val)
                self._choice_meta[btn_id] = (binding, variant, opt_val)
                buttons.append(
                    Button(
                        _plain_text(f"{mark}{opt_label}"),
                        id=btn_id,
                        classes="a2ui-button chip-btn" + (" a2ui-selected" if is_sel else ""),
                        compact=True,
                    )
                )
            if buttons:
                widgets.append(HorizontalScroll(*buttons, classes="a2ui-scroll-row"))
            widgets.append(self._validation_widget(node))
            return Vertical(*widgets, classes="a2ui-choice")

        if kind == "Slider":
            label = str(_unwrap(node.props.get("label")) or "")
            min_v = _safe_float(_unwrap(node.props.get("min")), 0.0)
            max_v = max(_safe_float(_unwrap(node.props.get("max")), 100.0), min_v + 1e-9)
            raw_steps = _unwrap(node.props.get("steps"))
            steps_count = _safe_float(raw_steps, 0.0)
            # Per A2UI v1.0 Basic Catalog: `steps` is the number of discrete divisions.
            step_delta = (max_v - min_v) / steps_count if steps_count >= 1.0 else max((max_v - min_v) / 10.0, 0.1)
            binding = node.props.get("value")
            val = _safe_float(_unwrap(binding), min_v)
            ratio = max(0.0, min(1.0, (val - min_v) / (max_v - min_v)))
            width = 16
            filled = round(ratio * width)
            bar = f"[$accent]{'━' * filled}[/][dim]{'─' * (width - filled)}[/dim]"
            val_str = str(int(val)) if val.is_integer() else f"{val:.2f}".rstrip("0").rstrip(".")
            dec_id = _safe_widget_id(f"a2ui-sl-dec-{self._item.id}-{path}")
            inc_id = _safe_widget_id(f"a2ui-sl-inc-{self._item.id}-{path}")
            self._track_focus(dec_id, node, "decrease")
            self._track_focus(inc_id, node, "increase")
            self._slider_meta[dec_id] = (binding, min_v, max_v, -step_delta)
            self._slider_meta[inc_id] = (binding, min_v, max_v, step_delta)
            row = Horizontal(
                Static(f"{bar}  {escape(val_str)}", classes="a2ui-progress"),
                Button(_plain_text("−"), id=dec_id, classes="a2ui-button chip-btn", compact=True),
                Button(_plain_text("+"), id=inc_id, classes="a2ui-button chip-btn", compact=True),
                classes="a2ui-row a2ui-slider",
            )
            widgets = [Static(_plain_text(label), classes="a2ui-field-label")] if label else []
            return Vertical(*widgets, row, self._validation_widget(node), classes="a2ui-field")

        if kind == "DateTimeInput":
            label = str(_unwrap(node.props.get("label")) or "")
            enable_date = bool(_unwrap(node.props.get("enableDate")))
            enable_time = bool(_unwrap(node.props.get("enableTime")))
            placeholder = (
                "YYYY-MM-DDTHH:MM"
                if (enable_date and enable_time)
                else ("HH:MM" if enable_time else "YYYY-MM-DD")
            )
            binding = node.props.get("value")
            value = _unwrap(binding)
            current = sanitize_terminal(str(value)) if value is not None else ""
            input_id = _safe_widget_id(f"a2ui-dt-{self._item.id}-{path}")
            self._track_focus(input_id, node)
            self._input_bindings[input_id] = (binding, "datetime")
            widgets = []
            if label:
                widgets.append(Static(_plain_text(label, style="dim"), classes="a2ui-field-label"))
            widgets.append(Input(value=current, placeholder=placeholder, id=input_id, classes="a2ui-input"))
            widgets.append(self._validation_widget(node))
            return Vertical(*widgets, classes="a2ui-field")

        if kind == "Tabs":
            tabs = node.props.get("tabs") or []
            active_idx = self._tab_state.get(path, 0)
            if active_idx >= len(tabs):
                active_idx = 0
            tab_buttons: list[Widget] = []
            active_child: ComponentNode | None = None
            for idx, tab in enumerate(tabs):
                if not isinstance(tab, dict):
                    continue
                title = str(_unwrap(tab.get("title")) or f"Tab {idx + 1}")
                btn_id = _safe_widget_id(f"a2ui-tab-{self._item.id}-{path}-{idx}")
                tab_child = tab.get("child")
                self._track_focus(btn_id, node, tab_child.component_id if isinstance(tab_child, ComponentNode) else title)
                self._tab_buttons[btn_id] = (path, idx)
                tab_buttons.append(
                    Button(
                        _plain_text(f"▸ {title}" if idx == active_idx else title),
                        id=btn_id,
                        classes="a2ui-button chip-btn" + (" a2ui-selected" if idx == active_idx else ""),
                        compact=True,
                    )
                )
                if idx == active_idx and isinstance(tab.get("child"), ComponentNode):
                    active_child = tab["child"]
            widgets = []
            if tab_buttons:
                widgets.append(HorizontalScroll(*tab_buttons, classes="a2ui-scroll-row a2ui-tabs"))
            if active_child is not None:
                widgets.append(
                    self._render_node(
                        active_child,
                        path=f"{path}-t{active_idx}",
                        ancestors=next_anc,
                        depth=depth + 1,
                        budget=budget,
                    )
                )
            return Vertical(*widgets, classes="a2ui-tabs-container")

        if kind == "Modal":
            trigger_node = node.props.get("trigger")
            content_node = node.props.get("content")
            is_open = self._modal_open.get(path, False)
            trigger_label = (
                _extract_node_text(trigger_node if isinstance(trigger_node, ComponentNode) else None)
                or "Open"
            )
            toggle_id = _safe_widget_id(f"a2ui-modal-{self._item.id}-{path}")
            self._track_focus(toggle_id, node)
            self._modal_buttons[toggle_id] = path
            widgets = [
                Button(
                    _plain_text(f"▾ {trigger_label}" if is_open else f"▸ {trigger_label}"),
                    id=toggle_id,
                    classes="a2ui-button chip-btn",
                    compact=True,
                )
            ]
            if is_open and isinstance(content_node, ComponentNode):
                widgets.append(
                    Vertical(
                        self._render_node(
                            content_node,
                            path=f"{path}-mc",
                            ancestors=next_anc,
                            depth=depth + 1,
                            budget=budget,
                        ),
                        classes="a2ui-card a2ui-modal-inline",
                    )
                )
            return Vertical(*widgets, classes="a2ui-modal")

        if kind == "Metric":
            label = sanitize_terminal(str(_unwrap(node.props.get("label")) or ""))
            val = sanitize_terminal(str(_unwrap(node.props.get("value")) or ""))
            delta = sanitize_terminal(str(_unwrap(node.props.get("delta")) or ""))
            caption = sanitize_terminal(str(_unwrap(node.props.get("caption")) or ""))
            spark_raw = _unwrap(node.props.get("sparkline"))
            spark_txt = ""
            if isinstance(spark_raw, list):
                nums = [float(x) for x in spark_raw if isinstance(x, (int, float))]
                if len(nums) >= 2:
                    lo, hi = min(nums), max(nums)
                    span = (hi - lo) or 1.0
                    bars = "▁▂▃▄▅▆▇█"
                    spark_txt = " " + "".join(
                        bars[min(7, max(0, int((n - lo) / span * 7)))] for n in nums[:24]
                    )
            line = Text()
            line.append(f"{label}: ", style="dim")
            line.append(val, style="bold")
            if delta:
                line.append(f" ({delta})", style="cyan")
            if spark_txt:
                line.append(spark_txt, style="dim")
            if caption:
                line.append(f"\n{caption}", style="dim")
            return Static(line, classes="a2ui-card a2ui-metric")

        if kind == "SegmentedBar":
            title = sanitize_terminal(str(_unwrap(node.props.get("title")) or ""))
            segs = _unwrap(node.props.get("segments"))
            unit = sanitize_terminal(str(_unwrap(node.props.get("unit")) or ""))
            threshold = _unwrap(node.props.get("threshold"))
            thresh_lbl = sanitize_terminal(str(_unwrap(node.props.get("thresholdLabel")) or ""))
            suffix = f" {unit}" if unit else ""
            lines: list[str] = []
            if title:
                lines.append(title)
            if isinstance(segs, list) and segs:
                vals = [
                    (sanitize_terminal(str(s.get("label", ""))), float(s.get("value", 0)))
                    for s in segs
                    if isinstance(s, Mapping) and isinstance(s.get("value"), (int, float))
                ]
                total_v = _safe_float(_unwrap(node.props.get("total")), sum(v for _, v in vals) or 1.0)
                total_v = max(total_v, sum(v for _, v in vals) or 1.0)
                width = 28
                bar = ""
                glyphs = "█▓▒░"
                for idx, (_lbl, v) in enumerate(vals):
                    n = max(1 if v > 0 else 0, round((v / total_v) * width))
                    bar += glyphs[idx % len(glyphs)] * n
                bar = bar[:width].ljust(width, "·")
                t_note = f"  [{thresh_lbl or f'target {threshold}{suffix}'}]" if (thresh_lbl or threshold is not None) else ""
                lines.append(f"[{bar}]{t_note}")
                lines.append(
                    "  ".join(f"{lbl}: {v:g}{suffix} ({(v / total_v) * 100:.1f}%)" for lbl, v in vals)
                )
            return Static(_plain_text("\n".join(lines) or "(empty bar)"), classes="a2ui-card")

        if kind == "Table":
            title = sanitize_terminal(str(_unwrap(node.props.get("title")) or ""))
            cols = _unwrap(node.props.get("columns"))
            rows = _unwrap(node.props.get("rows"))
            rich_tbl = RichTable(title=title or None, expand=True, box=None, padding=(0, 1))
            col_specs: list[tuple[str, str]] = []
            if isinstance(cols, list):
                for c in cols:
                    if isinstance(c, Mapping) and isinstance(c.get("key"), str):
                        lbl = sanitize_terminal(str(c.get("label") or c["key"]))
                        align = str(c.get("align") or ("right" if c.get("format") in ("number", "percent", "currency", "compact") else "left"))
                        rich_tbl.add_column(lbl, justify="right" if align == "right" else "left")
                        col_specs.append((c["key"], str(c.get("format") or "text")))
            if isinstance(rows, list) and col_specs:
                for row in rows[:50]:
                    if isinstance(row, Mapping):
                        cells = []
                        for key, fmt in col_specs:
                            raw_v = row.get(key)
                            if raw_v is None:
                                cells.append("—")
                            elif fmt == "percent" and isinstance(raw_v, (int, float)):
                                cells.append(f"{raw_v:g}%")
                            else:
                                cells.append(sanitize_terminal(str(raw_v)))
                        rich_tbl.add_row(*cells)
            return Static(rich_tbl, classes="a2ui-card")

        if kind == "CodeBlock":
            code = sanitize_terminal(str(_unwrap(node.props.get("code")) or ""))
            lang = sanitize_terminal(str(_unwrap(node.props.get("language")) or "text"))
            fname = sanitize_terminal(str(_unwrap(node.props.get("filename")) or ""))
            syn = Syntax(code, lang or "text", theme="ansi_dark", word_wrap=True)
            if fname:
                return Vertical(Static(_plain_text(fname, style="bold dim")), Static(syn), classes="a2ui-card")
            return Static(syn, classes="a2ui-card")

        if kind == "Chart":
            title = sanitize_terminal(str(_unwrap(node.props.get("title")) or ""))
            chart_type = sanitize_terminal(str(_unwrap(node.props.get("chartType")) or "bar"))
            x_key = str(_unwrap(node.props.get("xKey")) or "x")
            series_raw = _unwrap(node.props.get("series"))
            data_raw = _unwrap(node.props.get("data"))
            first_key = (
                str(series_raw[0].get("key"))
                if isinstance(series_raw, list) and series_raw and isinstance(series_raw[0], Mapping)
                else "value"
            )
            lines = [f"{title} ({chart_type})" if title else f"Chart ({chart_type})"]
            if isinstance(data_raw, list):
                pts = [
                    (sanitize_terminal(str(r.get(x_key, ""))), float(r[first_key]))
                    for r in data_raw[:15]
                    if isinstance(r, Mapping) and isinstance(r.get(first_key), (int, float))
                ]
                hi = max((abs(v) for _, v in pts), default=1.0) or 1.0
                for lbl, v in pts:
                    n = max(1 if v > 0 else 0, round((abs(v) / hi) * 20))
                    lines.append(f"  {lbl:<18.18} {'█' * n} {v:g}")
            return Static(_plain_text("\n".join(lines)), classes="a2ui-card")

        if kind == "GeoMap":
            title = sanitize_terminal(str(_unwrap(node.props.get("title")) or ""))
            scope = sanitize_terminal(str(_unwrap(node.props.get("scope")) or "us-states"))
            data_raw = _unwrap(node.props.get("data"))
            lines = [f"{title} ({scope} map)" if title else f"GeoMap ({scope})"]
            if isinstance(data_raw, list):
                for item in data_raw[:12]:
                    if isinstance(item, Mapping):
                        rid = sanitize_terminal(str(item.get("label") or item.get("id") or ""))
                        detail = sanitize_terminal(str(item.get("detail") or item.get("value") or item.get("category") or ""))
                        lines.append(f"  {rid}: {detail}")
                if len(data_raw) > 12:
                    lines.append(f"  … and {len(data_raw) - 12} more regions (open Ara Web for interactive map)")
            return Static(_plain_text("\n".join(lines)), classes="a2ui-card")

        if kind == "Diagram":
            title = sanitize_terminal(str(_unwrap(node.props.get("title")) or ""))
            src = sanitize_terminal(str(_unwrap(node.props.get("source")) or ""))
            caption = sanitize_terminal(str(_unwrap(node.props.get("caption")) or ""))
            parts: list[Widget] = []
            if title:
                parts.append(Static(_plain_text(title, style="bold")))
            parts.append(Static(Syntax(src, "text", theme="ansi_dark", word_wrap=True)))
            if caption:
                parts.append(Static(_plain_text(caption, style="dim")))
            return Vertical(*parts, classes="a2ui-card")

        return Static(
            Syntax(
                sanitize_terminal(json.dumps(
                    {
                        "id": node.component_id,
                        "component": kind,
                        "props": {k: str(_unwrap(v)) for k, v in node.props.items()},
                    },
                    indent=2,
                    ensure_ascii=False,
                )),
                "json",
                word_wrap=True,
                theme="ansi_dark",
                background_color="default",
            ),
            classes="a2ui-fallback",
        )

    def on_input_changed(self, event: Input.Changed) -> None:
        widget_id = event.input.id
        if widget_id and widget_id in self._input_bindings:
            binding, _variant = self._input_bindings[widget_id]
            if hasattr(binding, "set"):
                self._write_binding(binding, event.value)
                self._refresh_live_bindings_in_place()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        widget_id = event.text_area.id
        if widget_id and widget_id in self._input_bindings:
            binding, _variant = self._input_bindings[widget_id]
            if hasattr(binding, "set"):
                self._write_binding(binding, event.text_area.text)
                self._refresh_live_bindings_in_place()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        widget_id = event.checkbox.id
        if widget_id and widget_id in self._input_bindings:
            binding, _variant = self._input_bindings[widget_id]
            if hasattr(binding, "set"):
                self._write_binding(binding, bool(event.value))
                self._refresh_live_bindings_in_place()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if not btn_id:
            return
        if btn_id.startswith("a2ui-pin-") and self._item.instance_id:
            event.stop()
            self.post_message(A2UIPinRequested(instance_id=self._item.instance_id))
            return
        if btn_id.startswith("a2ui-jump-") and self._item.instance_id:
            event.stop()
            self.post_message(A2UICanvasControlRequested(instance_id=self._item.instance_id, op="jump"))
            return
        if btn_id.startswith("a2ui-up-") and self._item.instance_id:
            event.stop()
            self.post_message(A2UICanvasControlRequested(instance_id=self._item.instance_id, op="move_up"))
            return
        if btn_id.startswith("a2ui-dn-") and self._item.instance_id:
            event.stop()
            self.post_message(A2UICanvasControlRequested(instance_id=self._item.instance_id, op="move_down"))
            return
        if btn_id.startswith("a2ui-rm-") and self._item.instance_id:
            event.stop()
            self.post_message(A2UICanvasControlRequested(instance_id=self._item.instance_id, op="dismiss"))
            return
        if btn_id in self._action_callbacks:
            event.stop()
            if self._item.stale:
                return
            node, action_fn, open_url, raw_action = self._action_callbacks[btn_id]
            if not bool(node.is_valid):
                return
            fn_call = raw_action.get("functionCall")
            if isinstance(fn_call, Mapping) and fn_call.get("@call") in (
                "setData",
                "mergeData",
                "toggleData",
                "resetData",
                "batch",
            ):
                changed, batch_url = self._apply_client_function_call(node, fn_call)
                if changed:
                    await self._rerender()
                if batch_url:
                    try:
                        self.app.open_url(batch_url)
                    except Exception:
                        pass
                return
            if open_url:
                try:
                    self.app.open_url(open_url)
                except Exception:
                    pass
                return
            if callable(action_fn):
                action_fn()
            return
        if btn_id in self._choice_meta:
            event.stop()
            binding, variant, opt_val = self._choice_meta[btn_id]
            if hasattr(binding, "set"):
                cur = list(_unwrap(binding)) if isinstance(_unwrap(binding), list) else []
                if variant == "mutuallyExclusive":
                    next_val = [opt_val]
                else:
                    next_val = [v for v in cur if v != opt_val] if opt_val in cur else [*cur, opt_val]
                self._write_binding(binding, next_val)
                await self._rerender()
            return
        if btn_id in self._slider_meta:
            event.stop()
            binding, min_v, max_v, delta = self._slider_meta[btn_id]
            if hasattr(binding, "set"):
                cur = _safe_float(_unwrap(binding), min_v)
                nxt = max(min_v, min(max_v, cur + delta))
                self._write_binding(binding, int(nxt) if nxt.is_integer() else round(nxt, 6))
                await self._rerender()
            return
        if btn_id in self._tab_buttons:
            event.stop()
            tab_path, tab_idx = self._tab_buttons[btn_id]
            self._tab_state[tab_path] = tab_idx
            await self._rerender()
            return
        if btn_id in self._modal_buttons:
            event.stop()
            modal_path = self._modal_buttons[btn_id]
            self._modal_open[modal_path] = not self._modal_open.get(modal_path, False)
            await self._rerender()
            return
