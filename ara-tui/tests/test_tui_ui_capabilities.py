"""Behavioral tests for `ara-tui` UI capability advertisement and TUI-owned custom components."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from textual.app import App, ComposeResult
from textual.widgets import Static

from ara.core.a2ui import (
    ARA_CATALOG_ID,
    active_client_ui_capabilities,
    build_create_surface,
    build_update_components,
    build_update_data_model,
)
from ara.core.a2ui_catalog import describe_ui_components, search_ui_components
from ara.core.protocol import BASIC_CATALOG_ID
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.tui.customizations import TuiCustomizations
from ara.tui.models import A2UISurfaceItem
from ara.tui.transport.http import HttpAGUITransport
from ara.tui.transport.local import InProcessAGUITransport
from ara.tui.widgets.a2ui.capabilities import build_tui_capabilities, tui_custom_component_specs
from ara.tui.widgets.a2ui.surface import A2UISurfaceBlock


def test_tui_capabilities_omit_operational_and_discover_tui_custom_specs(tmp_path: Path) -> None:
    tui_dir = tmp_path / "tui"
    tui_dir.mkdir()
    (tui_dir / "spark.py").write_text(
        "from textual.widgets import Static\n"
        "A2UI_COMPONENTS = {\n"
        "    'SparkMeter': lambda comp: Static(f\"SPARK:{comp.get('label')}:{comp.get('level')}\"),\n"
        "}\n"
        "A2UI_COMPONENT_SPECS = {\n"
        "    'SparkMeter': {\n"
        "        'description': 'Compact terminal spark meter.',\n"
        "        'category': 'data',\n"
        "        'props': {'label': {'type': 'string'}, 'level': {'type': 'number'}},\n"
        "        'required': ['label', 'level'],\n"
        "        'keywords': ['spark', 'meter', 'terminal'],\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    cust = TuiCustomizations(tui_dirs=[tui_dir], trust_workspace_override=True)
    cust.reload()

    caps = build_tui_capabilities("tui-client-1", cust)
    assert caps.client_kind == "tui"
    assert caps.negotiated is not None
    assert caps.negotiated.ids == (BASIC_CATALOG_ID, ARA_CATALOG_ID, "urn:ara:tui:visuals:1")
    supported = caps.supported_names_lower()
    assert "table" in supported
    assert "sparkmeter" in supported
    assert "datagrid" not in supported
    assert "logstream" not in supported

    with active_client_ui_capabilities(caps):
        found = search_ui_components("spark meter")
        assert any(m.name == "SparkMeter" and m.catalog == "client:tui" for m in found.matches)
        desc = describe_ui_components(["SparkMeter", "DataGrid", "Chart"])
        assert [c.name for c in desc.components] == ["SparkMeter", "Chart"]
        assert desc.components[1].fidelity == "degraded"
        assert desc.components[1].props["chartType"]["enum"] == ["horizontalBar"]
        assert not search_ui_components("donut").matches
        assert desc.unsupported == ["DataGrid"]


def test_tui_surface_block_renders_pure_tui_custom_component_without_core_plugin(tmp_path: Path) -> None:
    cust = TuiCustomizations(
        extra_components={"SparkMeter": lambda comp: Static(f"SPARK:{comp.get('label')}:{comp.get('level')}")},
        extra_component_specs={
            "SparkMeter": {
                "description": "Terminal spark meter.",
                "props": {"label": {"type": "string"}, "level": {"type": "number"}},
                "required": ["label", "level"],
            }
        },
    )
    cust.reload()

    with active_client_ui_capabilities(build_tui_capabilities("tui-render", cust)):
        ops: list[dict[str, Any]] = [
            build_create_surface("s1", catalog_id=ARA_CATALOG_ID),
            build_update_components(
                "s1",
                components=[{"id": "root", "component": "SparkMeter", "label": "CPU", "level": {"@path": "/cpu"}}],
                catalog_id=ARA_CATALOG_ID,
            ),
            build_update_data_model("s1", value={"cpu": 87}),
        ]
    item = A2UISurfaceItem(id="s1", surface_id="s1", operations=ops, title="Meter")

    class _HostApp(App[None]):
        def compose(self) -> ComposeResult:
            yield A2UISurfaceBlock(
                item,
                custom_renderers=cust.a2ui_components,
                custom_specs=tui_custom_component_specs(cust),
            )

    async def _run() -> None:
        app = _HostApp()
        async with app.run_test():
            block = app.query_one(A2UISurfaceBlock)
            assert block._last_error is None
            texts = [str(w.render()) for w in block.query(Static)]
            assert any("SPARK:CPU:87" in text for text in texts)

    asyncio.run(_run())


def test_tui_local_and_http_transports_register_capabilities(tmp_path: Path) -> None:
    async def _run() -> None:
        cust = TuiCustomizations()
        cust.reload()
        caps = build_tui_capabilities("tui-99", cust)
        payload = caps.model_dump(mode="json", by_alias=True, exclude_none=True)

        runtime = AraRuntime(Agent(TestModel()), workspace_dir=tmp_path, allow_extensions=False)
        await runtime.start()
        try:
            local = InProcessAGUITransport(runtime=runtime)
            await local.register_ui_capabilities(payload)
            assert runtime.ui_capabilities.get("tui-99") is not None

            runtime.ui_capabilities.clear()
            app = create_agui_app(runtime, serve_web=False)
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://ara.test"
            ) as client:
                http_transport = HttpAGUITransport("http://ara.test/ag-ui", client=client)
                await http_transport.register_ui_capabilities(payload)
                stored = runtime.ui_capabilities.get("tui-99")
                assert stored is not None
                assert stored.client_kind == "tui"
        finally:
            await runtime.aclose()

    asyncio.run(_run())
