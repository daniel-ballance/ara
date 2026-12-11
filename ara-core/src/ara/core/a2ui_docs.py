"""Static progressive-discovery documentation table for Ara's A2UI v1.0 catalogs.

Pure data (no `a2ui` imports): one `_ComponentDoc` per Basic or Extended component,
consumed by `ara.core.a2ui_catalog.search_ui_components()` / `describe_ui_components()`
which derive exact prop schemas from the live `Catalog` at lookup time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

ComponentFidelity = Literal["full", "degraded"]
UIComponentCategory = Literal[
    "layout",
    "content",
    "inputs",
    "data",
    "charts",
    "geo",
    "diagrams",
]


@dataclass(frozen=True, slots=True)
class _ComponentDoc:
    name: str
    category: UIComponentCategory
    catalog: Literal["basic", "ara"]
    summary: str
    keywords: tuple[str, ...]
    notes: str = ""
    example: dict[str, Any] | None = None


_COMPONENT_DOCS: tuple[_ComponentDoc, ...] = (
    # --- Extended Data Primitives ---
    _ComponentDoc(
        name="Metric",
        category="data",
        catalog="ara",
        summary="KPI stat tile with large tabular value, optional delta pill, caption, tone, and inline sparkline.",
        keywords=("kpi", "stat", "number", "counter", "score", "delta", "sparkline", "summary"),
        notes=(
            "Great in a Row of 2-4 Metrics at the top of a Canvas dashboard or inside a Show-gated quiz result panel. "
            "`label`, `value`, `delta`, `caption`, and `sparkline` accept `{'@path': '/...'}` bindings so `handler_code` can update them live."
        ),
        example={
            "id": "m_ev",
            "component": "Metric",
            "label": "Electoral Votes",
            "value": "312",
            "delta": "+42 over 270",
            "tone": "positive",
            "sparkline": [270, 286, 295, 312],
        },
    ),
    _ComponentDoc(
        name="SegmentedBar",
        category="data",
        catalog="ara",
        summary="Horizontal proportional stacked bar with optional threshold/target marker (e.g. 270 to win, budgets, quotas).",
        keywords=("progress", "stacked", "proportion", "split", "threshold", "270", "election", "budget", "quota", "breakdown"),
        notes=(
            "`segments` accepts a list of `{label, value, color?, tone?}` or `{'@path': '/...'}` (great for live quiz match bars updated by `handler_code`). "
            "Pass `threshold` + `thresholdLabel` to draw a vertical target marker line. Colors can be hex or `tone`."
        ),
        example={
            "id": "ev_bar",
            "component": "SegmentedBar",
            "title": "Electoral College (538 total)",
            "segments": [
                {"label": "Trump (R)", "value": 312, "color": "#d64545"},
                {"label": "Harris (D)", "value": 226, "color": "#3b7ddd"},
            ],
            "total": 538,
            "threshold": 270,
            "thresholdLabel": "270 to win",
            "unit": "EV",
        },
    ),
    _ComponentDoc(
        name="Table",
        category="data",
        catalog="ara",
        summary="Declarative sortable/searchable data table with numeric formatting and inline bar cells.",
        keywords=("table", "grid", "rows", "columns", "sort", "filter", "comparison", "ranking", "breakdown", "states"),
        notes=(
            "Column `format: 'percent'` appends `%` directly to the numeric value (pass `49.8` for `49.8%`, NOT `0.498`). "
            "Column `format: 'bar'` renders an inline horizontal proportion bar (optional `max`). `rows` accepts an array or `{'@path': '/rows'}`."
        ),
        example={
            "id": "states_tbl",
            "component": "Table",
            "title": "Key Battleground States",
            "searchable": True,
            "defaultSort": {"key": "ev", "dir": "desc"},
            "columns": [
                {"key": "state", "label": "State"},
                {"key": "ev", "label": "EV", "align": "right", "format": "number"},
                {"key": "margin", "label": "Margin", "align": "right", "format": "percent"},
                {"key": "share", "label": "Vote Share", "format": "bar", "max": 100},
            ],
            "rows": [
                {"state": "Pennsylvania", "ev": 19, "margin": 1.7, "share": 50.4},
                {"state": "Georgia", "ev": 16, "margin": 2.2, "share": 50.7},
            ],
        },
    ),
    _ComponentDoc(
        name="CodeBlock",
        category="data",
        catalog="ara",
        summary="Syntax-highlighted code or unified diff block with optional filename header and copy button.",
        keywords=("code", "diff", "snippet", "json", "python", "sql", "syntax", "file"),
        example={
            "id": "cfg",
            "component": "CodeBlock",
            "filename": "config.toml",
            "language": "toml",
            "code": "[server]\nport = 8000\n",
        },
    ),
    # --- Extended Charts (LayerChart v2) ---
    _ComponentDoc(
        name="Chart",
        category="charts",
        catalog="ara",
        summary="Interactive SVG chart via LayerChart v2: bar, horizontalBar, stackedBar, line, area, pie, donut, or scatter.",
        keywords=("chart", "graph", "plot", "bar", "line", "area", "pie", "donut", "scatter", "timeseries", "trend", "visualization", "compare"),
        notes=(
            "`data` is an array of row dicts (or `{'@path': '/...'}`). `xKey` names the category/x field; "
            "`series` lists 1+ `{key, label?, color?, tone?}` numeric fields. "
            "For `pie`/`donut`, each data row also accepts optional `color` or `tone` for per-slice colors. "
            "`valueFormat: 'percent'` appends `%` directly (pass `49.8` for `49.8%`, NOT `0.498`). "
            "Keep pie/donut to <=6 slices; prefer `horizontalBar` for long labels."
        ),
        example={
            "id": "pop_chart",
            "component": "Chart",
            "chartType": "horizontalBar",
            "title": "Popular Vote (millions)",
            "xKey": "candidate",
            "series": [{"key": "votes", "label": "Votes (M)", "color": "#3b7ddd"}],
            "valueFormat": "number",
            "data": [
                {"candidate": "Donald Trump", "votes": 77.3},
                {"candidate": "Kamala Harris", "votes": 75.0},
            ],
        },
    ),
    # --- Extended Geo Maps (LayerChart v2 + TopoJSON) ---
    _ComponentDoc(
        name="GeoMap",
        category="geo",
        catalog="ara",
        summary="Interactive SVG choropleth map of US states (`us-states`) or world countries (`world`) with hover tooltips and legend.",
        keywords=("map", "geo", "choropleth", "us", "states", "election", "world", "country", "countries", "geography", "regional"),
        notes=(
            "For `scope: 'us-states'`, set each row's `id` to the 2-letter USPS code (`'PA'`, `'CA'`, `'DC'`), full state name, or 2-digit FIPS. "
            "For `scope: 'world'`, use country name (e.g. `'United States of America'`, `'France'`, `'Japan'`) or ISO 3166-1 numeric ID. "
            "Use `mode: 'categorical'` with `categories: [{value, label?, color}]` for winner/group maps, or `'sequential'`/`'diverging'` with numeric `value`."
        ),
        example={
            "id": "us_map",
            "component": "GeoMap",
            "scope": "us-states",
            "mode": "categorical",
            "title": "2024 Electoral College by State",
            "categories": [
                {"value": "R", "label": "Trump (R)", "color": "#d64545"},
                {"value": "D", "label": "Harris (D)", "color": "#3b7ddd"},
            ],
            "data": [
                {"id": "PA", "category": "R", "value": 19, "detail": "19 EV · R+1.7%"},
                {"id": "CA", "category": "D", "value": 54, "detail": "54 EV · D+20.2%"},
            ],
        },
    ),
    # --- Extended Diagrams (Mermaid) ---
    _ComponentDoc(
        name="Diagram",
        category="diagrams",
        catalog="ara",
        summary="Rendered SVG diagram via Mermaid: flowchart, sequenceDiagram, stateDiagram-v2, erDiagram, gantt, timeline, mindmap.",
        keywords=("diagram", "mermaid", "flowchart", "sequence", "architecture", "state", "er", "gantt", "timeline", "mindmap", "graph", "workflow"),
        notes="Quote node labels containing parentheses or brackets (`A[\"Worker (async)\"]`) and avoid raw HTML tags in Mermaid labels.",
        example={
            "id": "arch",
            "component": "Diagram",
            "title": "Request Lifecycle",
            "source": "flowchart LR\n  Client[\"ara-web\"] --> Server[\"ara serve\"]\n  Server --> Runtime[\"AraRuntime\"]",
        },
    ),
    # --- Extended Conditional Visibility ---
    _ComponentDoc(
        name="Show",
        category="layout",
        catalog="ara",
        summary="Conditionally renders `child` when `when` (DynamicBoolean: boolean, `@path`, or `@call` like `eq`/`neq`/`not`/`and`/`or`) is truthy, else optional `fallback`.",
        keywords=("show", "if", "conditional", "visible", "hide", "toggle", "reveal", "wizard", "step", "results"),
        notes=(
            "Use `Show` with `data_model` flags (e.g. `/scored`, `/step`) and client `functionCall` actions "
            "(`setData`, `toggleData`, `resetData`) or `handler_code` to reveal quiz results, step panels, or empty states cleanly."
        ),
        example={
            "id": "results_gate",
            "component": "Show",
            "when": {"@path": "/scored"},
            "child": "result_card",
            "fallback": "unscored_hint",
        },
    ),
    # --- Basic Catalog: Layout ---
    _ComponentDoc(
        name="Column",
        category="layout",
        catalog="basic",
        summary="Vertical flex container. Use as `root` for almost every surface.",
        keywords=("column", "vertical", "stack", "root", "layout", "container"),
        example={"id": "root", "component": "Column", "children": ["summary", "chart"]},
    ),
    _ComponentDoc(
        name="Row",
        category="layout",
        catalog="basic",
        summary="Horizontal flex container for side-by-side Metrics, Cards, or Buttons (`justify`, `align`).",
        keywords=("row", "horizontal", "grid", "side-by-side", "layout", "buttons"),
        example={"id": "kpis", "component": "Row", "children": ["m1", "m2"]},
    ),
    _ComponentDoc(
        name="List",
        category="layout",
        catalog="basic",
        summary="Semantic list container supporting static IDs or dynamic template `{componentId, path}` over a data_model array.",
        keywords=("list", "repeat", "template", "items", "loop", "array"),
        example={"id": "items", "component": "List", "children": {"componentId": "row_tpl", "path": "/items"}},
    ),
    _ComponentDoc(
        name="Card",
        category="layout",
        catalog="basic",
        summary="Bordered sub-panel for distinct sibling panels inside a Row/Column (NEVER as `root` or nested inside a Card).",
        keywords=("card", "panel", "box", "group"),
        example={"id": "panel_a", "component": "Card", "child": "panel_a_body"},
    ),
    _ComponentDoc(
        name="Tabs",
        category="layout",
        catalog="basic",
        summary="Tabbed multi-view container (`tabs: [{title, child}]`) for organizing dense Canvas dashboards.",
        keywords=("tabs", "views", "sections", "dashboard", "switch"),
        example={"id": "tabs", "component": "Tabs", "tabs": [{"title": "Overview", "child": "ov"}, {"title": "Details", "child": "det"}]},
    ),
    _ComponentDoc(
        name="Modal",
        category="layout",
        catalog="basic",
        summary="On-demand dialog triggered by a `trigger` component ID (e.g. Button) showing `content` component ID.",
        keywords=("modal", "dialog", "popup", "explainer", "details"),
        example={"id": "help_modal", "component": "Modal", "trigger": "open_btn", "content": "help_body"},
    ),
    _ComponentDoc(
        name="Divider",
        category="layout",
        catalog="basic",
        summary="Hairline horizontal or vertical separator (`axis?: 'horizontal'|'vertical'`).",
        keywords=("divider", "separator", "hr", "line"),
        example={"id": "div1", "component": "Divider"},
    ),
    # --- Basic Catalog: Content ---
    _ComponentDoc(
        name="Text",
        category="content",
        catalog="basic",
        summary="Markdown-capable text (`variant?: 'body'|'caption'`); supports bindings and `@call` formatting.",
        keywords=("text", "markdown", "prose", "heading", "caption", "label"),
        notes="`variant` only accepts `'body'` or `'caption'` (never `'h1'`/`'h2'`/`'h3'`); put Markdown headings (`##`, `###`, `**bold**`) directly inside `text`.",
        example={"id": "t1", "component": "Text", "text": "### Key Takeaway\nSummary text goes here."},
    ),
    _ComponentDoc(
        name="Icon",
        category="content",
        catalog="basic",
        summary="Crisp Lucide SVG icon from the 59 A2UI Basic Catalog icon names (e.g. `check`, `warning`, `search`, `star`, `folder`).",
        keywords=("icon", "svg", "badge", "glyph"),
        example={"id": "ic1", "component": "Icon", "name": "check"},
    ),
    _ComponentDoc(
        name="Image",
        category="content",
        catalog="basic",
        summary="Image element (`url`, `description?`, `fit?`, `variant?`).",
        keywords=("image", "picture", "photo", "avatar", "media"),
        notes=(
            "`variant` controls framing: `'icon'` (24px), `'avatar'` (40px circle), `'smallFeature'` (120px portrait/thumb), "
            "`'mediumFeature'` (200px card image), `'largeFeature'` (320px), `'header'` (full-width banner). "
            "Use `fit: 'cover'` with matching `variant` on sibling portrait cards for uniform sizing."
        ),
        example={
            "id": "portrait_a",
            "component": "Image",
            "url": "https://example.com/portrait.jpg",
            "description": "Candidate portrait",
            "variant": "smallFeature",
            "fit": "cover",
        },
    ),
    _ComponentDoc(
        name="Video",
        category="content",
        catalog="basic",
        summary="HTML5 video player (`url`, `posterUrl?`).",
        keywords=("video", "media", "player"),
    ),
    _ComponentDoc(
        name="AudioPlayer",
        category="content",
        catalog="basic",
        summary="HTML5 audio player (`url`, `description?`).",
        keywords=("audio", "sound", "media", "player"),
    ),
    # --- Basic Catalog: Inputs & Actions ---
    _ComponentDoc(
        name="Button",
        category="inputs",
        catalog="basic",
        summary="Action button (`child`, `action`, `variant?: 'default'|'primary'|'borderless'`, `@checks?`).",
        keywords=("button", "action", "submit", "click", "cta", "link", "reset", "toggle", "handler"),
        notes=(
            "Choose the lightest action mode: "
            "(1) Client-side `functionCall` (`setData`, `mergeData`, `toggleData`, `resetData`, `batch`, `openUrl`) for 0ms local state changes; "
            "(2) `event` paired with surface `handler_code` (sandboxed Python) for deterministic code-only or code+prompt logic; "
            "(3) `event` without a handler for prompt-only agent turns."
        ),
        example={
            "id": "btn_reset",
            "component": "Button",
            "child": "btn_reset_lbl",
            "action": {"functionCall": {"@call": "resetData", "args": {}}},
        },
    ),
    _ComponentDoc(
        name="TextField",
        category="inputs",
        catalog="basic",
        summary="Two-way bound text/number/password input (`label`, `value: {'@path': ...}`, `variant?`, `@checks?`).",
        keywords=("input", "text", "form", "field", "number", "edit"),
    ),
    _ComponentDoc(
        name="CheckBox",
        category="inputs",
        catalog="basic",
        summary="Boolean checkbox bound to its own `@path` (`label`, `value`, `@checks?`).",
        keywords=("checkbox", "toggle", "boolean", "checklist", "todo"),
    ),
    _ComponentDoc(
        name="ChoicePicker",
        category="inputs",
        catalog="basic",
        summary="Single or multi-select options (`options: [{label, value}]`, `value`, `variant?: 'mutuallyExclusive'|'multipleSelection'`, `displayStyle?: 'checkbox'|'chips'`, `filterable?`).",
        keywords=("select", "picker", "radio", "chips", "filter", "options", "choice"),
        notes=(
            "`value` ALWAYS binds a list of selected option `value` strings (e.g. `[]` when empty, `['a']` even when `variant='mutuallyExclusive'`). "
            "Initialize `data_model` paths to `[]`."
        ),
        example={
            "id": "q1_picker",
            "component": "ChoicePicker",
            "label": "Question 1",
            "variant": "mutuallyExclusive",
            "value": {"@path": "/answers/q1"},
            "options": [
                {"label": "Option A", "value": "a"},
                {"label": "Option B", "value": "b"},
            ],
        },
    ),
    _ComponentDoc(
        name="Slider",
        category="inputs",
        catalog="basic",
        summary="Numeric range slider (`value`, `min?`, `max`, `steps?`, `label?`) for interactive parameters.",
        keywords=("slider", "range", "what-if", "parameter", "calculator"),
    ),
    _ComponentDoc(
        name="DateTimeInput",
        category="inputs",
        catalog="basic",
        summary="ISO-8601 date/time picker (`value`, `label?`, `enableDate?`, `enableTime?`).",
        keywords=("date", "time", "calendar", "schedule", "datetime"),
    ),
    _ComponentDoc(
        name="DataGrid",
        category="data",
        catalog="ara",
        summary="Operational table with explicit `rowKey` selection checkboxes, keyboard navigation, and named formatters (`rowKey`, `columns`, `rows`, `selectionMode?`, `selectedIds?`, `activeRowId?`).",
        keywords=("grid", "datagrid", "devices", "selection", "bulk", "table", "inventory"),
    ),
    _ComponentDoc(
        name="RecordView",
        category="data",
        catalog="ara",
        summary="Structured detail panel composed of named field sections (`sections`, `record?`, `title?`, `status?`, `loading?`).",
        keywords=("record", "detail", "inspector", "entity", "device", "drawer"),
    ),
    _ComponentDoc(
        name="ActionForm",
        category="inputs",
        catalog="ara",
        summary="Revision-scoped typed parameter form driven by a JSON Schema (`inputSchema`, `values`, `revision?`, `title?`, `description?`).",
        keywords=("form", "schema", "workflow", "action", "job", "inputs", "parameters"),
    ),
    _ComponentDoc(
        name="LogStream",
        category="data",
        catalog="ara",
        summary="Cursor-backed transient live log tail viewer (`streamId`, `lines?`, `gap?`, `follow?`, `title?`).",
        keywords=("log", "stream", "tail", "execution", "job", "console", "ring"),
    ),
)

BUILTIN_COMPONENT_NAMES = tuple(doc.name for doc in _COMPONENT_DOCS)
