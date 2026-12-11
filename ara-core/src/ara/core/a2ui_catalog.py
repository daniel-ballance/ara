"""Build the agent's A2UI catalog from the SDK, Ara built-ins and active renderer schemas.

Discovery returns compact summaries first. Detailed properties come from the
same catalog used to validate emitted components.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from functools import lru_cache
from typing import Any

lazy from a2ui.core.catalog.functions import FunctionApi, create_function_implementation
from pydantic import BaseModel, Field

lazy from ara.core.a2ui.client_catalog import (
    ClientUICapabilities,
    current_client_ui_capabilities,
    iter_function_calls,
)
lazy from ara.core.a2ui.custom_components import (
    CustomUIComponentSpec,
    build_custom_component_api,
    current_custom_ui_components,
)
lazy from ara.core.a2ui.extended_components import build_extended_component_apis
lazy from ara.core.a2ui.operational_components import build_operational_component_apis
lazy from ara.core.a2ui.schema_summary import summarize_schema_props
from ara.core.a2ui_docs import BUILTIN_COMPONENT_NAMES, _COMPONENT_DOCS, ComponentFidelity, UIComponentCategory, _ComponentDoc
from ara.core.protocol import ARA_CATALOG_ID, BASIC_CATALOG_ID

__all__ = [
    "ARA_CATALOG_ID",
    "BUILTIN_COMPONENT_NAMES",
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
    "get_base_ara_catalog",
    "get_supported_catalogs",
    "resolve_catalog_id",
    "search_ui_components",
    "uses_extended_components",
]

EXTENDED_COMPONENT_NAMES: frozenset[str] = frozenset(doc.name for doc in _COMPONENT_DOCS if doc.catalog == "ara")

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

_FUNC_CALL: dict[str, Any] = {"$ref": "#/$defs/FunctionCall"}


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


@lru_cache(maxsize=2)
def get_base_ara_catalog(*, include_defaults: bool = False) -> Any:
    """Build the shared catalog. Only pre-negotiation clients need bundled visual schemas."""
    from ara.core.a2ui import get_basic_catalog

    basic = get_basic_catalog()
    return basic.derive(
        catalog_id=ARA_CATALOG_ID,
        components=[
            *basic.components.keys(),
            *build_extended_component_apis(include_defaults=include_defaults),
            *build_operational_component_apis(),
        ],
        functions=[*basic.functions.keys(), *_build_extended_function_apis()],
    )


_CUSTOM_CATALOG_CACHE: dict[tuple[tuple[str, str], ...], Any] = {}


def _derive_catalog_with_custom(
    key: tuple[tuple[str, str], ...],
    specs: tuple[CustomUIComponentSpec, ...],
    base: Any,
) -> Any:
    cached = _CUSTOM_CATALOG_CACHE.get(key)
    if cached is not None:
        return cached
    derived = base.derive(
        catalog_id=ARA_CATALOG_ID,
        components=[
            *base.components.keys(),
            *(build_custom_component_api(spec) for spec in specs),
        ],
        functions=list(base.functions.keys()),
    )
    if len(_CUSTOM_CATALOG_CACHE) >= 16:
        _CUSTOM_CATALOG_CACHE.pop(next(iter(_CUSTOM_CATALOG_CACHE)))
    _CUSTOM_CATALOG_CACHE[key] = derived
    return derived


def _resolve_extra_components(
    extra_components: Mapping[str, CustomUIComponentSpec] | None = None,
    *,
    client_capabilities: ClientUICapabilities | None = None,
) -> Mapping[str, CustomUIComponentSpec]:
    caps = (
        client_capabilities
        if client_capabilities is not None
        else current_client_ui_capabilities()
    )
    plugin_extras = (
        extra_components if extra_components is not None else current_custom_ui_components()
    )
    if caps is None:
        return plugin_extras
    client_specs = caps.custom_component_specs()
    if not client_specs:
        return plugin_extras
    if not plugin_extras:
        return client_specs
    # Core plugin schemas take precedence over client-provided specs on name collisions.
    merged: dict[str, CustomUIComponentSpec] = dict(client_specs)
    merged.update(plugin_extras)
    return merged


def get_ara_catalog(
    extra_components: Mapping[str, CustomUIComponentSpec] | None = None,
    *,
    client_capabilities: ClientUICapabilities | None = None,
) -> Any:
    """Return the Ara Extended A2UI v1.0 Catalog merged with active plugin and client components."""
    extras = _resolve_extra_components(extra_components, client_capabilities=client_capabilities)
    caps = client_capabilities or current_client_ui_capabilities()
    include_defaults = caps is None or caps.negotiated is None
    base = get_base_ara_catalog(include_defaults=include_defaults)
    if not extras:
        return base
    ordered = tuple(extras[name] for name in sorted(extras))
    cache_key = (("defaults", str(include_defaults)), *((spec.name, spec.fingerprint()) for spec in ordered))
    return _derive_catalog_with_custom(cache_key, ordered, base)


@lru_cache(maxsize=1)
def _replay_catalogs() -> tuple[Any, ...]:
    from a2ui.core import Catalog
    from ara.core.a2ui_docs import REPLAY_CATALOGS

    return tuple(Catalog.from_json(doc, protocol_version="1.0") for doc in REPLAY_CATALOGS)


def get_supported_catalogs(
    extra_components: Mapping[str, CustomUIComponentSpec] | None = None,
    *,
    client_capabilities: ClientUICapabilities | None = None,
) -> list[Any]:
    """Return all A2UI v1.0 catalogs accepted by Ara validators and renderers."""
    from ara.core.a2ui import get_basic_catalog

    caps = client_capabilities or current_client_ui_capabilities()
    if caps is None or caps.negotiated is None:
        return [get_basic_catalog(), get_ara_catalog(extra_components, client_capabilities=caps), *_replay_catalogs()]
    return [
        get_ara_catalog(extra_components, client_capabilities=caps) if c.catalog_id == ARA_CATALOG_ID else c
        for c in caps.negotiated.catalogs
    ]


def uses_extended_components(
    components: Sequence[Mapping[str, Any]] | None,
    *,
    extra_components: Mapping[str, CustomUIComponentSpec] | None = None,
) -> bool:
    """Return True if any component dict uses an Ara extended, operational, or plugin component."""
    if not components:
        return False
    extras = _resolve_extra_components(extra_components)
    return any(
        isinstance(comp, Mapping)
        and (
            comp.get("component") in EXTENDED_COMPONENT_NAMES
            or comp.get("component") in extras
            or any(name in EXTENDED_FUNCTION_NAMES for name in iter_function_calls(comp))
        )
        for comp in components
    )


def resolve_catalog_id(
    components: Sequence[Mapping[str, Any]] | None,
    *,
    requested: str | None = None,
) -> str:
    """Choose a compatible catalog in renderer order, defaulting to Basic for headless turns."""
    if requested and requested != BASIC_CATALOG_ID:
        return requested
    caps = current_client_ui_capabilities()
    if caps is not None and caps.negotiated is not None:
        # Explicit @catalogId overrides select their own schemas. Respect renderer
        # order among the remaining catalogs that can cover the surface.
        unqualified = [c for c in components or () if isinstance(c, Mapping) and "@catalogId" not in c]
        names = {c["component"] for c in unqualified if isinstance(c.get("component"), str)}
        calls = set(iter_function_calls(unqualified))
        for catalog in get_supported_catalogs(client_capabilities=caps):
            if names.issubset(catalog.components) and calls.issubset(catalog.functions):
                return catalog.catalog_id
        raise ValueError("No active catalog covers these components and functions. Set @catalogId on mixed components.")
    if uses_extended_components(components):
        return ARA_CATALOG_ID
    return requested or BASIC_CATALOG_ID


# ── Progressive Component Discovery Registry ─────────────────────────────────
# `_COMPONENT_DOCS` (static data) lives in `ara.core.a2ui_docs` and is re-exported here.

_DOCS_BY_LOWER: dict[str, _ComponentDoc] = {doc.name.lower(): doc for doc in _COMPONENT_DOCS}


class UIComponentMatch(BaseModel):
    """Compact summary returned by `search_ui_components`."""

    name: str
    category: str
    catalog: str
    summary: str
    fidelity: ComponentFidelity = "full"


class UIComponentSearchResult(BaseModel):
    """Structured return schema for `search_ui_components`."""

    ok: bool = True
    total: int
    client_kind: str | None = None
    categories: list[str] = Field(default_factory=list)
    matches: list[UIComponentMatch] = Field(default_factory=list)
    hint: str | None = None


class UIComponentDetail(BaseModel):
    """Machine-derived schema + example returned by `describe_ui_components`."""

    name: str
    category: str
    catalog: str
    summary: str
    fidelity: ComponentFidelity = "full"
    props: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None
    example: dict[str, Any] | None = None


class UIComponentDescribeResult(BaseModel):
    """Structured return schema for `describe_ui_components`."""

    ok: bool = True
    components: list[UIComponentDetail] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)
    unsupported: list[str] = Field(default_factory=list)


def _custom_catalog_label(extension_name: str) -> str:
    if not extension_name:
        return "plugin"
    if extension_name.startswith("client:"):
        return extension_name
    return f"plugin:{extension_name}"


def _custom_component_docs(
    extra_components: Mapping[str, CustomUIComponentSpec] | None = None,
    *,
    client_capabilities: ClientUICapabilities | None = None,
) -> list[_ComponentDoc]:
    extras = _resolve_extra_components(extra_components, client_capabilities=client_capabilities)
    inline = client_capabilities.negotiated.inline_specs if client_capabilities and client_capabilities.negotiated else {}
    docs: list[_ComponentDoc] = []
    for name in sorted(inline.keys() | extras.keys()):
        if name in extras:
            spec, label = extras[name], _custom_catalog_label(extras[name].extension_name)
        else:
            spec, label = inline[name], "client:inline"
        category = spec.category or "data"
        docs.append(
            _ComponentDoc(
                name=spec.name,
                category=category,
                catalog=label,
                summary=spec.description or f"Registered `{spec.name}` component.",
                keywords=spec.keywords or (spec.name.lower(), category, "custom"),
                notes=spec.notes,
                example=spec.example,
            )
        )
    return docs


def _merge_notes(base_notes: str, client_notes: str) -> str | None:
    if base_notes and client_notes and client_notes not in base_notes:
        return f"{base_notes} Client note: {client_notes}"
    return base_notes or client_notes or None


def _discovery_docs(
    extra_components: Mapping[str, CustomUIComponentSpec] | None,
    caps: ClientUICapabilities | None,
) -> dict[str, _ComponentDoc]:
    """Use the active interface's descriptions, search terms and examples for this turn."""
    docs = dict(_DOCS_BY_LOWER)
    for doc in _custom_component_docs(extra_components, client_capabilities=caps):
        docs[doc.name.lower()] = doc
    for spec in caps.component_specs if caps else ():
        key = spec.name.lower()
        doc = docs.get(key)
        if doc is None or doc.catalog not in ("basic", "ara") or spec.props is not None:
            continue
        docs[key] = replace(
            doc, summary=spec.description or doc.summary, category=spec.category or doc.category,
            keywords=spec.keywords or doc.keywords, example=spec.example or doc.example,
            notes="" if spec.description else doc.notes,
        )
    return docs


def search_ui_components(
    query: str = "",
    *,
    category: str | None = None,
    extra_components: Mapping[str, CustomUIComponentSpec] | None = None,
    client_capabilities: ClientUICapabilities | None = None,
) -> UIComponentSearchResult:
    """Search A2UI components supported by the connected UI (or default catalog when headless)."""
    caps = (
        client_capabilities
        if client_capabilities is not None
        else current_client_ui_capabilities()
    )
    has_filter = caps is not None and caps.has_component_filter()
    supported_lower = caps.supported_names_lower() if has_filter and caps is not None else frozenset()
    client_specs = caps.specs_by_lower() if caps is not None else {}

    cat_filter = category.strip().lower() if isinstance(category, str) and category.strip() else None
    tokens = [tok for tok in query.lower().replace(",", " ").replace("-", " ").split() if tok]
    all_docs = _discovery_docs(extra_components, caps).values()

    scored: list[tuple[int, int, int, _ComponentDoc, ComponentFidelity]] = []
    for idx, doc in enumerate(all_docs):
        lower = doc.name.lower()
        if has_filter and lower not in supported_lower:
            continue
        if cat_filter and doc.category != cat_filter:
            continue
        c_spec = client_specs.get(lower)
        fidelity: ComponentFidelity = c_spec.fidelity if c_spec is not None else "full"
        fid_rank = 0 if fidelity == "full" else 1
        if not tokens:
            scored.append((1, fid_rank, idx, doc, fidelity))
            continue
        haystack_name = lower
        haystack_kw = " ".join(doc.keywords)
        haystack_sum = doc.summary.lower()
        score = 0
        for tok in tokens:
            if tok == haystack_name or tok == doc.category:
                score += 6
            elif tok in haystack_name or tok in doc.keywords:
                score += 4
            elif tok in haystack_kw:
                score += 2
            elif tok in haystack_sum:
                score += 1
        if score > 0:
            scored.append((score, fid_rank, idx, doc, fidelity))

    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    matches = [
        UIComponentMatch(
            name=doc.name,
            category=doc.category,
            catalog=doc.catalog,
            summary=doc.summary,
            fidelity=fidelity,
        )
        for _score, _fid_rank, _idx, doc, fidelity in scored
    ]
    categories = sorted({d.category for d in all_docs if not has_filter or d.name.lower() in supported_lower})
    hint = (
        "Call `describe_ui_components(names=[...])` for exact props and a JSON example before rendering."
        if matches
        else f"No component matched {query!r}. Try a broader query or pass `category` in {categories}."
    )
    return UIComponentSearchResult(
        ok=True,
        total=len(matches),
        client_kind=caps.client_kind if caps is not None else None,
        categories=categories,
        matches=matches,
        hint=hint,
    )


def describe_ui_components(
    names: Sequence[str],
    *,
    extra_components: Mapping[str, CustomUIComponentSpec] | None = None,
    client_capabilities: ClientUICapabilities | None = None,
) -> UIComponentDescribeResult:
    """Return exact machine-derived prop schemas and examples for named A2UI components."""
    caps = (
        client_capabilities
        if client_capabilities is not None
        else current_client_ui_capabilities()
    )
    has_filter = caps is not None and caps.has_component_filter()
    supported_lower = caps.supported_names_lower() if has_filter and caps is not None else frozenset()
    client_specs = caps.specs_by_lower() if caps is not None else {}

    catalog = get_ara_catalog(extra_components, client_capabilities=caps)
    docs_by_lower = _discovery_docs(extra_components, caps)
    details: list[UIComponentDetail] = []
    unknown: list[str] = []
    unsupported: list[str] = []
    seen: set[str] = set()

    for raw_name in names:
        key = raw_name.strip()
        if not key:
            continue
        doc = docs_by_lower.get(key.lower())
        if doc is None:
            unknown.append(key)
            continue
        if doc.name in seen:
            continue
        seen.add(doc.name)
        lower = doc.name.lower()
        if has_filter and lower not in supported_lower:
            unsupported.append(doc.name)
            continue
        owner = caps.negotiated.inline_owner(doc.name) if caps and caps.negotiated and doc.catalog == "client:inline" else None
        api = (owner or catalog).get_component(doc.name)
        schema = api.schema if api is not None and isinstance(api.schema, Mapping) else {}
        c_spec = client_specs.get(lower)
        fidelity: ComponentFidelity = c_spec.fidelity if c_spec is not None else "full"
        merged_notes = _merge_notes(doc.notes, c_spec.notes if c_spec is not None else "")
        details.append(
            UIComponentDetail(
                name=doc.name,
                category=doc.category,
                catalog=doc.catalog,
                summary=doc.summary,
                fidelity=fidelity,
                props=summarize_schema_props(schema),
                notes=merged_notes,
                example=doc.example,
            )
        )

    return UIComponentDescribeResult(
        ok=len(details) > 0 or (not unknown and not unsupported),
        components=details,
        unknown=unknown,
        unsupported=unsupported,
    )
