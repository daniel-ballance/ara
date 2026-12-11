"""Renderer preferences, turn isolation and validation against the negotiated catalog."""

from typing import Any

import pytest
from a2ui.core.exceptions import A2uiValidationError
from a2ui.core.schema.v1_0 import A2uiAgentCapabilities
from pydantic import ValidationError

from ara.core.a2ui import ClientUICapabilities, ThreadSurfaceStore, active_client_ui_capabilities, build_create_surface
from ara.core.a2ui.client_catalog import unsupported_client_features
from ara.core.a2ui_catalog import describe_ui_components, search_ui_components
from ara.core.canvas.models import CanvasError
from ara.core.canvas.payloads import merge_v1_components
from ara.core.protocol import ARA_CATALOG_ID, BASIC_CATALOG_ID
from ara.core.server import create_agui_app

READINGS = "urn:example:readings"
SAMPLE = {"id": "root", "component": "Reading", "value": 4}
TEXT = {"id": "root", "component": "Text", "text": "Hello"}


def _inline(name: str = "Reading", **schema: Any) -> dict[str, Any]:
    return {
        "catalogId": READINGS,
        "protocolVersion": "1.0",
        "components": {
            name: {
                "type": "object",
                "description": "Display a pressure measurement.",
                "properties": {
                    "id": {"type": "string"},
                    "component": {"const": name},
                    "value": {"type": "number", "minimum": 0, "description": "Pressure in Pa."},
                },
                "required": ["id", "component", "value"],
                "additionalProperties": False,
                "examples": [SAMPLE],
                **schema,
            },
        },
    }


def _payload(*ids: str, inline=()) -> dict[str, Any]:
    return {
        "clientId": "meter",
        "a2uiRendererCapabilities": {"1.0": {"supportedCatalogIds": list(ids), "inlineCatalogs": list(inline)}},
    }


@pytest.mark.anyio
async def test_http_catalog_preference_and_failed_renewal(tmp_path, make_runtime, asgi_client) -> None:
    runtime = make_runtime(tmp_path)
    await runtime.start()
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            path = "/ui/capabilities"
            agent = A2uiAgentCapabilities.model_validate((await client.get(path)).json()["a2uiAgentCapabilities"])
            assert agent.v1_0.accepts_inline_catalogs
            assert agent.v1_0.supported_catalog_ids == [BASIC_CATALOG_ID, ARA_CATALOG_ID]
            result = await client.put(path, json=_payload("urn:unknown", ARA_CATALOG_ID, BASIC_CATALOG_ID))
            assert result.json()["activeCatalogIds"] == [ARA_CATALOG_ID, BASIC_CATALOG_ID]
            for bad in (
                _payload("urn:unknown"),
                _payload(inline=[_inline(required="bad")]),
                {"clientId": "meter", "a2uiRendererCapabilities": {"v0.9": {"supportedCatalogIds": [BASIC_CATALOG_ID]}}},
            ):
                assert (await client.put(path, json=bad)).status_code == 422
            with active_client_ui_capabilities(runtime.ui_capabilities.get("meter")):
                msg = build_create_surface("tile", components=[TEXT])
                assert msg["createSurface"]["catalogId"] == ARA_CATALOG_ID
    finally:
        await runtime.aclose()


def test_basic_renderer_cannot_opt_in_to_ara_by_name() -> None:
    caps = ClientUICapabilities(**_payload(BASIC_CATALOG_ID), components=["Text", "Metric"], functions=["eq"])
    with active_client_ui_capabilities(caps):
        assert [m.name for m in search_ui_components().matches] == ["Text"]
        assert describe_ui_components(["Metric"]).unsupported == ["Metric"]
        assert unsupported_client_features([{"component": "Text", "text": {"@call": "eq"}}]) is not None


def test_inline_discovery_uses_original_schema_only_for_active_renderer() -> None:
    caps = ClientUICapabilities(**_payload(inline=[_inline()]))
    with active_client_ui_capabilities(caps):
        assert [m.name for m in search_ui_components("pressure").matches] == ["Reading"]
        detail = describe_ui_components(["Reading"]).components[0]
        assert detail.example == {**SAMPLE, "@catalogId": READINGS}
        assert detail.props["value"] == {
            "required": True, "type": "number", "minimum": 0, "description": "Pressure in Pa.",
        }
        store = ThreadSurfaceStore()
        msg, = store.create("tile", components=[SAMPLE])
        assert msg["createSurface"]["catalogId"] == READINGS
        update, = store.update_components("tile", components=[{**SAMPLE, "value": 8}])
        assert update["createSurface"]["catalogId"] == READINGS
        for value in (-1, "invalid"):
            with pytest.raises(A2uiValidationError):
                build_create_surface("tile", components=[{**SAMPLE, "value": value}])
    assert describe_ui_components(["Reading"]).unknown == ["Reading"]


def test_mixed_surface_uses_catalog_override_from_discovery() -> None:
    caps = ClientUICapabilities(**_payload(BASIC_CATALOG_ID, inline=[_inline()]))
    with active_client_ui_capabilities(caps):
        column = {"id": "root", "component": "Column", "children": ["sample"]}
        reading = {**describe_ui_components(["Reading"]).components[0].example, "id": "sample"}
        msg = build_create_surface("tile", components=[column, reading])
        assert msg["createSurface"]["catalogId"] == BASIC_CATALOG_ID
        with pytest.raises(A2uiValidationError):
            build_create_surface("tile", components=[column, {**reading, "value": -2}])
        with pytest.raises(CanvasError, match="@catalogId"):
            merge_v1_components(
                [column, reading], upsert_components=[{**SAMPLE, "id": "sample"}],
                surface_id="tile", catalog_id=BASIC_CATALOG_ID,
            )


@pytest.mark.parametrize("inline", [
    [_inline("Button")],
    [{**_inline(), "catalogId": BASIC_CATALOG_ID}],
    [_inline(), _inline()],
    [_inline(), {**_inline(), "catalogId": "urn:duplicate-name"}],
    [_inline(properties={"component": {"const": "Wrong"}})],
    [_inline(**{"$ref": "#/$defs/UnknownType"})],
    [_inline(**{"$ref": "https://example.invalid/schema"})],
    [{**_inline(), "functions": {"invoke": {"type": "object"}}}],
])
def test_bad_inline_catalog_rejected_before_turn(inline) -> None:
    with pytest.raises(ValidationError):
        ClientUICapabilities(**_payload(ARA_CATALOG_ID, inline=inline))


def test_interface_metadata_controls_builtin_discovery_without_changing_schema() -> None:
    caps = ClientUICapabilities(
        **_payload(BASIC_CATALOG_ID), components=["Text"],
        componentSpecs=[{
            "name": "Text", "description": "Plain text on a monochrome display.",
            "keywords": ["monochrome"], "example": TEXT, "notes": "Use short lines.",
        }],
    )
    with active_client_ui_capabilities(caps):
        match, = search_ui_components("monochrome").matches
        detail, = describe_ui_components([match.name]).components
        assert match.summary == detail.summary == "Plain text on a monochrome display."
        assert detail.example == TEXT
        assert detail.notes == "Use short lines."
        assert detail.props["text"]["required"]
    assert not search_ui_components("monochrome").matches


def test_visuals_are_discovered_per_renderer_and_replay_with_their_catalog() -> None:
    from ara.core.a2ui import validate_a2ui_messages
    from ara.ui_catalog import VISUALS

    web = ClientUICapabilities(**_payload(BASIC_CATALOG_ID, ARA_CATALOG_ID, inline=[VISUALS]))
    plain = ClientUICapabilities(**_payload(BASIC_CATALOG_ID, ARA_CATALOG_ID), components=["Text"])
    with active_client_ui_capabilities(web):
        match, = search_ui_components("donut").matches
        detail, = describe_ui_components([match.name]).components
        assert detail.catalog == "client:inline"
        assert "donut" in detail.props["chartType"]["enum"]
        layout = {"id": "root", "component": "Column", "children": ["sample"]}
        chart = {**detail.example, "id": "sample", "chartType": "donut"}
        assert chart["@catalogId"] == VISUALS["catalogId"]
        msg = build_create_surface("chart", components=[layout, chart])
        with pytest.raises(A2uiValidationError):
            build_create_surface("chart", components=[layout, {**chart, "chartType": "invalid"}])
    with active_client_ui_capabilities(plain):
        assert not search_ui_components("donut").matches
        assert not describe_ui_components([match.name]).components
        assert unsupported_client_features([chart])
    validate_a2ui_messages([msg])
