"""Tests and Hypothesis property suite for Ara's server-owned Dynamic Canvas."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from ara.core import (
    AraRuntime,
    SessionStore,
)
from ara.core.canvas import (
    A2UIPayload,
    CanvasError,
    ThreadSurfaceState,
)


def _v1_text(text: str, cid: str = "root") -> dict[str, Any]:
    return {"id": cid, "component": "Text", "text": text}


def _v1_column(texts: list[str]) -> list[dict[str, Any]]:
    ids = [f"t{i}" for i in range(len(texts))]
    return [
        {"id": "root", "component": "Column", "children": ids},
        *[{"id": cid, "component": "Text", "text": t} for cid, t in zip(ids, texts, strict=True)],
    ]


def _render_model(state: ThreadSurfaceState, sid: str, **kwargs: Any):
    return state.render_surface(
        surface_id=sid, owner_kind="model", actor="model",
        components=[_v1_text("Safe")], **kwargs,
    )


def test_canvas_tool_error_details_preserved_in_result(tmp_path: Path) -> None:
    """Covers I8: SurfaceToolResult preserves current_content_rev and valid_component_ids on errors."""
    rt = AraRuntime(
        Agent(FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(content="ok")])), name="ara"),
        workspace_dir=tmp_path,
        session_store=SessionStore(tmp_path / "sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    tid = rt.thread_id
    cap = rt._build_canvas_capability(tid)

    async def _run() -> None:
        res1, _ = await cap.on_render(
            surface_id="dash",
            target="canvas",
            title="Dash",
            components=[
                {"id": "root", "component": "Column", "children": ["kpi"]},
                {"id": "kpi", "component": "Text", "text": "1"},
            ],
            size="normal",
            after_id=None,
            anchor=None,
            op_id=None,
        )
        assert res1.ok is True

        # Wrong expected_content_rev -> stale_revision with current_content_rev populated
        res_stale, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=99,
            title=None,
            components=[{"id": "kpi", "component": "Text", "text": "2"}],
            remove_component_ids=None,
        )
        assert res_stale.ok is False
        assert res_stale.code == "stale_revision"
        assert res_stale.current_content_rev == 1

        # Unknown component id in remove_component_ids -> component_not_found with valid_component_ids
        res_bad_id, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=1,
            title=None,
            components=None,
            remove_component_ids=["missing"],
        )
        assert res_bad_id.ok is False
        assert res_bad_id.code == "component_not_found"
        assert set(res_bad_id.valid_component_ids) == {"root", "kpi"}

        # A2UI v1.0 reactive data_model_path update + explicit None deletion
        res_dm_set, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=1,
            title=None,
            data_model_path="/count",
            data_model_value=42,
            has_data_model_path=True,
        )
        assert res_dm_set.ok is True
        assert rt.get_surface_state(tid).get_active("dash").payload.data_model == {"count": 42}

        res_dm_del, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=2,
            title=None,
            data_model_path="/count",
            data_model_value=None,
            has_data_model_path=True,
        )
        assert res_dm_del.ok is True
        assert rt.get_surface_state(tid).get_active("dash").payload.data_model == {}

        # Invalid Basic Catalog payload returns structured CanvasError (`invalid_payload`)
        res_bad_v1, _ = await cap.on_render(
            surface_id="bad-v1",
            target="canvas",
            title="Bad",
            components=[{"id": "root", "component": "NotACatalogWidget"}],
            size="normal",
            after_id=None,
            anchor=None,
            op_id=None,
        )
        assert res_bad_v1.ok is False
        assert res_bad_v1.code == "invalid_payload"

        await rt.aclose()

    asyncio.run(_run())


def test_canvas_component_discovery_tools_are_read_only_for_code_mode(tmp_path: Path) -> None:
    """`search_ui_components` / `describe_ui_components` are the only tagged speculative-safe Canvas tools."""
    runtime = AraRuntime(Agent(), workspace_dir=tmp_path)
    tools = runtime._build_canvas_capability(runtime.thread_id).get_toolset().tools
    assert tools["search_ui_components"].metadata == {"read_only": True}
    assert tools["describe_ui_components"].metadata == {"read_only": True}
    asyncio.run(runtime.aclose())


def test_extended_ara_catalog_validation_promotion_and_discovery(tmp_path: Path) -> None:
    from ara.core.a2ui import (
        ARA_CATALOG_ID,
        BASIC_CATALOG_ID,
        describe_ui_components,
        search_ui_components,
    )

    state = ThreadSurfaceState(thread_id="viz-t1")

    # Basic surface stays BASIC_CATALOG_ID
    state, _, basic_rec, _ = state.render_surface(
        surface_id="basic-tile",
        target="canvas",
        owner_kind="model",
        actor="model",
        title="Basic",
        components=[{"id": "root", "component": "Text", "text": "hello"}],
    )
    assert isinstance(basic_rec.payload, A2UIPayload)
    assert basic_rec.payload.catalog_id == BASIC_CATALOG_ID

    # Updating a basic Canvas tile with an extended component promotes catalog_id cleanly
    state, _, updated_rec = state.update_surface(
        surface_ref="basic-tile",
        actor="model",
        expected_content_rev=1,
        components=[
            {"id": "root", "component": "Column", "children": ["kpi"]},
            {"id": "kpi", "component": "Metric", "label": "EV", "value": "312", "tone": "positive"},
        ],
    )
    assert isinstance(updated_rec.payload, A2UIPayload)
    assert updated_rec.payload.catalog_id == ARA_CATALOG_ID

    # Rendering a full multi-viz surface validates all 7 extended components
    state, _, viz_rec, _ = state.render_surface(
        surface_id="election-dash",
        target="canvas",
        owner_kind="model",
        actor="model",
        size="wide",
        title="2024 Election",
        components=[
            {"id": "root", "component": "Column", "children": ["sb", "map", "ch", "tbl", "cb", "dg"]},
            {
                "id": "sb",
                "component": "SegmentedBar",
                "segments": [
                    {"label": "Trump", "value": 312, "color": "#d64545"},
                    {"label": "Harris", "value": 226, "color": "#3b7ddd"},
                ],
                "total": 538,
                "threshold": 270,
                "thresholdLabel": "270 to win",
            },
            {
                "id": "map",
                "component": "GeoMap",
                "scope": "us-states",
                "mode": "categorical",
                "categories": [{"value": "R", "color": "#d64545"}],
                "data": [{"id": "PA", "category": "R", "value": 19}],
            },
            {
                "id": "ch",
                "component": "Chart",
                "chartType": "horizontalBar",
                "xKey": "candidate",
                "series": [{"key": "votes"}],
                "data": [{"candidate": "Trump", "votes": 77.3}],
            },
            {
                "id": "tbl",
                "component": "Table",
                "columns": [{"key": "state", "label": "State"}, {"key": "ev", "label": "EV", "format": "bar", "max": 54}],
                "rows": [{"state": "PA", "ev": 19}],
            },
            {"id": "cb", "component": "CodeBlock", "code": "print(312)", "language": "python"},
            {"id": "dg", "component": "Diagram", "source": "flowchart LR\n  A --> B"},
        ],
    )
    assert isinstance(viz_rec.payload, A2UIPayload)
    assert viz_rec.payload.catalog_id == ARA_CATALOG_ID

    # Invalid extended enum is rejected cleanly
    with pytest.raises(CanvasError) as bad:
        state.render_surface(
            surface_id="bad-chart",
            target="inline",
            owner_kind="model",
            actor="model",
            components=[
                {
                    "id": "root",
                    "component": "Chart",
                    "chartType": "notAChartType",
                    "xKey": "x",
                    "series": [{"key": "y"}],
                    "data": [],
                }
            ],
        )
    assert bad.value.code == "invalid_payload"

    # Discovery tools find and describe extended components
    search = search_ui_components("choropleth map")
    assert any(m.name == "GeoMap" for m in search.matches)
    described = describe_ui_components(["GeoMap", "SegmentedBar", "MissingWidget"])
    assert [c.name for c in described.components] == ["GeoMap", "SegmentedBar"]
    assert described.unknown == ["MissingWidget"]
    assert "scope" in described.components[0].props

    # Bundled built-in skill exists and is wired into Skills adapter
    from ara._shims.main.skills import build_skills_type

    skills_cap = build_skills_type().from_spec(directories=[str(tmp_path / "empty-skills")], missing_directories="skip")
    assert skills_cap is not None
    assert (Path(__file__).resolve().parents[1] / "src" / "ara" / "skills" / "a2ui-visualizations" / "SKILL.md").is_file()


def test_canvas_annotations_match_tool_side_effects() -> None:
    from ara.core.a2ui.canvas_capability import CanvasCapability

    tools = CanvasCapability(thread_id="catalog", backend=object()).get_toolset().tools
    for name, tool in tools.items():
        assert tool.annotations.read_only is ((tool.metadata or {}).get("read_only") is True), name
    for name in ("update_surface", "remove_surface", "manage_canvas_pages", "apply_canvas_template", "save_canvas_template"):
        assert tools[name].annotations.destructive is True, name
    assert tools["run_query_recipe"].annotations.long_running is True
