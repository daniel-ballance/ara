"""A2UI 1.0 negotiation for named catalogs and renderer-defined visual components."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ara.core.a2ui.custom_components import RESERVED_PROP_NAMES
from ara.core.protocol import A2UI_PROTOCOL_VERSION, ARA_CATALOG_ID, BASIC_CATALOG_ID

if TYPE_CHECKING:
    from a2ui.core import CatalogApi

    from ara.core.a2ui.client_catalog import ClientComponentSpec, ClientUICapabilities


def agent_capabilities() -> dict[str, Any]:
    from a2ui.core.schema.v1_0 import A2uiAgentCapabilities

    capabilities = A2uiAgentCapabilities.model_validate({
        A2UI_PROTOCOL_VERSION: {
            "supportedCatalogIds": [BASIC_CATALOG_ID, ARA_CATALOG_ID],
            "acceptsInlineCatalogs": True,
        }
    })
    return capabilities.model_dump(by_alias=True, exclude_none=True)


@dataclass(frozen=True)
class NegotiatedCatalogs:
    catalogs: tuple[CatalogApi, ...]
    inline_specs: dict[str, ClientComponentSpec]

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(c.catalog_id for c in self.catalogs)

    def inline_owner(self, name: str) -> CatalogApi | None:
        if name not in self.inline_specs:
            return None
        return next(c for c in self.catalogs if name in c.components)


def _inline_spec(catalog_id: str, name: str, schema: dict[str, Any]) -> ClientComponentSpec:
    """Project only discovery metadata. The SDK keeps and validates the full original schema."""
    from jsonschema import Draft202012Validator, SchemaError

    from ara.core.a2ui.client_catalog import ClientComponentSpec

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"Invalid schema for {name!r}: {exc.message}") from exc
    properties = schema.get("properties")
    tag = properties.get("component") if isinstance(properties, dict) else None
    if (
        schema.get("type") != "object"
        or not isinstance(properties, dict)
        or not isinstance(tag, dict)
        or tag.get("const") != name
    ):
        raise ValueError(f"Inline component {name!r} must declare its component name as a constant.")
    examples = schema.get("examples")
    example = examples[0] if isinstance(examples, list) and examples else None
    if isinstance(example, dict):
        example = {**example, "component": name, "@catalogId": catalog_id}
    props = properties.keys() - {"id", "component", "weight"}
    if len(props) > 32 or props.intersection(RESERVED_PROP_NAMES) or "" in props:
        raise ValueError("An inline component may declare up to 32 non-reserved properties.")
    return ClientComponentSpec(
        name=name,
        description=schema.get("description", ""),
        example=example,
        category=schema.get("x-ara-category", "data"),
        keywords=schema.get("x-ara-keywords", ()),
        notes=f"Use @catalogId {catalog_id!r} on this component when mixing catalogs. {schema.get('x-ara-notes', '')}",
    )


def _check_refs(node: Any) -> None:
    """Only local pointers can be resolved from an untrusted renderer declaration."""
    if isinstance(node, list):
        for value in node:
            _check_refs(value)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key in ("$ref", "$dynamicRef", "$recursiveRef") and isinstance(value, str) and not value.startswith("#/"):
                raise ValueError("Inline catalogs may only reference local schema definitions.")
            _check_refs(value)


def negotiate(client: ClientUICapabilities) -> NegotiatedCatalogs:
    import json

    from a2ui.core.schema.v1_0 import A2uiRendererCapabilities
    from a2ui.processor import CatalogConfig
    from a2ui.utils.catalog_resolver import resolve_catalogs

    from ara.core.a2ui import get_basic_catalog
    from ara.core.a2ui.client_catalog import MAX_CLIENT_COMPONENT_SPECS, MAX_CLIENT_SCHEMA_BYTES
    from ara.core.a2ui_catalog import get_base_ara_catalog

    raw = client.renderer_capabilities
    if len(json.dumps(raw, separators=(",", ":")).encode()) > MAX_CLIENT_SCHEMA_BYTES:
        raise ValueError("A2UI renderer capabilities exceed the schema budget.")
    renderer = A2uiRendererCapabilities.model_validate(raw)
    if renderer.v1_0 is None:
        raise ValueError("An A2UI 1.0 renderer entry is required.")
    registered = (get_basic_catalog(), get_base_ara_catalog())
    reserved = {c.catalog_id for c in registered}
    protected = {name.lower() for catalog in registered for name in catalog.components} | {"action"}
    names = {s.name.lower() for s in client.component_specs if s.props is not None}
    specs: dict[str, ClientComponentSpec] = {}
    for inline in renderer.v1_0.inline_catalogs or ():
        if len(inline.catalog_id) > 256 or any(ch.isspace() for ch in inline.catalog_id):
            raise ValueError("Inline catalog IDs must be at most 256 characters without whitespace.")
        _check_refs(inline.model_dump(by_alias=True, exclude_none=True))
        if inline.catalog_id in reserved:
            raise ValueError("Inline catalog IDs must be unique and cannot replace registered catalogs.")
        reserved.add(inline.catalog_id)
        if inline.functions or not inline.components:
            raise ValueError("Ara accepts component-only inline catalogs.")
        if inline.protocol_version not in (None, A2UI_PROTOCOL_VERSION):
            raise ValueError("Inline catalogs must target A2UI 1.0.")
        for name, component in inline.components.items():
            if name.strip().lower() in protected:
                raise ValueError(f"An inline catalog cannot replace {name!r} in a registered catalog.")
            if name.strip() != name or name.lower() in names or len(names) >= MAX_CLIENT_COMPONENT_SPECS:
                raise ValueError("Duplicate component or too many renderer component schemas.")
            names.add(name.lower())
            specs[name] = _inline_spec(inline.catalog_id, name, component.model_dump(by_alias=True, exclude_none=True))

    active = resolve_catalogs([CatalogConfig(c) for c in registered], renderer, accepts_inline_catalogs=True)
    if not any(c.catalog_id == ARA_CATALOG_ID for c in active) and client.custom_component_specs():
        raise ValueError("Compact componentSpecs with props require the Ara catalog.")
    return NegotiatedCatalogs(tuple(active), specs)
