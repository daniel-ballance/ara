"""Build `ara-tui`'s advertised `ClientUICapabilities` manifest from live Textual renderers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ara.core.a2ui.client_catalog import ClientComponentSpec, ClientUICapabilities
from ara.core.a2ui.custom_components import CustomUIComponentSpec
from ara.core.protocol import A2UI_PROTOCOL_VERSION, ARA_CATALOG_ID, BASIC_CATALOG_ID
from ara.tui.widgets.a2ui.client_actions import CLIENT_ACTION_CALLS
from ara.tui.widgets.a2ui.renderers import COMPONENT_RENDERERS
from ara.ui_catalog import COMPONENTS, TERMINAL_VISUALS

if TYPE_CHECKING:
    from ara.tui.customizations import TuiCustomizations

_TUI_DEGRADED_SPECS: tuple[ClientComponentSpec, ...] = (
    ClientComponentSpec(
        name="Chart",
        fidelity="degraded",
        notes=(
            "Terminal renders a compact ASCII bar preview of the first series (up to 15 rows); "
            "prefer Table or Metric for multi-series terminal views."
        ),
    ),
    ClientComponentSpec(
        name="GeoMap",
        fidelity="degraded",
        notes=(
            "Terminal renders a text list of up to 12 regions instead of an interactive map; "
            "prefer Table for full regional breakdowns."
        ),
    ),
    ClientComponentSpec(
        name="Diagram",
        fidelity="degraded",
        notes="Terminal renders raw Mermaid source text; keep diagrams concise or use structured Text/Table.",
    ),
    ClientComponentSpec(
        name="Image",
        fidelity="degraded",
        notes="Terminal renders a text label with image description and URL.",
    ),
    ClientComponentSpec(
        name="Video",
        fidelity="degraded",
        notes="Terminal renders a text label with video URL.",
    ),
    ClientComponentSpec(
        name="AudioPlayer",
        fidelity="degraded",
        notes="Terminal renders a text label with audio description and URL.",
    ),
)

_TUI_STANDARD_FUNCTIONS: tuple[str, ...] = (
    "required",
    "regex",
    "length",
    "numeric",
    "email",
    "formatString",
    "formatNumber",
    "formatCurrency",
    "formatDate",
    "pluralize",
    "openUrl",
    "and",
    "or",
    "not",
    "eq",
    "neq",
    *sorted(CLIENT_ACTION_CALLS),
)


def _parse_custom_specs(raw_specs: Mapping[str, Mapping[str, Any]]) -> list[ClientComponentSpec]:
    parsed: list[ClientComponentSpec] = []
    for raw in raw_specs.values():
        try:
            parsed.append(ClientComponentSpec.model_validate(dict(raw)))
        except Exception:
            continue
    return parsed


def tui_custom_component_specs(customizations: TuiCustomizations) -> dict[str, CustomUIComponentSpec]:
    """Return validated `CustomUIComponentSpec`s declared by `.ara/tui/` customizations."""
    out: dict[str, CustomUIComponentSpec] = {}
    for spec in _parse_custom_specs(customizations.a2ui_component_specs):
        converted = spec.to_custom_spec(client_kind="tui")
        if converted is not None:
            out[converted.name] = converted
    return out


def build_tui_capabilities(
    client_id: str,
    customizations: TuiCustomizations,
) -> ClientUICapabilities:
    """Assemble `ara-tui`'s `ClientUICapabilities` directly from active Textual renderers."""
    custom_specs = _parse_custom_specs(customizations.a2ui_component_specs)
    components = [
        *COMPONENT_RENDERERS.keys(),
        *customizations.a2ui_component_names,
        *(spec.name for spec in custom_specs),
    ]
    names = set(components)
    docs = {name: ClientComponentSpec(name=name, **doc) for name, doc in COMPONENTS.items() if name in names}
    for spec in _TUI_DEGRADED_SPECS:
        if spec.name in names:
            docs[spec.name] = (docs.get(spec.name) or spec).model_copy(update={"notes": spec.notes, "fidelity": spec.fidelity})
    active = names - {spec.name for spec in custom_specs if spec.props is not None}
    schemas = {name: schema for name, schema in TERMINAL_VISUALS["components"].items() if name in active}
    visuals = {**TERMINAL_VISUALS, "components": schemas}
    return ClientUICapabilities(
        clientId=client_id,
        clientKind="tui",
        a2uiRendererCapabilities={
            A2UI_PROTOCOL_VERSION: {
                "supportedCatalogIds": [BASIC_CATALOG_ID, ARA_CATALOG_ID],
                "inlineCatalogs": [visuals] if visuals["components"] else [],
            },
        },
        components=tuple(components),
        componentSpecs=(*docs.values(), *custom_specs),
        functions=_TUI_STANDARD_FUNCTIONS,
        features={
            "markdown": True,
            "remoteMedia": False,
            "canvas": True,
            "terminal": True,
        },
    )
