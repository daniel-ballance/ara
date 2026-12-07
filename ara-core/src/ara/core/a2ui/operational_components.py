"""Operational A2UI v1.0 component schemas (`DataGrid`, `RecordView`, `ActionForm`).

Small declarative contracts where Svelte owns interaction behavior (WAI-ARIA keyboard
navigation, focus restoration, explicit ID selection, typed form rendering) while A2UI
owns only the validated schema boundary.
"""

from __future__ import annotations

from typing import Any

lazy from a2ui.core.catalog.components import ComponentApi

_DYN_STR: dict[str, Any] = {"$ref": "#/$defs/DynamicString"}
_DYN_BOOL: dict[str, Any] = {"$ref": "#/$defs/DynamicBoolean"}
_DATA_BINDING: dict[str, Any] = {"$ref": "#/$defs/DataBinding"}
_WEIGHT: dict[str, Any] = {"$ref": "#/$defs/Weight"}
_COMP_ID: dict[str, Any] = {"$ref": "#/$defs/ComponentId"}

OPERATIONAL_COMPONENT_NAMES: frozenset[str] = frozenset(
    {
        "DataGrid",
        "RecordView",
        "ActionForm",
        "LogStream",
    }
)


def _data_grid() -> ComponentApi:
    return ComponentApi(
        name="DataGrid",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "DataGrid"},
                "title": _DYN_STR,
                "rowKey": {"type": "string", "minLength": 1},
                "columns": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 24,
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string", "minLength": 1},
                            "label": {"type": "string", "minLength": 1},
                            "align": {"type": "string", "enum": ["left", "right", "center"]},
                            "format": {
                                "type": "string",
                                "enum": ["text", "number", "percent", "badge", "date", "mono"],
                            },
                            "sortable": {"type": "boolean"},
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
                "selectionMode": {"type": "string", "enum": ["none", "single", "multi"]},
                "selectedIds": {
                    "oneOf": [
                        {"type": "array", "maxItems": 500},
                        _DATA_BINDING,
                    ]
                },
                "activeRowId": {
                    "oneOf": [
                        {"type": ["string", "integer", "null"]},
                        _DATA_BINDING,
                    ]
                },
                "sortBy": {"type": "string"},
                "sortDir": {"type": "string", "enum": ["asc", "desc"]},
                "searchable": {"type": "boolean"},
                "exportable": {"type": "boolean"},
                "pageSize": {"type": "integer", "minimum": 5, "maximum": 500},
                "emptyMessage": _DYN_STR,
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "rowKey", "columns", "rows"],
            "additionalProperties": False,
        },
    )


def _record_view() -> ComponentApi:
    return ComponentApi(
        name="RecordView",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "RecordView"},
                "title": _DYN_STR,
                "subtitle": _DYN_STR,
                "status": _DYN_STR,
                "record": {
                    "anyOf": [
                        {"type": ["object", "null"]},
                        _DATA_BINDING,
                    ]
                },
                "sections": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 16,
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "minLength": 1},
                            "fields": {
                                "type": "array",
                                "minItems": 1,
                                "maxItems": 24,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "key": {"type": "string", "minLength": 1},
                                        "label": {"type": "string", "minLength": 1},
                                        "format": {
                                            "type": "string",
                                            "enum": ["text", "number", "percent", "badge", "date", "mono"],
                                        },
                                    },
                                    "required": ["key", "label"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                        "required": ["title", "fields"],
                        "additionalProperties": False,
                    },
                },
                "loading": _DYN_BOOL,
                "emptyMessage": _DYN_STR,
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "sections"],
            "additionalProperties": False,
        },
    )


def _action_form() -> ComponentApi:
    return ComponentApi(
        name="ActionForm",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "ActionForm"},
                "title": _DYN_STR,
                "description": _DYN_STR,
                "revision": {"type": "integer", "minimum": 1},
                "inputSchema": {
                    "anyOf": [
                        {"type": "object"},
                        _DATA_BINDING,
                    ]
                },
                "values": {
                    "anyOf": [
                        {"type": "object"},
                        _DATA_BINDING,
                    ]
                },
                "submitLabel": _DYN_STR,
                "action": {"$ref": "#/$defs/Action"},
                "disabled": _DYN_BOOL,
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "inputSchema", "values"],
            "additionalProperties": False,
        },
    )


def _log_stream() -> ComponentApi:
    return ComponentApi(
        name="LogStream",
        schema={
            "type": "object",
            "properties": {
                "id": _COMP_ID,
                "component": {"const": "LogStream"},
                "title": _DYN_STR,
                "streamId": _DYN_STR,
                "lines": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "object"}, "maxItems": 2000},
                        _DATA_BINDING,
                    ]
                },
                "gap": {
                    "anyOf": [
                        {"type": ["object", "null"]},
                        _DATA_BINDING,
                    ]
                },
                "follow": _DYN_BOOL,
                "emptyMessage": _DYN_STR,
                "weight": _WEIGHT,
            },
            "required": ["id", "component", "streamId"],
            "additionalProperties": False,
        },
    )


def build_operational_component_apis() -> tuple[Any, ...]:
    """Return the operational `ComponentApi` specs (`DataGrid`, `RecordView`, `ActionForm`, `LogStream`)."""
    return (_data_grid(), _record_view(), _action_form(), _log_stream())
