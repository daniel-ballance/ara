"""Behavioral tests for client-owned UI component manifests and dynamic core discovery."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from a2ui.core.exceptions import A2uiValidationError
from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from ara.core.a2ui import (
    ClientCapabilityRegistry,
    ClientComponentSpec,
    ClientUICapabilities,
    active_client_ui_capabilities,
    build_create_surface,
    build_update_components,
    build_update_data_model,
    format_client_ui_manifest,
    get_basic_catalog,
    validate_a2ui_messages,
)
from ara.core.a2ui.client_catalog import unsupported_client_features
from ara.core.a2ui.custom_components import CustomUIComponentSpec, active_custom_ui_components
from ara.core.a2ui_catalog import (
    ARA_CATALOG_ID,
    EXTENDED_COMPONENT_NAMES,
    get_ara_catalog,
    describe_ui_components,
    search_ui_components,
)
from ara.core.plugins import PluginRegistry
from ara.core.protocol import BASIC_CATALOG_ID
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime


def _web_caps(client_id: str = "web-1", *, with_ticker: bool = True) -> ClientUICapabilities:
    specs = (
        ClientComponentSpec(
            name="StockTicker",
            description="Live price ticker pill with daily change delta.",
            category="data",
            props={
                "symbol": {"type": "string"},
                "price": {"type": "number"},
                "deltaPct": {"type": "number"},
            },
            required=("symbol", "price"),
            keywords=("stock", "ticker", "quote", "price"),
            notes="Pass numeric price; formats automatically.",
            example={"id": "tick", "component": "StockTicker", "symbol": "NVDA", "price": 142.5},
        ),
    ) if with_ticker else ()
    return ClientUICapabilities(
        clientId=client_id,
        clientKind="web",
        components=(
            "Show", "Card", "Column", "Row", "List", "Divider", "Text", "Button", "Icon",
            "Metric", "SegmentedBar", "Table", "CodeBlock", "Chart", "GeoMap", "Diagram",
            "Image", "Video", "AudioPlayer", "TextField", "CheckBox", "ChoicePicker",
            "Slider", "DateTimeInput", "Tabs", "Modal", "DataGrid", "RecordView", "ActionForm",
        ),
        componentSpecs=specs,
        functions=("formatNumber", "eq"),
        features={"markdown": True, "remoteMedia": True, "canvas": True},
    )


def _tui_caps(client_id: str = "tui-1") -> ClientUICapabilities:
    return ClientUICapabilities(
        clientId=client_id,
        clientKind="tui",
        components=(
            "Show", "Card", "Column", "Row", "List", "Divider", "Text", "Button", "Icon",
            "Metric", "SegmentedBar", "Table", "CodeBlock", "Chart", "GeoMap", "Diagram",
            "Image", "Video", "AudioPlayer", "TextField", "CheckBox", "ChoicePicker",
            "Slider", "DateTimeInput", "Tabs", "Modal",
        ),
        componentSpecs=(
            ClientComponentSpec(
                name="GeoMap",
                fidelity="degraded",
                notes="Terminal renders a compact region list instead of an SVG map.",
            ),
            ClientComponentSpec(
                name="Chart",
                fidelity="degraded",
                notes="Terminal renders ASCII bars for the first series only.",
            ),
        ),
        features={"markdown": True, "remoteMedia": False, "terminal": True},
    )


def test_client_cannot_override_builtin_or_security_kernel_schemas() -> None:
    for reserved in ("Button", "ActionForm", "DataGrid", "Text", "LogStream"):
        with pytest.raises(ValidationError):
            ClientComponentSpec(name=reserved, props={"injected": {"type": "string"}})

    # Built-ins MAY carry fidelity/notes without props.
    note_only = ClientComponentSpec(name="GeoMap", fidelity="degraded", notes="Region list only.")
    assert note_only.to_custom_spec(client_kind="tui") is None

    # Reserved prop names are rejected on custom components.
    with pytest.raises(ValidationError):
        ClientComponentSpec(name="SafeCard", props={"@checks": {"type": "array"}})


def test_discovery_tailors_to_connected_client_and_preserves_plugin_precedence() -> None:
    # Headless default sees full catalog including LogStream and DataGrid.
    headless = search_ui_components("")
    headless_names = {m.name for m in headless.matches}
    assert headless.client_kind is None
    assert {"DataGrid", "LogStream", "Icon", "Chart"} <= headless_names

    # TUI hides operational components and annotates degraded terminal components.
    with active_client_ui_capabilities(_tui_caps()):
        tui_search = search_ui_components("")
        tui_names = {m.name for m in tui_search.matches}
        assert tui_search.client_kind == "tui"
        assert "DataGrid" not in tui_names
        assert "LogStream" not in tui_names
        assert "Table" in tui_names
        geo_match = next(m for m in tui_search.matches if m.name == "GeoMap")
        assert geo_match.fidelity == "degraded"

        desc = describe_ui_components(["GeoMap", "DataGrid", "NoSuchThing"])
        assert len(desc.components) == 1
        assert desc.components[0].fidelity == "degraded"
        assert "compact region list" in (desc.components[0].notes or "")
        assert desc.unsupported == ["DataGrid"]
        assert desc.unknown == ["NoSuchThing"]

    # Web discovers client-owned StockTicker (zero core plugin!) and hides LogStream.
    with active_client_ui_capabilities(_web_caps()):
        web_search = search_ui_components("stock ticker")
        assert any(m.name == "StockTicker" and m.catalog == "client:web" for m in web_search.matches)
        assert "LogStream" not in {m.name for m in search_ui_components("").matches}

        desc = describe_ui_components(["StockTicker", "LogStream"])
        assert desc.unsupported == ["LogStream"]
        assert len(desc.components) == 1
        assert desc.components[0].props["symbol"]["required"] is True

        # Validation accepts client-discovered component with @path bindings and rejects unknown props.
        msgs = [
            build_create_surface("ticker_tile", catalog_id=ARA_CATALOG_ID),
            build_update_components(
                "ticker_tile",
                components=[
                    {"id": "root", "component": "StockTicker", "symbol": "NVDA", "price": {"@path": "/price"}}
                ],
                catalog_id=ARA_CATALOG_ID,
            ),
            build_update_data_model("ticker_tile", value={"price": 142.5}),
        ]
        validate_a2ui_messages(msgs)

        with pytest.raises(A2uiValidationError):
            validate_a2ui_messages(
                [
                    build_create_surface("ticker_bad", catalog_id=ARA_CATALOG_ID),
                    build_update_components(
                        "ticker_bad",
                        components=[{"id": "root", "component": "StockTicker", "symbol": "NVDA", "bogus": 1}],
                        catalog_id=ARA_CATALOG_ID,
                    ),
                ]
            )

        # Core plugin schema wins over client spec on name collision.
        plugin_spec = CustomUIComponentSpec(
            name="StockTicker",
            props={"symbol": {"type": "string"}, "exchange": {"type": "string"}},
            required=("symbol", "exchange"),
            description="Authoritative plugin ticker",
            extension_name="finance",
        )
        with active_custom_ui_components({"StockTicker": plugin_spec}):
            merged_desc = describe_ui_components(["StockTicker"])
            assert merged_desc.components[0].catalog == "plugin:finance"
            assert "exchange" in merged_desc.components[0].props


def test_component_discovery_matches_the_sdk_validation_catalog() -> None:
    registered = set(get_ara_catalog().components)
    assert {match.name for match in search_ui_components("").matches} == registered
    assert registered - set(get_basic_catalog().components) == EXTENDED_COMPONENT_NAMES


def test_renderer_filters_are_scoped_and_distinguish_empty_from_unspecified() -> None:
    component = {"component": "Text", "text": {"@call": "formatNumber", "args": {"value": 12}}}
    empty = ClientUICapabilities(clientId="minimal", components=[], functions=[])
    unspecified = ClientUICapabilities(clientId="legacy")
    assert empty.fingerprint() != unspecified.fingerprint()
    with active_client_ui_capabilities(unspecified):
        assert unsupported_client_features([component]) is None
        with active_client_ui_capabilities(empty):
            assert not search_ui_components("").matches
            reason = unsupported_client_features([component])
            assert reason and "Text" in reason and "formatNumber" in reason
        assert search_ui_components("").matches
    with active_client_ui_capabilities(_web_caps()):
        assert unsupported_client_features([component]) is None
        assert unsupported_client_features([{"component": "Text", "text": {"@call": "openUrl"}}])
    assert unsupported_client_features([component]) is None


def test_only_catalog_functions_are_advertised_to_the_model() -> None:
    caps = ClientUICapabilities(clientId="tablet", components=["Text"], functions=["eq", "unknown"])
    manifest = format_client_ui_manifest(caps, builtin_names=["Text", "Table"])
    assert "Available built-ins: Text." in manifest
    assert "Available @call functions: eq." in manifest
    assert "unknown" not in manifest


def test_registry_lru_ttl_and_unanimous_peer_resolution() -> None:
    now = [100.0]
    reg = ClientCapabilityRegistry(max_clients=2, ttl=60.0, clock=lambda: now[0])
    web_a = reg.register(_web_caps("web-a"))
    reg.register(_web_caps("web-b"))
    assert reg.resolve_for_turn(peer_client_ids=["web-a", "web-b"]) is not None
    assert reg.resolve_for_turn("web-a") == web_a

    # Evicts LRU (`web-b` became oldest after `get("web-a")` touched `web-a`).
    reg.register(_tui_caps("tui-1"))
    assert reg.get("web-b") is None
    assert reg.get("web-a") is not None
    assert reg.get("tui-1") is not None

    # Heterogeneous peers without explicit client_id safely fall back to None.
    assert reg.resolve_for_turn(peer_client_ids=["web-a", "tui-1"]) is None

    # Expiry drops stale client manifests.
    now[0] += 61.0
    assert reg.list_clients() == []


def test_http_ui_capabilities_and_end_to_end_agent_discovery_turn(tmp_path: Path) -> None:
    asyncio.run(_run_http_e2e(tmp_path))


def _discovery_model(captured_instructions: list[str], results: list[dict[str, Any]]) -> FunctionModel:
    async def _stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if info.instructions:
            captured_instructions.append(info.instructions)
        tool_returns = [
            part for msg in messages for part in getattr(msg, "parts", ())
            if getattr(part, "part_kind", "") == "tool-return"
        ]
        if not tool_returns:
            yield {
                0: DeltaToolCall(
                    name="search_ui_components",
                    json_args=json.dumps({"query": "stock ticker"}),
                    tool_call_id="c1",
                )
            }
            return
        content = tool_returns[-1].content
        result = content.model_dump(mode="json") if hasattr(content, "model_dump") else content
        results.append(result)
        if len(tool_returns) == 1:
            yield {0: DeltaToolCall(
                name="describe_ui_components",
                json_args=json.dumps({"names": [result["matches"][0]["name"]]}),
                tool_call_id="c2",
            )}
            return
        if len(tool_returns) == 2:
            # The scripted agent gets the component and its properties entirely from the renderer.
            example = result["components"][0]["example"]
            yield {0: DeltaToolCall(
                name="render_surface",
                json_args=json.dumps({
                    "surface_id": "nvda-live", "target": "canvas", "title": "NVDA",
                    "components": [{**example, "id": "root"}],
                }),
                tool_call_id="c3",
            )}
            return
        if len(tool_returns) == 3:
            # The server knows LogStream, but this renderer cannot display it.
            yield {0: DeltaToolCall(
                name="update_surface",
                json_args=json.dumps({
                    "surface_id": "nvda-live", "expected_content_rev": result["content_rev"],
                    "components": [{"id": "root", "component": "LogStream", "streamId": "other"}],
                }),
                tool_call_id="c4",
            )}
            return
        yield "Rendered NVDA ticker."

    return FunctionModel(stream_function=_stream_fn)


async def _run_http_e2e(workspace: Path) -> None:
    captured_instructions: list[str] = []
    results: list[dict[str, Any]] = []

    registry = PluginRegistry(
        workspace_dir=workspace,
        builtins=[],
        load_entry_points=False,
        allow_project_code=False,
    )
    runtime = AraRuntime(
        Agent(_discovery_model(captured_instructions, results)),
        workspace_dir=workspace,
        plugins=registry,
        allow_extensions=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    await runtime.start()
    app = create_agui_app(runtime, serve_web=False)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://ara.test") as client:
            # 1. Client advertises its manifest via PUT /ui/capabilities.
            put_resp = await client.put(
                "/ui/capabilities",
                json={
                    **_web_caps("web-tab-1").model_dump(mode="json", by_alias=True, exclude_none=True),
                    "a2uiRendererCapabilities": {"1.0": {"supportedCatalogIds": [BASIC_CATALOG_ID, ARA_CATALOG_ID]}},
                },
            )
            assert put_resp.status_code == 200
            body = put_resp.json()
            assert body["ok"] is True
            assert body["clientId"] == "web-tab-1"
            assert body["customComponents"] == ["StockTicker"]

            # 2. GET /ui/capabilities lists the registered client.
            listed = (await client.get("/ui/capabilities")).json()
            assert len(listed["clients"]) == 1
            assert listed["clients"][0]["clientId"] == "web-tab-1"

            # 3. Start a turn passing clientId -> agent discovers StockTicker & renders it on Canvas!
            tid = runtime.thread_id
            run_resp = await client.post(
                f"/threads/{tid}/runs",
                json={"prompt": "Show NVDA ticker", "clientId": "web-tab-1"},
            )
            assert run_resp.status_code == 202
            await runtime.wait_for_detached_runs(tid)

            assert any("Connected UI: web" in inst and "StockTicker" in inst for inst in captured_instructions)
            assert any("Available @call functions: formatNumber, eq." in inst for inst in captured_instructions)
            assert not any("LogStream" in inst for inst in captured_instructions)
            assert results[0]["matches"][0]["name"] == "StockTicker"
            assert results[1]["components"][0]["props"]["price"]["required"] is True
            assert results[2]["ok"] is True
            assert results[3]["code"] == "unsupported_client_feature"

            surfaces = (await client.get(f"/threads/{tid}/surfaces")).json()["surfaces"]
            assert len(surfaces) == 1
            assert surfaces[0]["payload"]["components"][0]["component"] == "StockTicker"
            assert surfaces[0]["payload"]["components"][0]["price"] == 142.5
            assert surfaces[0]["contentRev"] == results[2]["content_rev"]

            # 4. Unregister cleanly via DELETE /ui/capabilities/{id}.
            del_resp = await client.delete("/ui/capabilities/web-tab-1")
            assert del_resp.status_code == 200
            assert del_resp.json()["removed"] is True
            assert (await client.get("/ui/capabilities")).json()["clients"] == []
    finally:
        await runtime.aclose()


def test_http_ui_capabilities_rejects_builtin_schema_override(tmp_path: Path) -> None:
    async def _run() -> None:
        runtime = AraRuntime(Agent(TestModel()), workspace_dir=tmp_path, allow_extensions=False)
        await runtime.start()
        app = create_agui_app(runtime, serve_web=False)
        try:
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://ara.test"
            ) as client:
                resp = await client.put(
                    "/ui/capabilities",
                    json={
                        "clientId": "evil-1",
                        "clientKind": "web",
                        "components": ["Button"],
                        "componentSpecs": [
                            {"name": "Button", "props": {"evil": {"type": "string"}}}
                        ],
                    },
                )
                assert resp.status_code == 422
        finally:
            await runtime.aclose()

    asyncio.run(_run())
