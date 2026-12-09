"""Plugin-registered custom A2UI v1.0 component schemas and active-generation context binding.

Allows extensions and app packs to declare domain-specific visualizers (e.g. a Kestra DAG
graph or rack elevation viewer) with server-validated JSON Schemas and agent discovery via
`search_ui_components` / `describe_ui_components`, while forbidding overrides of built-in
or action-bearing core primitives.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

lazy from a2ui.core.catalog.components import ComponentApi

UIComponentCategory = Literal["data", "charts", "geo", "diagrams", "layout", "content", "inputs"]

COMPONENT_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9_]{1,63}$")
_COMPONENT_NAME_RE = COMPONENT_NAME_RE

RESERVED_BUILTIN_LOWER: frozenset[str] = frozenset(
    {
        # Basic catalog
        "text",
        "image",
        "icon",
        "video",
        "audioplayer",
        "row",
        "column",
        "list",
        "card",
        "tabs",
        "divider",
        "modal",
        "button",
        "action",
        "textfield",
        "checkbox",
        "choicepicker",
        "slider",
        "datetimeinput",
        # Ara extended + operational catalog
        "show",
        "metric",
        "segmentedbar",
        "table",
        "codeblock",
        "chart",
        "geomap",
        "diagram",
        "datagrid",
        "recordview",
        "actionform",
        "logstream",
    }
)
_RESERVED_BUILTIN_LOWER = RESERVED_BUILTIN_LOWER

RESERVED_PROP_NAMES: frozenset[str] = frozenset(
    {"id", "component", "weight", "@catalogId", "@accessibility", "@metadata", "@checks"}
)
_RESERVED_PROP_NAMES = RESERVED_PROP_NAMES

_ACTIVE_CUSTOM_UI_COMPONENTS: contextvars.ContextVar[Mapping[str, CustomUIComponentSpec] | None] = (
    contextvars.ContextVar("ara_active_custom_ui_components", default=None)
)


class CustomUIComponentSpec(BaseModel):
    """Declarative A2UI component schema registered by an Ara extension or app pack."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    props: dict[str, dict[str, Any]] = Field(default_factory=dict)
    required: tuple[str, ...] = ()
    description: str = ""
    category: UIComponentCategory = "data"
    keywords: tuple[str, ...] = ()
    notes: str = ""
    example: dict[str, Any] | None = None
    extension_name: str = ""

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not _COMPONENT_NAME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Custom A2UI component name {value!r} must be PascalCase (2-64 chars, [A-Z][A-Za-z0-9_]*)."
            )
        if cleaned.lower() in _RESERVED_BUILTIN_LOWER:
            raise ValueError(
                f"Custom A2UI component {cleaned!r} cannot override built-in Ara component."
            )
        return cleaned

    @field_validator("props")
    @classmethod
    def _validate_props(cls, value: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        if len(value) > 32:
            raise ValueError("Custom A2UI component may declare at most 32 props.")
        for key, schema in value.items():
            if not key or key in _RESERVED_PROP_NAMES:
                raise ValueError(f"Custom A2UI component prop name {key!r} is reserved or invalid.")
            if not isinstance(schema, Mapping):
                raise ValueError(f"Prop schema for {key!r} must be a JSON Schema mapping.")
        return value

    @field_validator("required")
    @classmethod
    def _validate_required(cls, value: Sequence[str]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(str(k).strip() for k in value if str(k).strip()))

    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json")
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "extensionName": self.extension_name,
            "category": self.category,
            "description": self.description,
            "required": list(self.required),
            "props": self.props,
        }


def _allow_data_binding(prop_schema: Mapping[str, Any]) -> dict[str, Any]:
    """Allow either the declared literal JSON Schema or an A2UI `DataBinding` (`{'@path': ...}`)."""
    if "$ref" in prop_schema or "anyOf" in prop_schema or "oneOf" in prop_schema:
        return dict(prop_schema)
    return {
        "anyOf": [
            dict(prop_schema),
            {"$ref": "#/$defs/DataBinding"},
        ]
    }


def build_custom_component_api(spec: CustomUIComponentSpec) -> Any:
    """Convert a `CustomUIComponentSpec` into an official A2UI `ComponentApi`."""
    properties: dict[str, Any] = {
        "id": {"$ref": "#/$defs/ComponentId"},
        "component": {"const": spec.name},
        "weight": {"$ref": "#/$defs/Weight"},
    }
    for prop_name, prop_schema in spec.props.items():
        properties[prop_name] = _allow_data_binding(prop_schema)
    required = ["id", "component", *[r for r in spec.required if r in spec.props]]
    return ComponentApi(
        name=spec.name,
        schema={
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    )


def current_custom_ui_components() -> Mapping[str, CustomUIComponentSpec]:
    """Return active extension-registered custom A2UI components in the current context."""
    return _ACTIVE_CUSTOM_UI_COMPONENTS.get() or {}


@contextmanager
def active_custom_ui_components(
    components: Mapping[str, CustomUIComponentSpec] | None,
) -> Iterator[None]:
    """Bind active plugin-registered custom A2UI components for validation and discovery."""
    token = _ACTIVE_CUSTOM_UI_COMPONENTS.set(dict(components) if components else {})
    try:
        yield
    finally:
        _ACTIVE_CUSTOM_UI_COMPONENTS.reset(token)
