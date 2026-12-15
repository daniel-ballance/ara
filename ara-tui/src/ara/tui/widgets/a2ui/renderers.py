"""Component renderer dispatch table for A2UI v1.0 Basic Catalog + Ara data-viz components."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

lazy from a2ui.core.resolution import ComponentNode
from pydantic_core import to_json
from rich.markup import escape
from rich.syntax import Syntax
from rich.table import Table as RichTable
from rich.text import Text
from textual.containers import Horizontal, HorizontalScroll, Vertical
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Markdown, Rule, Static, TextArea

from ara.tui.terminal import sanitize_terminal
from ara.tui.widgets.a2ui.icons import (
    ICON_GLYPHS,
    extract_node_text,
    plain_text,
    safe_float,
    safe_widget_id,
    unwrap_value,
)

if TYPE_CHECKING:
    from ara.tui.widgets.a2ui.surface import A2UISurfaceBlock


@dataclass(slots=True)
class RenderContext:
    """Traversal state passed to each component renderer."""

    surface: A2UISurfaceBlock
    path: str
    ancestors: frozenset[str]
    depth: int
    budget: list[int]

    def render_child(self, child: ComponentNode, suffix: str) -> Widget:
        return self.surface._render_node(
            child,
            path=f"{self.path}-{suffix}",
            ancestors=self.ancestors,
            depth=self.depth + 1,
            budget=self.budget,
        )

    def render_children(self, children: Any) -> list[Widget]:
        return [
            self.render_child(ch, str(i))
            for i, ch in enumerate(children or ())
            if isinstance(ch, ComponentNode)
        ]


ComponentRenderer = Callable[[ComponentNode, RenderContext], Widget]


def _canonical_json(value: Any) -> str:
    """Deterministic key-sorted JSON string for stable focus keys."""
    def _sort(obj: Any) -> Any:
        if isinstance(obj, Mapping):
            return {str(k): _sort(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
        if isinstance(obj, list):
            return [_sort(x) for x in obj]
        return obj

    return to_json(_sort(value)).decode("utf-8")


def format_slider_bar(val: float, min_v: float, max_v: float, *, width: int = 16) -> str:
    """Format the Rich markup progress bar and numeric value for a Slider widget."""
    ratio = max(0.0, min(1.0, (val - min_v) / (max_v - min_v)))
    filled = round(ratio * width)
    bar = f"[$accent]{'━' * filled}[/][dim]{'─' * (width - filled)}[/dim]"
    val_str = str(int(val)) if val.is_integer() else f"{val:.2f}".rstrip("0").rstrip(".")
    return f"{bar}  {escape(val_str)}"


def _render_show(node: ComponentNode, ctx: RenderContext) -> Widget:
    ctx.surface._has_conditional_nodes = True
    show_child = bool(unwrap_value(node.props.get("when")))
    target = node.props.get("child") if show_child else node.props.get("fallback")
    if isinstance(target, ComponentNode):
        return ctx.render_child(target, "s")
    return Static("", classes="a2ui-empty")


def _render_card(node: ComponentNode, ctx: RenderContext) -> Widget:
    child = node.props.get("child")
    inner = [ctx.render_child(child, "c")] if isinstance(child, ComponentNode) else []
    return Vertical(*inner, classes="a2ui-card")


def _render_column(node: ComponentNode, ctx: RenderContext) -> Widget:
    return Vertical(*ctx.render_children(node.props.get("children")), classes="a2ui-column")


def _render_row(node: ComponentNode, ctx: RenderContext) -> Widget:
    return Horizontal(*ctx.render_children(node.props.get("children")), classes="a2ui-row")


def _render_list(node: ComponentNode, ctx: RenderContext) -> Widget:
    direction = str(unwrap_value(node.props.get("direction")) or "vertical")
    inner = ctx.render_children(node.props.get("children"))
    if direction == "horizontal":
        return Horizontal(*inner, classes="a2ui-row a2ui-list")
    return Vertical(*inner, classes="a2ui-column a2ui-list")


def _render_divider(node: ComponentNode, _ctx: RenderContext) -> Widget:
    axis = str(unwrap_value(node.props.get("axis")) or "horizontal")
    return Rule(orientation="vertical" if axis == "vertical" else "horizontal", classes="a2ui-divider")


def _render_text(node: ComponentNode, ctx: RenderContext) -> Widget:
    raw_text = sanitize_terminal(str(unwrap_value(node.props.get("text")) or ""))
    variant = str(unwrap_value(node.props.get("variant")) or "body")
    is_caption = variant == "caption"
    cls = "a2ui-text a2ui-caption" if is_caption else "a2ui-md"
    if is_caption and not any(tok in raw_text for tok in ("**", "`", "|", "\n", "# ")):
        w: Widget = Static(plain_text(raw_text, style="dim"), classes=cls)
    else:
        w = Markdown(raw_text, classes=cls)
    ctx.surface._bound_text_widgets.append((w, node, is_caption))
    return w


def _render_icon(node: ComponentNode, _ctx: RenderContext) -> Widget:
    name_val = unwrap_value(node.props.get("name"))
    glyph = ICON_GLYPHS.get(name_val, f"[{name_val}]") if isinstance(name_val, str) else "◈"
    return Static(plain_text(glyph), classes="a2ui-icon")


def _render_image(node: ComponentNode, _ctx: RenderContext) -> Widget:
    url = str(unwrap_value(node.props.get("url")) or "")
    desc = str(unwrap_value(node.props.get("description")) or url or "Image")
    return Static(
        plain_text(f"🖼 {desc} ({url})" if url and desc != url else f"🖼 {desc}", style="dim"),
        classes="a2ui-media",
    )


def _render_video(node: ComponentNode, _ctx: RenderContext) -> Widget:
    url = str(unwrap_value(node.props.get("url")) or "")
    return Static(plain_text(f"🎬 Video: {url}", style="dim"), classes="a2ui-media")


def _render_audio_player(node: ComponentNode, _ctx: RenderContext) -> Widget:
    url = str(unwrap_value(node.props.get("url")) or "")
    desc = str(unwrap_value(node.props.get("description")) or url or "Audio")
    return Static(
        plain_text(f"🔊 {desc}" + (f" ({url})" if url and desc != url else ""), style="dim"),
        classes="a2ui-media",
    )


def _render_button(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    child_node = node.props.get("child")
    label = (
        extract_node_text(child_node if isinstance(child_node, ComponentNode) else None)
        or node.component_id
    )
    variant = str(unwrap_value(node.props.get("variant")) or "default")
    action_fn = node.props.get("action")
    raw_action = surf._raw_button_action(node)
    open_url = surf._extract_open_url(node, raw_action)
    btn_id = safe_widget_id(f"a2ui-btn-{surf._item.id}-{ctx.path}")
    # Auto-generated component IDs can be reused for a different button when an extension rebuilds its surface.
    surf._track_focus(btn_id, node, _canonical_json(raw_action))
    surf._action_callbacks[btn_id] = (
        node,
        action_fn if callable(action_fn) else None,
        open_url,
        raw_action,
    )
    btn = Button(
        plain_text(label),
        id=btn_id,
        classes=f"a2ui-button chip-btn a2ui-btn-{variant}",
        compact=True,
        disabled=surf._item.stale or (not bool(node.is_valid)),
    )
    surf._bound_buttons.append((btn, node))
    return btn


def _render_text_field(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    label = str(unwrap_value(node.props.get("label")) or "")
    placeholder = sanitize_terminal(str(unwrap_value(node.props.get("placeholder")) or ""))
    variant = str(unwrap_value(node.props.get("variant")) or "shortText")
    binding = node.props.get("value")
    value = unwrap_value(binding)
    current = sanitize_terminal(str(value)) if value is not None else ""
    input_id = safe_widget_id(f"a2ui-in-{surf._item.id}-{ctx.path}")
    surf._track_focus(input_id, node)
    surf._input_bindings[input_id] = (binding, variant)
    widgets: list[Widget] = []
    if label:
        widgets.append(Static(plain_text(label, style="dim"), classes="a2ui-field-label"))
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
    widgets.append(surf._validation_widget(node))
    return Vertical(*widgets, classes="a2ui-field")


def _render_checkbox(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    label = str(unwrap_value(node.props.get("label")) or "")
    binding = node.props.get("value")
    checked = bool(unwrap_value(binding))
    cb_id = safe_widget_id(f"a2ui-cb-{surf._item.id}-{ctx.path}")
    surf._track_focus(cb_id, node)
    surf._input_bindings[cb_id] = (binding, "checkbox")
    return Vertical(
        Checkbox(plain_text(label), value=checked, id=cb_id, classes="a2ui-checkbox"),
        surf._validation_widget(node),
        classes="a2ui-field",
    )


def _render_choice_picker(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    label = str(unwrap_value(node.props.get("label")) or "")
    variant = str(unwrap_value(node.props.get("variant")) or "mutuallyExclusive")
    options = node.props.get("options") or []
    binding = node.props.get("value")
    raw_selected = unwrap_value(binding)
    selected = list(raw_selected) if isinstance(raw_selected, list) else []
    widgets: list[Widget] = []
    if label:
        widgets.append(Static(plain_text(label, style="bold"), classes="a2ui-choice-prompt"))
    buttons: list[Widget] = []
    group_entries: list[tuple[Button, str, str]] = []
    for idx, opt in enumerate(options):
        if not isinstance(opt, dict):
            continue
        opt_label = str(unwrap_value(opt.get("label")) or opt.get("value") or f"Option {idx + 1}")
        opt_val = str(opt.get("value") or opt_label)
        is_sel = opt_val in selected
        mark = "● " if (is_sel and variant == "mutuallyExclusive") else ("✓ " if is_sel else "○ ")
        btn_id = safe_widget_id(f"a2ui-cp-{surf._item.id}-{ctx.path}-{idx}")
        surf._track_focus(btn_id, node, opt_val)
        btn = Button(
            plain_text(f"{mark}{opt_label}"),
            id=btn_id,
            classes="a2ui-button chip-btn" + (" a2ui-selected" if is_sel else ""),
            compact=True,
        )
        group_entries.append((btn, opt_label, opt_val))
        surf._choice_meta[btn_id] = (binding, variant, opt_val, group_entries)
        buttons.append(btn)
    if buttons:
        widgets.append(HorizontalScroll(*buttons, classes="a2ui-scroll-row"))
    widgets.append(surf._validation_widget(node))
    return Vertical(*widgets, classes="a2ui-choice")


def _render_slider(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    label = str(unwrap_value(node.props.get("label")) or "")
    min_v = safe_float(unwrap_value(node.props.get("min")), 0.0)
    max_v = max(safe_float(unwrap_value(node.props.get("max")), 100.0), min_v + 1e-9)
    steps_count = safe_float(unwrap_value(node.props.get("steps")), 0.0)
    # Per A2UI v1.0 Basic Catalog: `steps` is the number of discrete divisions.
    step_delta = (max_v - min_v) / steps_count if steps_count >= 1.0 else max((max_v - min_v) / 10.0, 0.1)
    binding = node.props.get("value")
    val = safe_float(unwrap_value(binding), min_v)
    dec_id = safe_widget_id(f"a2ui-sl-dec-{surf._item.id}-{ctx.path}")
    inc_id = safe_widget_id(f"a2ui-sl-inc-{surf._item.id}-{ctx.path}")
    surf._track_focus(dec_id, node, "decrease")
    surf._track_focus(inc_id, node, "increase")
    bar_widget = Static(format_slider_bar(val, min_v, max_v), classes="a2ui-progress")
    surf._slider_meta[dec_id] = (binding, min_v, max_v, -step_delta, bar_widget)
    surf._slider_meta[inc_id] = (binding, min_v, max_v, step_delta, bar_widget)
    row = Horizontal(
        bar_widget,
        Button(plain_text("−"), id=dec_id, classes="a2ui-button chip-btn", compact=True),
        Button(plain_text("+"), id=inc_id, classes="a2ui-button chip-btn", compact=True),
        classes="a2ui-row a2ui-slider",
    )
    widgets = [Static(plain_text(label), classes="a2ui-field-label")] if label else []
    return Vertical(*widgets, row, surf._validation_widget(node), classes="a2ui-field")


def _render_datetime_input(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    label = str(unwrap_value(node.props.get("label")) or "")
    enable_date = bool(unwrap_value(node.props.get("enableDate")))
    enable_time = bool(unwrap_value(node.props.get("enableTime")))
    placeholder = (
        "YYYY-MM-DDTHH:MM"
        if (enable_date and enable_time)
        else ("HH:MM" if enable_time else "YYYY-MM-DD")
    )
    binding = node.props.get("value")
    value = unwrap_value(binding)
    current = sanitize_terminal(str(value)) if value is not None else ""
    input_id = safe_widget_id(f"a2ui-dt-{surf._item.id}-{ctx.path}")
    surf._track_focus(input_id, node)
    surf._input_bindings[input_id] = (binding, "datetime")
    widgets: list[Widget] = []
    if label:
        widgets.append(Static(plain_text(label, style="dim"), classes="a2ui-field-label"))
    widgets.append(Input(value=current, placeholder=placeholder, id=input_id, classes="a2ui-input"))
    widgets.append(surf._validation_widget(node))
    return Vertical(*widgets, classes="a2ui-field")


def _render_tabs(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    tabs = node.props.get("tabs") or []
    active_idx = surf._tab_state.get(ctx.path, 0)
    if active_idx >= len(tabs):
        active_idx = 0
    tab_buttons: list[Widget] = []
    active_child: ComponentNode | None = None
    for idx, tab in enumerate(tabs):
        if not isinstance(tab, dict):
            continue
        title = str(unwrap_value(tab.get("title")) or f"Tab {idx + 1}")
        btn_id = safe_widget_id(f"a2ui-tab-{surf._item.id}-{ctx.path}-{idx}")
        tab_child = tab.get("child")
        surf._track_focus(btn_id, node, tab_child.component_id if isinstance(tab_child, ComponentNode) else title)
        surf._tab_buttons[btn_id] = (ctx.path, idx)
        tab_buttons.append(
            Button(
                plain_text(f"▸ {title}" if idx == active_idx else title),
                id=btn_id,
                classes="a2ui-button chip-btn" + (" a2ui-selected" if idx == active_idx else ""),
                compact=True,
            )
        )
        if idx == active_idx and isinstance(tab_child, ComponentNode):
            active_child = tab_child
    widgets: list[Widget] = []
    if tab_buttons:
        widgets.append(HorizontalScroll(*tab_buttons, classes="a2ui-scroll-row a2ui-tabs"))
    if active_child is not None:
        widgets.append(ctx.render_child(active_child, f"t{active_idx}"))
    return Vertical(*widgets, classes="a2ui-tabs-container")


def _render_modal(node: ComponentNode, ctx: RenderContext) -> Widget:
    surf = ctx.surface
    trigger_node = node.props.get("trigger")
    content_node = node.props.get("content")
    is_open = surf._modal_open.get(ctx.path, False)
    trigger_label = (
        extract_node_text(trigger_node if isinstance(trigger_node, ComponentNode) else None)
        or "Open"
    )
    toggle_id = safe_widget_id(f"a2ui-modal-{surf._item.id}-{ctx.path}")
    surf._track_focus(toggle_id, node)
    surf._modal_buttons[toggle_id] = ctx.path
    widgets: list[Widget] = [
        Button(
            plain_text(f"▾ {trigger_label}" if is_open else f"▸ {trigger_label}"),
            id=toggle_id,
            classes="a2ui-button chip-btn",
            compact=True,
        )
    ]
    if is_open and isinstance(content_node, ComponentNode):
        widgets.append(
            Vertical(
                ctx.render_child(content_node, "mc"),
                classes="a2ui-card a2ui-modal-inline",
            )
        )
    return Vertical(*widgets, classes="a2ui-modal")


def _render_metric(node: ComponentNode, _ctx: RenderContext) -> Widget:
    label = sanitize_terminal(str(unwrap_value(node.props.get("label")) or ""))
    val = sanitize_terminal(str(unwrap_value(node.props.get("value")) or ""))
    delta = sanitize_terminal(str(unwrap_value(node.props.get("delta")) or ""))
    caption = sanitize_terminal(str(unwrap_value(node.props.get("caption")) or ""))
    spark_raw = unwrap_value(node.props.get("sparkline"))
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


def _render_segmented_bar(node: ComponentNode, _ctx: RenderContext) -> Widget:
    title = sanitize_terminal(str(unwrap_value(node.props.get("title")) or ""))
    segs = unwrap_value(node.props.get("segments"))
    unit = sanitize_terminal(str(unwrap_value(node.props.get("unit")) or ""))
    threshold = unwrap_value(node.props.get("threshold"))
    thresh_lbl = sanitize_terminal(str(unwrap_value(node.props.get("thresholdLabel")) or ""))
    suffix = f" {unit}" if unit else ""
    lines: list[str] = [title] if title else []
    if isinstance(segs, list) and segs:
        vals = [
            (sanitize_terminal(str(s.get("label", ""))), float(s.get("value", 0)))
            for s in segs
            if isinstance(s, Mapping) and isinstance(s.get("value"), (int, float))
        ]
        total_v = safe_float(unwrap_value(node.props.get("total")), sum(v for _, v in vals) or 1.0)
        total_v = max(total_v, sum(v for _, v in vals) or 1.0)
        width = 28
        glyphs = "█▓▒░"
        bar = "".join(
            glyphs[idx % len(glyphs)] * max(1 if v > 0 else 0, round((v / total_v) * width))
            for idx, (_lbl, v) in enumerate(vals)
        )[:width].ljust(width, "·")
        t_note = (
            f"  [{thresh_lbl or f'target {threshold}{suffix}'}]"
            if (thresh_lbl or threshold is not None)
            else ""
        )
        lines.append(f"[{bar}]{t_note}")
        lines.append(
            "  ".join(f"{lbl}: {v:g}{suffix} ({(v / total_v) * 100:.1f}%)" for lbl, v in vals)
        )
    return Static(plain_text("\n".join(lines) or "(empty bar)"), classes="a2ui-card")


def _render_table(node: ComponentNode, _ctx: RenderContext) -> Widget:
    title = sanitize_terminal(str(unwrap_value(node.props.get("title")) or ""))
    cols = unwrap_value(node.props.get("columns"))
    rows = unwrap_value(node.props.get("rows"))
    rich_tbl = RichTable(title=title or None, expand=True, box=None, padding=(0, 1))
    col_specs: list[tuple[str, str]] = []
    if isinstance(cols, list):
        for c in cols:
            if isinstance(c, Mapping) and isinstance(c.get("key"), str):
                lbl = sanitize_terminal(str(c.get("label") or c["key"]))
                align = str(
                    c.get("align")
                    or ("right" if c.get("format") in ("number", "percent", "currency", "compact") else "left")
                )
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


def _render_code_block(node: ComponentNode, _ctx: RenderContext) -> Widget:
    code = sanitize_terminal(str(unwrap_value(node.props.get("code")) or ""))
    lang = sanitize_terminal(str(unwrap_value(node.props.get("language")) or "text"))
    fname = sanitize_terminal(str(unwrap_value(node.props.get("filename")) or ""))
    syn = Syntax(code, lang or "text", theme="ansi_dark", word_wrap=True)
    if fname:
        return Vertical(Static(plain_text(fname, style="bold dim")), Static(syn), classes="a2ui-card")
    return Static(syn, classes="a2ui-card")


def _render_chart(node: ComponentNode, _ctx: RenderContext) -> Widget:
    title = sanitize_terminal(str(unwrap_value(node.props.get("title")) or ""))
    chart_type = sanitize_terminal(str(unwrap_value(node.props.get("chartType")) or "bar"))
    x_key = str(unwrap_value(node.props.get("xKey")) or "x")
    series_raw = unwrap_value(node.props.get("series"))
    data_raw = unwrap_value(node.props.get("data"))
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
    return Static(plain_text("\n".join(lines)), classes="a2ui-card")


def _render_geomap(node: ComponentNode, _ctx: RenderContext) -> Widget:
    title = sanitize_terminal(str(unwrap_value(node.props.get("title")) or ""))
    scope = sanitize_terminal(str(unwrap_value(node.props.get("scope")) or "us-states"))
    data_raw = unwrap_value(node.props.get("data"))
    lines = [f"{title} ({scope} map)" if title else f"GeoMap ({scope})"]
    if isinstance(data_raw, list):
        for item in data_raw[:12]:
            if isinstance(item, Mapping):
                rid = sanitize_terminal(str(item.get("label") or item.get("id") or ""))
                detail = sanitize_terminal(
                    str(item.get("detail") or item.get("value") or item.get("category") or "")
                )
                lines.append(f"  {rid}: {detail}")
        if len(data_raw) > 12:
            lines.append(f"  … and {len(data_raw) - 12} more regions (open Ara Web for interactive map)")
    return Static(plain_text("\n".join(lines)), classes="a2ui-card")


def _render_diagram(node: ComponentNode, _ctx: RenderContext) -> Widget:
    title = sanitize_terminal(str(unwrap_value(node.props.get("title")) or ""))
    src = sanitize_terminal(str(unwrap_value(node.props.get("source")) or ""))
    caption = sanitize_terminal(str(unwrap_value(node.props.get("caption")) or ""))
    parts: list[Widget] = []
    if title:
        parts.append(Static(plain_text(title, style="bold")))
    parts.append(Static(Syntax(src, "text", theme="ansi_dark", word_wrap=True)))
    if caption:
        parts.append(Static(plain_text(caption, style="dim")))
    return Vertical(*parts, classes="a2ui-card")


def render_fallback_component(node: ComponentNode) -> Widget:
    payload = {
        "id": node.component_id,
        "component": node.type,
        "props": {k: str(unwrap_value(v)) for k, v in node.props.items()},
    }
    return Static(
        Syntax(
            sanitize_terminal(to_json(payload, indent=2).decode("utf-8")),
            "json",
            word_wrap=True,
            theme="ansi_dark",
            background_color="default",
        ),
        classes="a2ui-fallback",
    )


COMPONENT_RENDERERS: dict[str, ComponentRenderer] = {
    "Show": _render_show,
    "Card": _render_card,
    "Column": _render_column,
    "Row": _render_row,
    "List": _render_list,
    "Divider": _render_divider,
    "Text": _render_text,
    "Icon": _render_icon,
    "Image": _render_image,
    "Video": _render_video,
    "AudioPlayer": _render_audio_player,
    "Button": _render_button,
    "TextField": _render_text_field,
    "CheckBox": _render_checkbox,
    "ChoicePicker": _render_choice_picker,
    "Slider": _render_slider,
    "DateTimeInput": _render_datetime_input,
    "Tabs": _render_tabs,
    "Modal": _render_modal,
    "Metric": _render_metric,
    "SegmentedBar": _render_segmented_bar,
    "Table": _render_table,
    "CodeBlock": _render_code_block,
    "Chart": _render_chart,
    "GeoMap": _render_geomap,
    "Diagram": _render_diagram,
}
