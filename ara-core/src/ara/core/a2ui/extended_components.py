"""Schema definitions for the Ara Extended A2UI catalog."""

from __future__ import annotations

from typing import Any

lazy from a2ui.core.catalog.components import ComponentApi

_DYN_BOOL: dict[str, Any] = {"$ref": "#/$defs/DynamicBoolean"}
_WEIGHT: dict[str, Any] = {"$ref": "#/$defs/Weight"}
_COMP_ID: dict[str, Any] = {"$ref": "#/$defs/ComponentId"}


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


def build_extended_component_apis(*, include_defaults: bool) -> tuple[ComponentApi, ...]:
    from ara.core.a2ui_docs import DEFAULT_VISUALS

    # Older surfaces reference the Ara catalog directly for renderer visuals.
    defaults = DEFAULT_VISUALS if include_defaults else {}
    return (_show(), *(ComponentApi(name=name, schema=schema) for name, schema in defaults.items()))
