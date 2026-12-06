"""Schema definitions for the Ara Extended A2UI catalog."""

from __future__ import annotations

from typing import Any

lazy from a2ui.core.catalog.components import ComponentApi

_DYN_STR: dict[str, Any] = {"$ref": "#/$defs/DynamicString"}
_DYN_BOOL: dict[str, Any] = {"$ref": "#/$defs/DynamicBoolean"}
_DATA_BINDING: dict[str, Any] = {"$ref": "#/$defs/DataBinding"}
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


def _metric() -> ComponentApi:
    return ComponentApi(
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

def _segmented_bar() -> ComponentApi:
    return ComponentApi(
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

def _table() -> ComponentApi:
    return ComponentApi(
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

def _code_block() -> ComponentApi:
    return ComponentApi(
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

def _chart() -> ComponentApi:
    return ComponentApi(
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

def _geo_map() -> ComponentApi:
    return ComponentApi(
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

def _diagram() -> ComponentApi:
    return ComponentApi(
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

def _show() -> ComponentApi:
    return ComponentApi(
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


def build_extended_component_apis() -> tuple[ComponentApi, ...]:
    return (_show(), _metric(), _segmented_bar(), _table(), _code_block(), _chart(), _geo_map(), _diagram())
