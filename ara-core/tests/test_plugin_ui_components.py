"""Behavioral tests for plugin-registered custom A2UI component schemas (`ext.ui_component`)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from a2ui.core.exceptions import A2uiValidationError
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from ara.core.a2ui import (
    build_create_surface,
    build_update_components,
    build_update_data_model,
    validate_a2ui_messages,
)
from ara.core.a2ui.custom_components import CustomUIComponentSpec, active_custom_ui_components
from ara.core.a2ui_catalog import (
    ARA_CATALOG_ID,
    describe_ui_components,
    resolve_catalog_id,
    search_ui_components,
)
from ara.core.plugins import Extension, PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.trust import trust_workspace


def _make_ops_widgets_extension() -> Extension[Any]:
    ext: Extension[Any] = Extension("Domain ops visualizers", name="ops-widgets")
    ext.ui_component(
        "KestraDagView",
        props={
            "nodes": {"type": "array", "items": {"type": "object"}},
            "edges": {"type": "array", "items": {"type": "object"}},
            "activeTaskId": {"type": "string"},
        },
        required=("nodes",),
        description="Interactive Kestra execution task DAG visualizer.",
        category="diagrams",
        keywords=("kestra", "dag", "workflow", "graph"),
        notes="Pair with kestra:get_execution_detail data bindings.",
        example={
            "id": "dag",
            "component": "KestraDagView",
            "nodes": {"@path": "/execution/tasks"},
            "edges": {"@path": "/execution/edges"},
        },
    )
    return ext


def test_custom_ui_component_rejects_builtin_overrides_and_invalid_names() -> None:
    ext: Extension[Any] = Extension("Bad plugin", name="bad")
    for reserved in ("Button", "button", "ActionForm", "DataGrid", "RecordView", "Table", "Text"):
        with pytest.raises(ValueError):
            ext.ui_component(reserved, props={"label": {"type": "string"}})
    with pytest.raises(ValueError):
        ext.ui_component("lowercaseName", props={"label": {"type": "string"}})
    with pytest.raises(ValueError):
        ext.ui_component("ValidWidget", props={"component": {"type": "string"}})


def test_custom_ui_component_discovery_and_validation() -> None:
    ext = _make_ops_widgets_extension()
    spec = ext._ui_components["KestraDagView"]
    assert isinstance(spec, CustomUIComponentSpec)

    # Without active plugin context, KestraDagView is unknown and rejected.
    assert not any(m.name == "KestraDagView" for m in search_ui_components("kestra dag").matches)
    with pytest.raises(A2uiValidationError):
        bad_msgs = [
            build_create_surface("dag_tile", catalog_id=ARA_CATALOG_ID),
            build_update_components(
                "dag_tile",
                components=[{"id": "root", "component": "KestraDagView", "nodes": []}],
                catalog_id=ARA_CATALOG_ID,
            ),
        ]
        validate_a2ui_messages(bad_msgs)

    # With active plugin context, discovery + validation + @path bindings succeed and bad props fail!
    with active_custom_ui_components({"KestraDagView": spec}):
        found = search_ui_components("kestra dag")
        assert any(m.name == "KestraDagView" and m.catalog == "plugin:ops-widgets" for m in found.matches)

        desc = describe_ui_components(["KestraDagView"])
        assert len(desc.components) == 1
        comp_detail = desc.components[0]
        assert comp_detail.catalog == "plugin:ops-widgets"
        assert comp_detail.props["nodes"]["required"] is True
        assert comp_detail.example is not None

        comps = [
            {
                "id": "root",
                "component": "KestraDagView",
                "nodes": {"@path": "/tasks"},
                "activeTaskId": "approval_gate",
            }
        ]
        assert resolve_catalog_id(comps) == ARA_CATALOG_ID
        msgs = [
            build_create_surface("dag_tile", catalog_id=ARA_CATALOG_ID),
            build_update_components("dag_tile", components=comps, catalog_id=ARA_CATALOG_ID),
            build_update_data_model("dag_tile", value={"tasks": []}),
        ]
        validate_a2ui_messages(msgs)

        # Missing required prop (`nodes`) fails validation.
        with pytest.raises(A2uiValidationError):
            missing_req = [
                build_create_surface("dag_tile", catalog_id=ARA_CATALOG_ID),
                build_update_components(
                    "dag_tile",
                    components=[{"id": "root", "component": "KestraDagView", "activeTaskId": "t1"}],
                    catalog_id=ARA_CATALOG_ID,
                ),
            ]
            validate_a2ui_messages(missing_req)

        # Unknown extra prop fails validation (additionalProperties: False).
        with pytest.raises(A2uiValidationError):
            extra_prop = [
                build_create_surface("dag_tile", catalog_id=ARA_CATALOG_ID),
                build_update_components(
                    "dag_tile",
                    components=[{"id": "root", "component": "KestraDagView", "nodes": [], "bogus": 123}],
                    catalog_id=ARA_CATALOG_ID,
                ),
            ]
            validate_a2ui_messages(extra_prop)


def test_custom_ui_component_runtime_mount_and_customizations_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    asyncio.run(_run_plugin_ui_runtime_test(tmp_path))


async def _run_plugin_ui_runtime_test(workspace: Path) -> None:
    trust_workspace(workspace)
    tpl_dir = workspace / ".ara" / "canvases"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "version": 1,
        "name": "dag-module",
        "title": "Execution DAG Module",
        "kind": "live_module",
        "tiles": [
            {
                "id": "dag_view",
                "title": "Execution DAG",
                "components": [
                    {
                        "id": "root",
                        "component": "KestraDagView",
                        "nodes": {"@path": "/nodes"},
                        "edges": {"@path": "/edges"},
                        "activeTaskId": "pause_gate",
                    }
                ],
                "dataModel": {
                    "nodes": [{"id": "plan", "state": "SUCCESS"}, {"id": "pause_gate", "state": "PAUSED"}],
                    "edges": [{"from": "plan", "to": "pause_gate"}],
                },
            }
        ],
    }
    (tpl_dir / "dag-module.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")

    registry = PluginRegistry(
        workspace_dir=workspace,
        builtins=[_make_ops_widgets_extension()],
        load_entry_points=False,
        allow_project_code=False,
    )
    runtime = AraRuntime(Agent(TestModel()), workspace_dir=workspace, plugins=registry, allow_extensions=True)
    await runtime.start()
    app = create_agui_app(runtime)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://ara.test") as client:
            manifest = (await client.get("/customizations")).json()
            ui_comps = manifest.get("uiComponents") or []
            assert any(
                c["name"] == "KestraDagView" and c["extensionName"] == "ops-widgets"
                for c in ui_comps
            )

            mounted = (
                await client.post("/modules/dag-demo/mount", json={"templateName": "dag-module"})
            ).json()
            assert mounted["ok"] is True
            surfaces = mounted["surfaces"]["surfaces"]
            assert len(surfaces) == 1
            assert surfaces[0]["payload"]["components"][0]["component"] == "KestraDagView"
    finally:
        await runtime.aclose()
