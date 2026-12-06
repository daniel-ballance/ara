"""Ara Extended A2UI v1.0 Catalog (`ARA_CATALOG_ID`) and progressive component discovery.

Derives cleanly from Google's official A2UI v1.0 Basic Catalog via
`BasicCatalog.derive(...)`, adding seven visualization/data components:

- `Metric`       — KPI stat card with optional delta, caption, tone, and inline sparkline
- `SegmentedBar` — Proportional stacked bar with optional target/threshold marker
- `Table`        — Declarative sortable/searchable data table with formatted & bar cells
- `CodeBlock`    — Syntax-highlighted code or unified diff block
- `Chart`        — Quantitative SVG charts (`LayerChart v2`: bar/line/area/pie/donut/scatter)
- `GeoMap`       — Interactive US states & World choropleth maps (`LayerChart v2` + TopoJSON)
- `Diagram`      — Structural diagrams (`Mermaid`: flowchart, sequence, state, ER, Gantt, etc.)

All 25 components (18 Basic + 7 Extended) are indexed for progressive discovery
via `search_ui_components()` and `describe_ui_components()`, deriving exact prop
schemas directly from the live `Catalog` so docs can never drift from validation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

lazy from a2ui.core.catalog.components import ComponentApi
lazy from a2ui.core.catalog.functions import FunctionApi, create_function_implementation
from pydantic import BaseModel, Field

from ara.core.a2ui_docs import _COMPONENT_DOCS, UIComponentCategory, _ComponentDoc
from ara.core.protocol import BASIC_CATALOG_ID

__all__ = [
    "ARA_CATALOG_ID",
    "EXTENDED_COMPONENT_NAMES",
    "EXTENDED_FUNCTION_NAMES",
    "UIComponentCategory",
    "UIComponentDescribeResult",
    "UIComponentDetail",
    "UIComponentMatch",
    "UIComponentSearchResult",
    "_COMPONENT_DOCS",
    "describe_ui_components",
    "get_ara_catalog",
    "get_supported_catalogs",
    "resolve_catalog_id",
    "search_ui_components",
    "uses_extended_components",
]

ARA_CATALOG_ID = "https://ara.dev/specification/v1_0/catalogs/ara/catalog.json"


EXTENDED_COMPONENT_NAMES: frozenset[str] = frozenset(
    {
        "Show",
        "Metric",
        "SegmentedBar",
        "Table",
        "CodeBlock",
        "Chart",
        "GeoMap",
        "Diagram",
    }
)

EXTENDED_FUNCTION_NAMES: frozenset[str] = frozenset(
    {
        "setData",
        "mergeData",
        "toggleData",
        "resetData",
        "batch",
        "eq",
        "neq",
    }
)

_DYN_STR: dict[str, Any] = {"$ref": "#/$defs/DynamicString"}
_DYN_BOOL: dict[str, Any] = {"$ref": "#/$defs/DynamicBoolean"}
_DATA_BINDING: dict[str, Any] = {"$ref": "#/$defs/DataBinding"}
_FUNC_CALL: dict[str, Any] = {"$ref": "#/$defs/FunctionCall"}
_WEIGHT: dict[str, Any] = {"$ref": "#/$defs/Weight"}
_COMP_ID: dict[str, Any] = {"$ref": "#/$defs/ComponentId"}
_TONES = ["neutral", "positive", "negative", "warning", "accent"]
_VALUE_FORMATS = ["number", "percent", "currency", "compact"]
_CHART_TYPES = [
    "bar",
    "horizontalBar",
    "stackedBar",
    "line",
    "area",
    "pie",
    "donut",
    "scatter",
]
_GEO_SCOPES = ["us-states", "world"]
_GEO_MODES = ["sequential", "diverging", "categorical"]


def _build_extended_component_apis() -> tuple[Any, ...]:
    """Construct `ComponentApi` definitions for all 7 Ara extended components."""
    metric = ComponentApi(
        name="Metric",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "Metric"},
                "label": _DYN_STR,
                "value": _DYN_STR,
                "delta": _DYN_STR,
                "caption": _DYN_STR,
                "tone": {"type": "string", "enum": _TONES},
                "sparkline": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "number"}, "maxItems": 200},
                        _DATA_BINDING,
                    ]
                },
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "label", "value"],
            "additionalProperties": False,
        },
    )

    segmented_bar = ComponentApi(
        name="SegmentedBar",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "SegmentedBar"},
                "title": _DYN_STR,
                "segments": {
                    "oneOf": [
                        {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 24,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string"},
                                    "value": {"type": "number", "minimum": 0},
                                    "color": {"type": "string"},
                                    "tone": {"type": "string", "enum": _TONES},
                                },
                                "required": ["label", "value"],
                                "additionalProperties": False,
                            },
                        },
                        _DATA_BINDING,
                    ]
                },
                "total": {"type": "number", "exclusiveMinimum": 0},
                "unit": {"type": "string"},
                "threshold": {"type": "number", "minimum": 0},
                "thresholdLabel": _DYN_STR,
                "showLegend": {"type": "boolean"},
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "segments"],
            "additionalProperties": False,
        },
    )

    table = ComponentApi(
        name="Table",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "Table"},
                "title": _DYN_STR,
                "columns": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string"},
                            "label": {"type": "string"},
                            "align": {"type": "string", "enum": ["left", "right", "center"]},
                            "format": {
                                "type": "string",
                                "enum": ["text", "number", "percent", "currency", "compact", "bar"],
                            },
                            "max": {"type": "number", "exclusiveMinimum": 0},
                        },
                        "required": ["key", "label"],
                        "additionalProperties": False,
                    },
                },
                "rows": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "object"}, "maxItems": 500},
                        _DATA_BINDING,
                    ]
                },
                "sortable": {"type": "boolean"},
                "defaultSort": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "dir": {"type": "string", "enum": ["asc", "desc"]},
                    },
                    "required": ["key"],
                    "additionalProperties": False,
                },
                "searchable": {"type": "boolean"},
                "compact": {"type": "boolean"},
                "maxHeight": {"type": "number", "minimum": 120, "maximum": 1200},
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "columns", "rows"],
            "additionalProperties": False,
        },
    )

    code_block = ComponentApi(
        name="CodeBlock",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "CodeBlock"},
                "code": _DYN_STR,
                "language": {"type": "string"},
                "filename": _DYN_STR,
                "maxHeight": {"type": "number", "minimum": 80, "maximum": 1200},
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "code"],
            "additionalProperties": False,
        },
    )

    chart = ComponentApi(
        name="Chart",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "Chart"},
                "chartType": {"type": "string", "enum": _CHART_TYPES},
                "title": _DYN_STR,
                "data": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "object"}, "maxItems": 500},
                        _DATA_BINDING,
                    ]
                },
                "xKey": {"type": "string"},
                "series": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string"},
                            "label": {"type": "string"},
                            "color": {"type": "string"},
                            "tone": {"type": "string", "enum": _TONES},
                        },
                        "required": ["key"],
                        "additionalProperties": False,
                    },
                },
                "height": {"type": "number", "minimum": 140, "maximum": 640},
                "showLegend": {"type": "boolean"},
                "showGrid": {"type": "boolean"},
                "valueFormat": {"type": "string", "enum": _VALUE_FORMATS},
                "xLabel": {"type": "string"},
                "yLabel": {"type": "string"},
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "chartType", "data", "xKey", "series"],
            "additionalProperties": False,
        },
    )

    geo_map = ComponentApi(
        name="GeoMap",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "GeoMap"},
                "scope": {"type": "string", "enum": _GEO_SCOPES},
                "title": _DYN_STR,
                "data": {
                    "oneOf": [
                        {
                            "type": "array",
                            "maxItems": 300,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "string"},
                                    "value": {"type": "number"},
                                    "category": {"type": "string"},
                                    "label": {"type": "string"},
                                    "detail": {"type": "string"},
                                },
                                "required": ["id"],
                                "additionalProperties": False,
                            },
                        },
                        _DATA_BINDING,
                    ]
                },
                "mode": {"type": "string", "enum": _GEO_MODES},
                "categories": {
                    "type": "array",
                    "maxItems": 12,
                    "items": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "string"},
                            "label": {"type": "string"},
                            "color": {"type": "string"},
                        },
                        "required": ["value", "color"],
                        "additionalProperties": False,
                    },
                },
                "colorRange": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 2,
                    "maxItems": 3,
                },
                "valueLabel": {"type": "string"},
                "valueFormat": {"type": "string", "enum": _VALUE_FORMATS},
                "height": {"type": "number", "minimum": 180, "maximum": 640},
                "showLegend": {"type": "boolean"},
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "scope", "data"],
            "additionalProperties": False,
        },
    )

    diagram = ComponentApi(
        name="Diagram",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "Diagram"},
                "source": _DYN_STR,
                "title": _DYN_STR,
                "caption": _DYN_STR,
                "maxHeight": {"type": "number", "minimum": 140, "maximum": 1200},
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "source"],
            "additionalProperties": False,
        },
    )

    show = ComponentApi(
        name="Show",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "Show"},
                "when": _DYN_BOOL,
                "child": _COMP_ID,
                "fallback": _COMP_ID,
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "when", "child"],
            "additionalProperties": False,
        },
    )

    return (show, metric, segmented_bar, table, code_block, chart, geo_map, diagram)


def _build_extended_function_apis() -> tuple[Any, ...]:
    """Construct `FunctionApi` definitions for client-side state actions and comparisons."""
    set_data = FunctionApi(
        name="setData",
        return_type="void",
        requires_user_activation=True,
        description="Set a JSON Pointer path in the surface's client dataModel without calling the model.",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1},
                "value": {},
            },
            "required": ["path", "value"],
            "additionalProperties": False,
        },
    )
    merge_data = FunctionApi(
        name="mergeData",
        return_type="void",
        requires_user_activation=True,
        description="Shallow-merge an object into the surface's client dataModel (at root or `path`) without calling the model.",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "values": {"type": "object"},
            },
            "required": ["values"],
            "additionalProperties": False,
        },
    )
    toggle_data = FunctionApi(
        name="toggleData",
        return_type="void",
        requires_user_activation=True,
        description="Flip a boolean at JSON Pointer `path` in the surface's client dataModel without calling the model.",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    )
    reset_data = FunctionApi(
        name="resetData",
        return_type="void",
        requires_user_activation=True,
        description="Reset all or selected JSON Pointer `paths` in the client dataModel back to initial values (or provided `values`).",
        schema={
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "maxItems": 64},
                "values": {"type": "object"},
            },
            "additionalProperties": False,
        },
    )
    batch = FunctionApi(
        name="batch",
        return_type="void",
        requires_user_activation=True,
        description="Execute up to 16 client-side action functionCalls sequentially in one click.",
        schema={
            "type": "object",
            "properties": {
                "calls": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 16,
                    "items": _FUNC_CALL,
                },
            },
            "required": ["calls"],
            "additionalProperties": False,
        },
    )
    eq = create_function_implementation(
        FunctionApi(
            name="eq",
            return_type="boolean",
            description="Return true when resolved `a` equals resolved `b`.",
            schema={
                "type": "object",
                "properties": {"a": {}, "b": {}},
                "required": ["a", "b"],
                "additionalProperties": False,
            },
        ),
        lambda args, _ctx, _abort=None: args.get("a") == args.get("b"),
    )
    neq = create_function_implementation(
        FunctionApi(
            name="neq",
            return_type="boolean",
            description="Return true when resolved `a` does not equal resolved `b`.",
            schema={
                "type": "object",
                "properties": {"a": {}, "b": {}},
                "required": ["a", "b"],
                "additionalProperties": False,
            },
        ),
        lambda args, _ctx, _abort=None: args.get("a") != args.get("b"),
    )
    return (set_data, merge_data, toggle_data, reset_data, batch, eq, neq)


@lru_cache(maxsize=1)
def get_ara_catalog() -> Any:
    """Return the singleton Ara Extended A2UI v1.0 Catalog (`BasicCatalog` + viz/interactive extensions)."""
    from ara.core.a2ui import get_basic_catalog

    basic = get_basic_catalog()
    return basic.derive(
        catalog_id=ARA_CATALOG_ID,
        components=[*basic.components.keys(), *_build_extended_component_apis()],
        functions=[*basic.functions.keys(), *_build_extended_function_apis()],
    )


def get_supported_catalogs() -> list[Any]:
    """Return all A2UI v1.0 catalogs accepted by Ara validators and renderers."""
    from ara.core.a2ui import get_basic_catalog

    return [get_basic_catalog(), get_ara_catalog()]


def _value_uses_extended_function(value: Any) -> bool:
    if isinstance(value, Mapping):
        call_name = value.get("@call")
        if isinstance(call_name, str) and call_name in EXTENDED_FUNCTION_NAMES:
            return True
        return any(_value_uses_extended_function(v) for v in value.values())
    if isinstance(value, list):
        return any(_value_uses_extended_function(item) for item in value)
    return False


def uses_extended_components(components: Sequence[Mapping[str, Any]] | None) -> bool:
    """Return True if any component dict uses an Ara extended component or function."""
    if not components:
        return False
    return any(
        isinstance(comp, Mapping)
        and (
            comp.get("component") in EXTENDED_COMPONENT_NAMES
            or _value_uses_extended_function(comp)
        )
        for comp in components
    )


def resolve_catalog_id(
    components: Sequence[Mapping[str, Any]] | None,
    *,
    requested: str | None = None,
) -> str:
    """Pick `ARA_CATALOG_ID` automatically when extended components are present."""
    if requested and requested != BASIC_CATALOG_ID:
        return requested
    if uses_extended_components(components):
        return ARA_CATALOG_ID
    return requested or BASIC_CATALOG_ID


# ── Progressive Component Discovery Registry ─────────────────────────────────
# `_COMPONENT_DOCS` (static data) lives in `ara.core.a2ui_docs` and is re-exported here.

_DOCS_BY_NAME: dict[str, _ComponentDoc] = {doc.name: doc for doc in _COMPONENT_DOCS}
_DOCS_BY_LOWER: dict[str, _ComponentDoc] = {doc.name.lower(): doc for doc in _COMPONENT_DOCS}


def _format_inline_type(branch: Mapping[str, Any], defs: Mapping[str, Any]) -> str:
    if "enum" in branch:
        return f"enum({', '.join(map(str, branch['enum']))})"
    if "$ref" in branch:
        return str(branch["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in branch or "oneOf" in branch:
        summary = _summarize_prop_spec(branch, defs)
        if "enum" in summary:
            return f"enum({', '.join(map(str, summary['enum']))})"
        if "type" in summary:
            return str(summary["type"])
        return "any"
    if "allOf" in branch and isinstance(branch["allOf"], list) and branch["allOf"]:
        first = branch["allOf"][0]
        if isinstance(first, Mapping):
            return _format_inline_type(first, defs)
    if branch.get("type") == "array":
        items = branch.get("items")
        if isinstance(items, Mapping):
            resolved_items = items
            if "$ref" in items:
                ref_name = str(items["$ref"]).rsplit("/", 1)[-1]
                target = defs.get(ref_name)
                if isinstance(target, Mapping):
                    resolved_items = target
            if isinstance(resolved_items.get("properties"), Mapping):
                item_fields = [
                    f"{k}{'' if k in set(resolved_items.get('required') or []) else '?'}"
                    for k in resolved_items["properties"]
                ]
                return f"array<{{{', '.join(item_fields)}}}>"
            if "type" in resolved_items:
                return f"array<{resolved_items['type']}>"
            if "$ref" in items:
                return f"array<{str(items['$ref']).rsplit('/', 1)[-1]}>"
        return "array"
    if "type" in branch:
        return str(branch["type"])
    return "any"


def _summarize_prop_spec(raw_spec: Mapping[str, Any], defs: Mapping[str, Any]) -> dict[str, Any]:
    spec: dict[str, Any] = {}
    if "enum" in raw_spec:
        spec["enum"] = list(raw_spec["enum"])
        return spec
    if "$ref" in raw_spec:
        spec["type"] = str(raw_spec["$ref"]).rsplit("/", 1)[-1]
        return spec
    if "allOf" in raw_spec and isinstance(raw_spec["allOf"], list) and raw_spec["allOf"]:
        first = raw_spec["allOf"][0]
        if isinstance(first, Mapping):
            return _summarize_prop_spec(first, defs)
    union_key = "anyOf" if "anyOf" in raw_spec else ("oneOf" if "oneOf" in raw_spec else None)
    if union_key is not None and isinstance(raw_spec[union_key], list):
        non_null = [
            b
            for b in raw_spec[union_key]
            if isinstance(b, Mapping) and b.get("type") != "null"
        ]
        if len(non_null) == 1:
            return _summarize_prop_spec(non_null[0], defs)
        parts: list[str] = []
        for branch in non_null:
            formatted = _format_inline_type(branch, defs)
            if formatted not in parts:
                parts.append(formatted)
        part_set = set(parts)
        if part_set == {"string", "DataBinding", "FunctionCall"}:
            spec["type"] = "DynamicString"
        elif part_set == {"boolean", "DataBinding", "FunctionCall"}:
            spec["type"] = "DynamicBoolean"
        elif part_set in (
            {"number", "DataBinding", "FunctionCall"},
            {"number", "integer", "DataBinding", "FunctionCall"},
        ):
            spec["type"] = "DynamicNumber"
        elif part_set == {"array<string>", "DataBinding", "FunctionCall"}:
            spec["type"] = "array<string> | DataBinding"
        elif parts:
            spec["type"] = " | ".join(parts)
        return spec
    if raw_spec.get("type") == "array":
        items = raw_spec.get("items")
        resolved_items = items
        if isinstance(items, Mapping) and "$ref" in items:
            ref_name = str(items["$ref"]).rsplit("/", 1)[-1]
            target = defs.get(ref_name)
            if isinstance(target, Mapping):
                resolved_items = target
        if isinstance(resolved_items, Mapping) and isinstance(resolved_items.get("properties"), Mapping):
            item_props: dict[str, Any] = {}
            item_req = set(resolved_items.get("required") or [])
            for ik, iv in resolved_items["properties"].items():
                if isinstance(iv, Mapping):
                    label = _format_inline_type(iv, defs)
                    if ik in item_req:
                        label = f"{label} (required)"
                    item_props[ik] = label
            spec["items"] = item_props
        elif isinstance(resolved_items, Mapping) and "type" in resolved_items:
            spec["type"] = f"array<{resolved_items['type']}>"
        elif isinstance(items, Mapping) and "$ref" in items:
            spec["type"] = f"array<{str(items['$ref']).rsplit('/', 1)[-1]}>"
        else:
            spec["type"] = "array"
        return spec
    if raw_spec.get("type") == "object" and isinstance(raw_spec.get("properties"), Mapping):
        sub_req = set(raw_spec.get("required") or [])
        spec["fields"] = {
            k: _format_inline_type(v, defs) + (" (required)" if k in sub_req else "")
            for k, v in raw_spec["properties"].items()
            if isinstance(v, Mapping)
        }
        return spec
    if "type" in raw_spec:
        spec["type"] = str(raw_spec["type"])
    return spec


def _summarize_schema_props(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Derive a concise, token-efficient prop spec straight from a live `ComponentApi` JSON schema."""
    props = schema.get("properties")
    if not isinstance(props, Mapping):
        return {}
    defs = schema.get("$defs") if isinstance(schema.get("$defs"), Mapping) else {}
    required = set(schema.get("required") or [])
    out: dict[str, Any] = {}
    for prop_name, raw_spec in props.items():
        if prop_name in ("id", "component", "weight", "@catalogId", "@accessibility", "@metadata"):
            continue
        if not isinstance(raw_spec, Mapping):
            continue
        spec = _summarize_prop_spec(raw_spec, defs)
        if prop_name in required:
            spec = {"required": True, **spec}
        out[prop_name] = spec
    return out


class UIComponentMatch(BaseModel):
    """Compact summary returned by `search_ui_components`."""

    name: str
    category: str
    catalog: str
    summary: str


class UIComponentSearchResult(BaseModel):
    """Structured return schema for `search_ui_components`."""

    ok: bool = True
    total: int
    categories: list[str] = Field(default_factory=list)
    matches: list[UIComponentMatch] = Field(default_factory=list)
    hint: str | None = None


class UIComponentDetail(BaseModel):
    """Machine-derived schema + example returned by `describe_ui_components`."""

    name: str
    category: str
    catalog: str
    summary: str
    props: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None
    example: dict[str, Any] | None = None


class UIComponentDescribeResult(BaseModel):
    """Structured return schema for `describe_ui_components`."""

    ok: bool = True
    components: list[UIComponentDetail] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)


def search_ui_components(
    query: str = "",
    *,
    category: str | None = None,
) -> UIComponentSearchResult:
    """Search available A2UI Basic + Ara extended components by intent or category."""
    cat_filter = category.strip().lower() if isinstance(category, str) and category.strip() else None
    tokens = [tok for tok in query.lower().replace(",", " ").replace("-", " ").split() if tok]

    scored: list[tuple[int, int, _ComponentDoc]] = []
    for idx, doc in enumerate(_COMPONENT_DOCS):
        if cat_filter and doc.category != cat_filter:
            continue
        if not tokens:
            scored.append((1, idx, doc))
            continue
        haystack_name = doc.name.lower()
        haystack_kw = " ".join(doc.keywords)
        haystack_sum = doc.summary.lower()
        score = 0
        for tok in tokens:
            if tok == haystack_name or tok == doc.category:
                score += 6
            elif tok in haystack_name:
                score += 4
            elif tok in doc.keywords:
                score += 4
            elif tok in haystack_kw:
                score += 2
            elif tok in haystack_sum:
                score += 1
        if score > 0:
            scored.append((score, idx, doc))

    scored.sort(key=lambda item: (-item[0], item[1]))
    matches = [
        UIComponentMatch(
            name=doc.name,
            category=doc.category,
            catalog=doc.catalog,
            summary=doc.summary,
        )
        for _score, _idx, doc in scored
    ]
    categories = ["data", "charts", "geo", "diagrams", "layout", "content", "inputs"]
    hint = (
        "Call `describe_ui_components(names=[...])` for exact props and a JSON example before rendering."
        if matches
        else f"No component matched {query!r}. Try a broader query or pass `category` in {categories}."
    )
    return UIComponentSearchResult(
        ok=True,
        total=len(matches),
        categories=categories,
        matches=matches,
        hint=hint,
    )


def describe_ui_components(names: Sequence[str]) -> UIComponentDescribeResult:
    """Return exact machine-derived prop schemas and examples for named A2UI components."""
    catalog = get_ara_catalog()
    details: list[UIComponentDetail] = []
    unknown: list[str] = []
    seen: set[str] = set()

    for raw_name in names:
        key = raw_name.strip()
        if not key:
            continue
        doc = _DOCS_BY_NAME.get(key) or _DOCS_BY_LOWER.get(key.lower())
        if doc is None:
            unknown.append(key)
            continue
        if doc.name in seen:
            continue
        seen.add(doc.name)
        api = catalog.get_component(doc.name)
        schema = api.schema if api is not None and isinstance(api.schema, Mapping) else {}
        details.append(
            UIComponentDetail(
                name=doc.name,
                category=doc.category,
                catalog=doc.catalog,
                summary=doc.summary,
                props=_summarize_schema_props(schema),
                notes=doc.notes or None,
                example=doc.example,
            )
        )

    return UIComponentDescribeResult(
        ok=len(details) > 0 or not unknown,
        components=details,
        unknown=unknown,
    )
