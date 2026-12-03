"""Declarative A2UI surface renderer for Ara's Textual TUI.

Maps JSON A2UI payloads carried inside AG-UI `ACTIVITY_SNAPSHOT` / `ACTIVITY_DELTA`
(`activity_type="a2ui"`) directly onto quiet, aligned Textual widgets with
1-row borderless action chips and a safe JSON fallback for unknown types.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from rich.markup import escape
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Markdown, Static

from ara.tui.models import A2UISurfaceItem


class A2UIActionTriggered(Message):
    """Posted when the user interacts with a declarative A2UI button or choice."""

    def __init__(
        self,
        *,
        surface_id: str,
        action_id: str,
        label: str,
        payload: dict[str, Any] | None = None,
        instance_id: str | None = None,
    ) -> None:
        super().__init__()
        self.surface_id = surface_id
        self.action_id = action_id
        self.label = label
        self.payload = payload or {}
        self.instance_id = instance_id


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
    """Container widget that renders an `A2UISurfaceItem` into quiet Textual widgets."""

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
        self._action_meta: dict[str, tuple[str, str, dict[str, Any]]] = {}

    def compose(self) -> ComposeResult:
        yield from self._build_children()

    async def refresh_from_item(
        self,
        item: A2UISurfaceItem | None = None,
        *,
        custom_renderers: Mapping[str, Callable[[dict[str, Any]], Widget]] | None = None,
    ) -> None:
        if item is not None:
            self._item = item
        if custom_renderers is not None:
            self._custom_renderers = {
                k.lower(): v
                for k, v in custom_renderers.items()
                if k.lower() not in ("button", "action")
            }
        had_focus = False
        try:
            focused = self.app.focused
            if focused is not None and (focused is self or self in focused.ancestors):
                had_focus = True
        except Exception:
            had_focus = False
        await self.remove_children()
        self._action_meta.clear()
        children = list(self._build_children())
        if children:
            await self.mount(*children)
        if had_focus:
            btns = list(self.query(Button))
            if btns:
                btns[0].focus()

    def _build_children(self) -> list[Widget]:
        widgets: list[Widget] = []
        safe_key = (self._item.instance_id or self._item.id).replace(":", "-")

        # Promoted inline cards collapse into a compact 1-line pill in the transcript.
        if self._item.promoted:
            title = self._item.title or self._item.surface_id or self._item.id
            if self._item.placement == "canvas":
                btn = Button(
                    f"↗ {title} — Live on Canvas (Ctrl+G)",
                    id=f"a2ui-jump-{safe_key}",
                    classes="a2ui-button chip-btn",
                    compact=True,
                )
                return [btn]
            return [Static(Text(f"{title} · Removed from Canvas", style="dim"), classes="a2ui-text")]

        header_bits: list[Widget] = []
        title_str = self._item.title or (
            (self._item.surface_id or self._item.id) if self._item.placement == "canvas" else ""
        )
        if title_str:
            title_text = Text(title_str, style="bold")
            if self._item.stale:
                title_text.append("  [Expired]", style="yellow")
            header_bits.append(Static(title_text, classes="a2ui-title"))

        if self._item.placement == "inline" and self._item.instance_id:
            header_bits.append(
                Button(
                    "Pin to Canvas",
                    id=f"a2ui-pin-{safe_key}",
                    classes="a2ui-button chip-btn",
                    compact=True,
                )
            )
        elif self._item.placement == "canvas" and self._item.instance_id:
            header_bits.extend(
                [
                    Button("↑", id=f"a2ui-up-{safe_key}", classes="a2ui-button chip-btn", compact=True),
                    Button("↓", id=f"a2ui-dn-{safe_key}", classes="a2ui-button chip-btn", compact=True),
                    Button("✕", id=f"a2ui-rm-{safe_key}", classes="a2ui-button chip-btn", compact=True),
                ]
            )
        if header_bits:
            widgets.append(Horizontal(*header_bits, classes="a2ui-row"))

        if self._item.components:
            for idx, comp in enumerate(self._item.components):
                widgets.append(self._render_component(comp, path=str(idx)))
        elif self._item.raw:
            widgets.append(
                Static(
                    Syntax(
                        json.dumps(self._item.raw, indent=2, ensure_ascii=False),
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
            widgets.append(Static(Text(f"↳ {st}: {lbl}", style="dim"), classes="a2ui-text"))
        return widgets

    def _render_component(self, comp: dict[str, Any], *, path: str) -> Widget:
        kind = str(comp.get("type") or comp.get("component") or "").lower()

        if kind in self._custom_renderers and kind not in ("button", "action"):
            try:
                rendered = self._custom_renderers[kind](comp)
                if isinstance(rendered, Widget):
                    return rendered
                return Static(str(rendered), classes="a2ui-custom")
            except Exception as exc:
                return Static(
                    Text(f"[custom renderer {kind!r} failed: {type(exc).__name__}: {exc}]", style="dim"),
                    classes="a2ui-fallback a2ui-custom-error",
                )

        if kind in ("heading", "title"):
            text = str(comp.get("text") or comp.get("label") or "")
            return Static(Text(text, style="bold"), classes="a2ui-heading")

        if kind == "progress":
            label = str(comp.get("label") or "")
            value = float(comp.get("value") or 0)
            total = max(float(comp.get("total") or 100), 1e-9)
            ratio = max(0.0, min(1.0, value / total))
            width = int(comp.get("width") or 18)
            filled = round(ratio * width)
            empty = width - filled
            pct = round(ratio * 100)
            bar_color = "$success" if ratio >= 1.0 else "$accent"
            count_str = (
                f"{int(value)}/{int(total)}"
                if value.is_integer() and total.is_integer()
                else f"{pct}%"
            )
            prefix = f"[dim]{escape(label)}[/dim]  " if label else ""
            return Static(
                f"{prefix}[{bar_color}]{'━' * filled}[/][dim]{'─' * empty}  {count_str}[/dim]",
                classes="a2ui-progress",
            )

        if kind == "checklist":
            items = comp.get("items") or []
            lines: list[str] = []
            for entry in items:
                if isinstance(entry, dict):
                    done = bool(entry.get("done") or entry.get("checked"))
                    status = str(entry.get("status") or "").lower()
                    lbl = escape(str(entry.get("label") or entry.get("text") or ""))
                    if status == "error":
                        lines.append(f"[$error]✗[/] {lbl}")
                    elif done or status == "done":
                        lines.append(f"[$success]✓[/] {lbl}")
                    elif status == "running":
                        lines.append(f"[$accent]⋯[/] {lbl}")
                    else:
                        lines.append(f"[dim]○ {lbl}[/dim]")
                else:
                    lines.append(f"[dim]○ {escape(str(entry))}[/dim]")
            return Static("\n".join(lines), classes="a2ui-checklist")

        if kind in ("markdown", "md"):
            return Markdown(str(comp.get("text") or comp.get("content") or ""), classes="a2ui-md")

        if kind in ("text", "paragraph"):
            return Static(Text(str(comp.get("text") or comp.get("content") or "")), classes="a2ui-text")

        if kind in ("callout", "badge", "banner"):
            level = str(comp.get("level") or "info").lower()
            text = str(comp.get("text") or comp.get("message") or "")
            return Static(Text(text), classes=f"a2ui-callout a2ui-callout-{level}")

        if kind == "key_value":
            items = comp.get("items") or comp.get("entries") or {}
            table = Table(show_header=False, box=None, padding=(0, 2, 0, 0), pad_edge=False)
            table.add_column("Key", style="dim", no_wrap=True)
            table.add_column("Value")
            if isinstance(items, dict):
                for k, v in items.items():
                    table.add_row(str(k), str(v))
            elif isinstance(items, list):
                for entry in items:
                    if isinstance(entry, dict):
                        table.add_row(str(entry.get("key", "")), str(entry.get("value", "")))
            return Static(table, classes="a2ui-kv")

        if kind == "table":
            columns = comp.get("columns") or []
            rows = comp.get("rows") or []
            table = Table(box=None, padding=(0, 2, 0, 0), pad_edge=False)
            for col in columns:
                table.add_column(str(col), style="dim")
            for row in rows:
                if isinstance(row, list):
                    table.add_row(*(str(cell) for cell in row))
                elif isinstance(row, dict) and columns:
                    table.add_row(*(str(row.get(str(col), "")) for col in columns))
            return Static(table, classes="a2ui-table")

        if kind in ("button", "action"):
            label = str(comp.get("label") or comp.get("text") or "Run")
            action_id = str(
                comp.get("actionId") or comp.get("action_id") or comp.get("action") or f"action-{path}"
            )
            payload = comp.get("payload") if isinstance(comp.get("payload"), dict) else {}
            btn_id = f"a2ui-btn-{self._item.id}-{path}".replace(":", "-")
            self._action_meta[btn_id] = (action_id, label, payload)
            return Button(label, id=btn_id, classes="a2ui-button chip-btn", compact=True)

        if kind == "choice":
            prompt = comp.get("prompt") or comp.get("label")
            options = comp.get("options") or []
            choice_action_id = comp.get("actionId") or comp.get("action_id")
            children: list[Widget] = []
            if prompt:
                children.append(Static(Text(str(prompt), style="bold"), classes="a2ui-choice-prompt"))
            buttons: list[Widget] = []
            for i, opt in enumerate(options):
                if isinstance(opt, dict):
                    label = str(opt.get("label") or opt.get("value") or f"Option {i + 1}")
                    action_id = str(
                        choice_action_id or opt.get("actionId") or opt.get("action_id") or opt.get("value") or label
                    )
                    payload = dict(opt)
                else:
                    label = str(opt)
                    action_id = str(choice_action_id or label)
                    payload = {"value": label}
                btn_id = f"a2ui-choice-{self._item.id}-{path}-{i}".replace(":", "-")
                self._action_meta[btn_id] = (action_id, label, payload)
                buttons.append(Button(label, id=btn_id, classes="a2ui-button chip-btn", compact=True))
            if buttons:
                children.append(Horizontal(*buttons, classes="a2ui-row"))
            return Vertical(*children, classes="a2ui-choice")

        if kind in ("card", "column"):
            nested = comp.get("children") or comp.get("components") or []
            inner: list[Widget] = []
            if comp.get("title"):
                inner.append(Static(Text(str(comp["title"]), style="bold"), classes="a2ui-heading"))
            for i, child in enumerate(nested):
                if isinstance(child, dict):
                    inner.append(self._render_component(child, path=f"{path}-{i}"))
            return Vertical(*inner, classes=f"a2ui-{kind}")

        if kind == "row":
            nested = comp.get("children") or comp.get("components") or []
            inner = [
                self._render_component(child, path=f"{path}-{i}")
                for i, child in enumerate(nested)
                if isinstance(child, dict)
            ]
            return Horizontal(*inner, classes="a2ui-row")

        return Static(
            Syntax(
                json.dumps(comp, indent=2, ensure_ascii=False),
                "json",
                word_wrap=True,
                theme="ansi_dark",
                background_color="default",
            ),
            classes="a2ui-fallback",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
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
        if btn_id and btn_id in self._action_meta:
            if self._item.stale:
                event.stop()
                return
            action_id, label, payload = self._action_meta[btn_id]
            event.stop()
            self.post_message(
                A2UIActionTriggered(
                    surface_id=self._item.surface_id or self._item.id,
                    action_id=action_id,
                    label=label,
                    payload=payload,
                    instance_id=self._item.instance_id,
                )
            )
