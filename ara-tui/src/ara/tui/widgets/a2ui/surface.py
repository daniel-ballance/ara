"""Official Google A2UI v1.0 surface container widget for Ara's Textual TUI.

Processes canonical A2UI v1.0 `a2ui_operations` (`createSurface`,
`updateComponents`, `updateDataModel`, `deleteSurface`) using `a2ui-core`'s
`MessageProcessor` + `NodeResolver`, rendering Basic Catalog v1.0 plus Ara's
data-visualization and control components (`Show`, `Metric`, `SegmentedBar`,
`Table`, `CodeBlock`, `Chart`, `GeoMap`, `Diagram`) into Textual widgets with
reactive two-way data binding, `@checks` validation enforcement, cycle/node-budget
guards, and canonical v1.0 `action` dispatch.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from datetime import datetime, UTC
from typing import Any

lazy from a2ui.core.processing import MessageProcessor
lazy from a2ui.core.resolution import ComponentNode, NodeResolver
lazy from a2ui.core.state.data_model import DataModel
from pydantic_core import to_json
from rich.syntax import Syntax
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.events import DescendantBlur
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Markdown, Static, TextArea

from ara.core.a2ui import MAX_SURFACE_DEPTH, MAX_SURFACE_NODES, get_supported_catalogs
from ara.tui.canvas_drafts import CanvasDrafts, pointer_delta
from ara.tui.customizations import PROTECTED_A2UI_KINDS
from ara.tui.models import A2UISurfaceItem
from ara.tui.terminal import sanitize_terminal
from ara.tui.widgets.a2ui.client_actions import CLIENT_ACTION_CALLS, apply_client_function_call
from ara.tui.widgets.a2ui.icons import (
    SAFE_ID_RE,
    extract_node_text,
    plain_text,
    safe_float,
    safe_open_url,
    unwrap_value,
)
from ara.tui.widgets.a2ui.renderers import (
    COMPONENT_RENDERERS,
    RenderContext,
    format_slider_bar,
    render_fallback_component,
)


class A2UIActionTriggered(Message):
    """Posted when the user triggers an A2UI v1.0 component action."""

    def __init__(
        self, *, name: str, surface_id: str, source_component_id: str = "root",
        timestamp: str | None = None, context: dict[str, Any] | None = None,
        user_message: str | None = None, instance_id: str | None = None,
        data_model: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.name = name
        self.surface_id = surface_id
        self.source_component_id = source_component_id
        self.timestamp = timestamp or datetime.now(UTC).isoformat().replace("+00:00", "Z")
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
        custom_specs: Mapping[str, Any] | None = None,
        widget_id: str | None = None,
        canvas_drafts: CanvasDrafts | None = None,
    ) -> None:
        super().__init__(id=widget_id)
        self._item = item
        self._canvas_drafts = canvas_drafts
        self._custom_renderers: dict[str, Callable[[dict[str, Any]], Widget]] = self._filter_custom(
            custom_renderers
        )
        self._custom_specs: dict[str, Any] = dict(custom_specs or {})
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
        self._choice_meta: dict[str, tuple[Any, str, str, list[tuple[Button, str, str]]]] = {}
        self._slider_meta: dict[str, tuple[Any, float, float, float, Static]] = {}
        self._tab_state: dict[str, int] = {}
        self._tab_buttons: dict[str, tuple[str, int]] = {}
        self._modal_open: dict[str, bool] = {}
        self._modal_buttons: dict[str, str] = {}
        self._has_conditional_nodes: bool = False
        self._last_error: str | None = None
        self._sync_processor(reset=True)

    @staticmethod
    def _filter_custom(
        custom_renderers: Mapping[str, Callable[[dict[str, Any]], Widget]] | None,
    ) -> dict[str, Callable[[dict[str, Any]], Widget]]:
        return {
            k.lower(): v
            for k, v in (custom_renderers or {}).items()
            if k.lower() not in PROTECTED_A2UI_KINDS
        }

    @property
    def instance_id(self) -> str | None:
        return self._item.instance_id

    def _schedule_draft(self) -> None:
        if self._canvas_drafts is not None and self.instance_id is not None and not self._item.stale:
            self._canvas_drafts.schedule(self.instance_id)

    @property
    def _effective_surface_id(self) -> str:
        return self._item.surface_id or self._item.id

    def _on_processor_action(self, action: dict[str, Any]) -> None:
        dm: dict[str, Any] | None = None
        if self._processor is not None:
            surf = self._processor.model.get_surface(self._effective_surface_id)
            if surf is not None and isinstance((raw_dm := surf.data_model.get("/")), dict):
                dm = copy.deepcopy(raw_dm)
        self.post_message(
            A2UIActionTriggered(
                name=str(action.get("name") or ""),
                surface_id=str(action.get("surfaceId") or self._effective_surface_id),
                source_component_id=str(action.get("sourceComponentId") or "root"),
                timestamp=str(action.get("timestamp") or "") or None,
                context=dict(action["context"]) if isinstance(action.get("context"), dict) else {},
                user_message=str(action["userMessage"]) if isinstance(action.get("userMessage"), str) else None,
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
            catalogs=get_supported_catalogs(extra_components=self._custom_specs or None),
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
                if self._canvas_drafts is not None and self.instance_id is not None:
                    root = raw_root_dm if isinstance(raw_root_dm, dict) else {}
                    surface.data_model.set("/", self._canvas_drafts.overlay(self.instance_id, root))
                elif self._server_model is not None:
                    self._drafts = {
                        path: value
                        for path, value in self._drafts.items()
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
        custom_specs: Mapping[str, Any] | None = None,
        reset: bool = False,
    ) -> None:
        if item is not None:
            self._item = item
        if custom_renderers is not None:
            self._custom_renderers = self._filter_custom(custom_renderers)
        if custom_specs is not None:
            self._custom_specs = dict(custom_specs)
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
        focus_key = self._focus_keys.get(focused_id) if focused_id else None
        await self.remove_children()
        children = list(self._build_children())
        if children:
            await self.mount(*children)
        if had_focus:
            restored = (
                next((key for key, value in self._focus_keys.items() if value == focus_key), None)
                if focus_key is not None
                else None
            )
            if restored:
                try:
                    widget = self.query_one(f"#{restored}")
                except NoMatches:
                    widget = None
                if widget is not None and not widget.disabled:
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
        widget.update(plain_text("\n".join(f"! {err}" for err in errors), style="red"))

    def _write_binding(self, binding: Any, value: Any) -> None:
        if hasattr(binding, "set") and unwrap_value(binding) != value:
            if self._canvas_drafts is not None and self.instance_id is not None:
                path = "/" + binding.path.lstrip("/")
                self._canvas_drafts.stage(self.instance_id, {path: value})
            else:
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
        self._has_conditional_nodes = False

    def _refresh_live_bindings_in_place(self) -> None:
        """Update bound Text widgets, Button validity, and field errors without tearing down inputs."""
        for widget, node, is_caption in self._bound_text_widgets:
            try:
                raw_text = sanitize_terminal(str(unwrap_value(node.props.get("text")) or ""))
                if isinstance(widget, Static) and not isinstance(widget, Markdown):
                    widget.update(plain_text(raw_text, style="dim" if is_caption else ""))
                elif isinstance(widget, Markdown):
                    self.app.call_later(widget.update, raw_text)
            except Exception:
                pass
        for btn, node in self._bound_buttons:
            try:
                btn.disabled = self._item.stale or (not bool(node.is_valid))
                btn.label = plain_text(extract_node_text(node.props.get("child")) or node.component_id)
            except Exception:
                pass
        for widget, node in self._field_errors:
            self._update_validation(widget, node)

    def _canvas_hint(self) -> str:
        """Active `canvas.toggle` key from the app keymap (falls back when hosted elsewhere)."""
        try:
            hint = getattr(self.app, "key_hint", None)
        except Exception:
            hint = None
        return hint("canvas.toggle", "/canvas") if callable(hint) else "Ctrl+G"

    def _build_children(self) -> list[Widget]:
        self._clear_bindings()
        safe_key = SAFE_ID_RE.sub("-", self._item.instance_id or self._item.id).strip("-") or "sf"

        if self._item.promoted:
            title = self._item.title or self._item.surface_id or self._item.id
            if self._item.placement == "canvas":
                return [
                    Button(
                        plain_text(f"↗ {title} — Live on Canvas ({self._canvas_hint()})"),
                        id=f"a2ui-jump-{safe_key}",
                        classes="a2ui-button chip-btn",
                        compact=True,
                    )
                ]
            return [Static(plain_text(f"{title} · Removed", style="dim"), classes="a2ui-text")]

        widgets: list[Widget] = []
        header_bits: list[Widget] = []
        title_str = self._item.title or (
            (self._item.surface_id or self._item.id) if self._item.placement == "canvas" else ""
        )
        if title_str:
            title_text = plain_text(title_str, style="bold")
            if self._item.stale:
                title_text.append("  [Expired]", style="yellow")
            header_bits.append(Static(title_text, classes="a2ui-title"))

        if self._item.placement == "inline" and self._item.instance_id:
            header_bits.append(
                Button("Pin to Canvas", id=f"a2ui-pin-{safe_key}", classes="a2ui-button chip-btn a2ui-canvas-chrome", compact=True)
            )
        elif self._item.placement == "canvas" and self._item.instance_id:
            header_bits.extend([
                Button("↑", id=f"a2ui-up-{safe_key}", classes="a2ui-button chip-btn a2ui-canvas-chrome", compact=True),
                Button("↓", id=f"a2ui-dn-{safe_key}", classes="a2ui-button chip-btn a2ui-canvas-chrome", compact=True),
                Button("✕", id=f"a2ui-rm-{safe_key}", classes="a2ui-button chip-btn a2ui-canvas-chrome", compact=True),
            ])
        if header_bits:
            widgets.append(Horizontal(*header_bits, classes="a2ui-row"))

        if self._last_error:
            widgets.append(Static(plain_text(f"A2UI surface error: {self._last_error}", style="bold red"), classes="a2ui-fallback a2ui-custom-error"))
        elif self._resolver is not None and self._resolver.root is not None:
            try:
                widgets.append(self._render_node(self._resolver.root, path="root", ancestors=frozenset(), depth=0, budget=[0]))
            except Exception as exc:
                widgets.append(Static(plain_text(f"A2UI render error ({type(exc).__name__}): {exc}", style="bold red"), classes="a2ui-fallback a2ui-custom-error"))
        elif self._item.operations:
            widgets.append(
                Static(
                    Syntax(
                        sanitize_terminal(to_json(self._item.operations, indent=2).decode("utf-8")),
                        "json", theme="ansi_dark", background_color="default",
                    ),
                    classes="a2ui-fallback",
                )
            )

        if self._item.last_interaction:
            lbl = str(self._item.last_interaction.get("label") or self._item.last_interaction.get("actionId") or "")
            st = str(self._item.last_interaction.get("status") or "sent")
            widgets.append(Static(plain_text(f"↳ {'Failed' if st == 'failed' else st}: {lbl}", style="dim"), classes="a2ui-text"))
        return widgets

    def _raw_button_action(self, node: ComponentNode) -> Mapping[str, Any]:
        surface = (
            self._processor.model.get_surface(self._effective_surface_id)
            if self._processor is not None
            else None
        )
        component = surface.components_model.get(node.component_id) if surface else None
        action = component.properties.get("action") if component else None
        return action if isinstance(action, Mapping) else {}

    def _extract_open_url(self, node: ComponentNode, raw_action: Mapping[str, Any]) -> str | None:
        fn_call = raw_action.get("functionCall")
        if isinstance(fn_call, Mapping) and fn_call.get("@call") == "openUrl":
            args = fn_call.get("args")
            if isinstance(args, Mapping) and node.data_context is not None:
                resolved = node.data_context.resolve_dynamic_value(args.get("url"))
                return safe_open_url(resolved)
        return None

    def _apply_client_function_call(
        self, node: ComponentNode, fn_call: Mapping[str, Any]
    ) -> tuple[bool, str | None]:
        if self._processor is None:
            return False, None
        surface = self._processor.model.get_surface(self._effective_surface_id)
        if surface is None:
            return False, None
        before = copy.deepcopy(surface.data_model.get("/")) if self._canvas_drafts is not None else None
        changed, url = apply_client_function_call(
            surface,
            node,
            fn_call,
            drafts=self._drafts,
            initial_data_model=self._initial_data_model,
        )
        if changed and self._canvas_drafts is not None and self.instance_id is not None:
            after = surface.data_model.get("/")
            if isinstance(after, dict):
                patch, deletes = pointer_delta(before if isinstance(before, dict) else {}, after)
                self._canvas_drafts.stage(self.instance_id, patch, deletes)
                self._schedule_draft()
        return changed, url

    async def show_inline_result(self, model: dict[str, Any]) -> None:
        if (
            self._item.placement == "inline" and self._processor is not None
            and (surface := self._processor.model.get_surface(self._effective_surface_id)) is not None
        ):
            self._drafts.clear()
            surface.data_model.set("/", model)
            await self._rerender()

    def _render_node(
        self, node: ComponentNode, *, path: str, ancestors: frozenset[str], depth: int, budget: list[int]
    ) -> Widget:
        if node.component_id in ancestors:
            return Static(plain_text(f"[A2UI cycle detected at {node.component_id}]", style="dim"), classes="a2ui-fallback")
        if depth > MAX_SURFACE_DEPTH or budget[0] >= MAX_SURFACE_NODES:
            return Static(plain_text("[A2UI surface truncated: size limit reached]", style="dim"), classes="a2ui-fallback")
        budget[0] += 1
        next_anc = ancestors | {node.component_id}
        kind = node.type
        kind_lower = kind.lower()

        if kind_lower in self._custom_renderers and kind_lower not in PROTECTED_A2UI_KINDS:
            try:
                plain_props = {k: unwrap_value(v) for k, v in node.props.items()}
                rendered = self._custom_renderers[kind_lower](
                    {"id": node.component_id, "component": kind, **plain_props}
                )
                return rendered if isinstance(rendered, Widget) else Static(plain_text(str(rendered)), classes="a2ui-custom")
            except Exception as exc:
                return Static(
                    plain_text(f"[custom renderer {kind!r} failed: {type(exc).__name__}: {exc}]", style="dim"),
                    classes="a2ui-fallback a2ui-custom-error",
                )

        if (renderer := COMPONENT_RENDERERS.get(kind)) is not None:
            ctx = RenderContext(surface=self, path=path, ancestors=next_anc, depth=depth, budget=budget)
            return renderer(node, ctx)
        return render_fallback_component(node)

    def _on_bound_value(self, widget_id: str | None, value: Any) -> None:
        if widget_id and widget_id in self._input_bindings:
            binding, _variant = self._input_bindings[widget_id]
            if hasattr(binding, "set"):
                self._write_binding(binding, value)
                self._refresh_live_bindings_in_place()

    def on_input_changed(self, event: Input.Changed) -> None:
        self._on_bound_value(event.input.id, event.value)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self._on_bound_value(event.text_area.id, event.text_area.text)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        self._on_bound_value(event.checkbox.id, bool(event.value))
        self._schedule_draft()

    def on_descendant_blur(self, event: DescendantBlur) -> None:
        if isinstance(event.widget, (Input, TextArea)):
            self._schedule_draft()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in self._input_bindings:
            self._schedule_draft()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if not btn_id:
            return
        if self._item.instance_id:
            if btn_id.startswith("a2ui-pin-"):
                event.stop()
                self.post_message(A2UIPinRequested(instance_id=self._item.instance_id))
                return
            for prefix, op in (
                ("a2ui-jump-", "jump"),
                ("a2ui-up-", "move_up"),
                ("a2ui-dn-", "move_down"),
                ("a2ui-rm-", "dismiss"),
            ):
                if btn_id.startswith(prefix):
                    event.stop()
                    self.post_message(A2UICanvasControlRequested(instance_id=self._item.instance_id, op=op))
                    return
        if btn_id in self._action_callbacks:
            event.stop()
            if self._item.stale:
                return
            node, action_fn, open_url, raw_action = self._action_callbacks[btn_id]
            if not bool(node.is_valid):
                return
            fn_call = raw_action.get("functionCall")
            if isinstance(fn_call, Mapping) and fn_call.get("@call") in CLIENT_ACTION_CALLS:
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
            binding, variant, opt_val, group_entries = self._choice_meta[btn_id]
            if hasattr(binding, "set"):
                cur = list(unwrap_value(binding)) if isinstance(unwrap_value(binding), list) else []
                if variant == "mutuallyExclusive":
                    next_val = [opt_val]
                else:
                    next_val = [v for v in cur if v != opt_val] if opt_val in cur else [*cur, opt_val]
                self._write_binding(binding, next_val)
                self._schedule_draft()
                if self._has_conditional_nodes:
                    await self._rerender()
                else:
                    for btn, lbl, val in group_entries:
                        is_sel = val in next_val
                        mark = (
                            "● "
                            if (is_sel and variant == "mutuallyExclusive")
                            else ("✓ " if is_sel else "○ ")
                        )
                        btn.label = plain_text(f"{mark}{lbl}")
                        btn.set_class(is_sel, "a2ui-selected")
                    self._refresh_live_bindings_in_place()
            return
        if btn_id in self._slider_meta:
            event.stop()
            binding, min_v, max_v, delta, bar_widget = self._slider_meta[btn_id]
            if hasattr(binding, "set"):
                cur = safe_float(unwrap_value(binding), min_v)
                nxt = max(min_v, min(max_v, cur + delta))
                self._write_binding(binding, int(nxt) if nxt.is_integer() else round(nxt, 6))
                self._schedule_draft()
                if self._has_conditional_nodes:
                    await self._rerender()
                else:
                    bar_widget.update(format_slider_bar(nxt, min_v, max_v))
                    self._refresh_live_bindings_in_place()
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
