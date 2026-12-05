"""Unit, API, plugin, and Hypothesis property tests for Declarative Canvas Templates."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings as hyp_settings, strategies as st
from starlette.testclient import TestClient

from ara.core.a2ui import A2UICapability, CanvasCapability
from ara.core.canvas import (
    A2UIPayload,
    CanvasError,
    ExtensionBinding,
    MAX_CANVAS_TILES,
    ThreadSurfaceState,
    TranscriptAnchor,
)
from ara.core.canvas_templates import (
    CanvasTemplateError,
    CanvasTemplateSpec,
    CanvasTemplateTile,
    delete_canvas_template_file,
    discover_canvas_templates,
    dump_canvas_template_yaml,
    export_canvas_state_to_template,
    load_canvas_template_file,
    resolve_template_tiles_and_data,
    save_canvas_template_file,
    search_canvas_templates,
)
from ara.core.plugins import Extension, Host, PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore


def _simple_components(text_path: str = "/headline", *, with_button: bool = False) -> list[dict[str, Any]]:
    children = ["heading"]
    comps: list[dict[str, Any]] = [
        {"id": "root", "component": "Column", "children": children},
        {"id": "heading", "component": "Text", "text": {"@path": text_path}},
    ]
    if with_button:
        children.append("btn")
        comps.extend(
            [
                {"id": "btn_label", "component": "Text", "text": "Bump"},
                {
                    "id": "btn",
                    "component": "Button",
                    "child": "btn_label",
                    "action": {"event": {"name": "bump"}},
                },
            ]
        )
    return comps


_BUMP_HANDLER = """\
def handle_action(action, state, context):
    if action == "bump":
        nxt = dict(state)
        nxt["count"] = int(nxt.get("count", 0)) + 1
        return {"data_model": nxt, "message": "Bumped"}
    return None
"""


def _make_runtime(
    tmp_path: Path,
    *,
    allow_extensions: bool = True,
    plugins: PluginRegistry | None = None,
) -> AraRuntime:
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel

    agent = Agent(TestModel(custom_output_text="ok"), name="ara")
    store = SessionStore(tmp_path / "sessions")
    return AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=plugins or PluginRegistry(workspace_dir=tmp_path, load_entry_points=False),
        session_store=store,
        allow_extensions=allow_extensions,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=True,
    )


# ── Schema, Validation & Discovery ───────────────────────────────────────────


def test_soup_to_nuts_template_load_and_validate(tmp_path: Path) -> None:
    canvases_dir = tmp_path / ".ara" / "canvases"
    canvases_dir.mkdir(parents=True)
    spec = CanvasTemplateSpec(
        name="roi-calc",
        title="ROI Calculator",
        description="Interactive soup-to-nuts sizing calculator.",
        tags=["finance", "Calculator"],
        tiles=[
            CanvasTemplateTile(
                id="summary",
                title="Summary",
                size="wide",
                components=_simple_components(with_button=True),
                data_model={"headline": "Ready out of the box", "count": 1},
                handler_code=_BUMP_HANDLER,
            ),
            CanvasTemplateTile(
                id="notes",
                title="Notes",
                size="compact",
                components=_simple_components("/body"),
                data_model={"body": "All defaults baked in."},
            ),
        ],
    )
    saved = save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)
    assert saved == canvases_dir / "roi-calc.yaml"
    yaml_text = saved.read_text(encoding="utf-8")
    # Multiline handler_code must serialize as literal block (`|`) for readability.
    assert "handler_code: |" in yaml_text

    loaded = load_canvas_template_file(saved, source="workspace")
    assert loaded.spec.name == "roi-calc"
    assert loaded.spec.tags == ["finance", "calculator"]
    assert loaded.ready_out_of_box is True
    assert loaded.has_handlers is True
    assert loaded.has_inputs is False


def test_discovery_precedence_and_error_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    ws = tmp_path / "repo"
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    # User template
    user_spec = CanvasTemplateSpec(
        name="board",
        title="User Board",
        tiles=[CanvasTemplateTile(id="t1", components=_simple_components(), data_model={"headline": "user"})],
    )
    save_canvas_template_file(user_spec, scope="user")

    # Workspace template with same name must win precedence
    ws_spec = CanvasTemplateSpec(
        name="board",
        title="Workspace Board",
        tags=["project"],
        tiles=[CanvasTemplateTile(id="t1", components=_simple_components(), data_model={"headline": "ws"})],
    )
    save_canvas_template_file(ws_spec, scope="workspace", workspace_dir=ws)

    # Broken sibling file must be collected as error without breaking valid templates
    bad_file = ws / ".ara" / "canvases" / "broken.yaml"
    bad_file.write_text("version: 1\nname: broken\ntiles:\n  - id: bad\n    components: []\n", encoding="utf-8")

    templates, errors = discover_canvas_templates(ws, include_packages=False)
    assert "board" in templates
    assert templates["board"].source == "workspace"
    assert templates["board"].spec.title == "Workspace Board"
    assert len(errors) == 1
    assert "broken.yaml" in errors[0].source

    hits = search_canvas_templates(templates, query="workspace", tag="project")
    assert [h.name for h in hits] == ["board"]


def test_invalid_template_names_and_monty_syntax_rejected(tmp_path: Path) -> None:
    with pytest.raises(Exception):
        CanvasTemplateSpec(
            name="../escape",
            tiles=[CanvasTemplateTile(id="t1", components=_simple_components())],
        )

    bad_handler = CanvasTemplateSpec(
        name="bad-py",
        tiles=[
            CanvasTemplateTile(
                id="t1",
                components=_simple_components(),
                handler_code="def wrong_name(): pass",
            )
        ],
    )
    with pytest.raises(CanvasError):
        save_canvas_template_file(bad_handler, scope="workspace", workspace_dir=tmp_path)


def test_data_resolution_single_tile_shorthand_and_schema() -> None:
    single = CanvasTemplateSpec(
        name="single-kpi",
        inputs_schema={
            "type": "object",
            "properties": {"headline": {"type": "string"}},
            "required": ["headline"],
        },
        tiles=[
            CanvasTemplateTile(
                id="kpi",
                components=_simple_components(),
                data_model={"headline": "", "nested": {"a": 1, "b": 2}},
            )
        ],
    )
    # Missing required field fails cleanly
    with pytest.raises(CanvasTemplateError) as exc_info:
        resolve_template_tiles_and_data(single, data=None)
    assert exc_info.value.code == "invalid_inputs"

    # Flat shorthand merges deeply onto tile defaults
    resolved = resolve_template_tiles_and_data(
        single,
        data={"headline": "Q4 Revenue", "nested": {"b": 99}},
    )
    assert len(resolved) == 1
    _tile, merged = resolved[0]
    assert merged == {"headline": "Q4 Revenue", "nested": {"a": 1, "b": 99}}

    # Multi-tile template rejects unknown tile ids
    multi = CanvasTemplateSpec(
        name="multi",
        tiles=[
            CanvasTemplateTile(id="a", components=_simple_components()),
            CanvasTemplateTile(id="b", components=_simple_components()),
        ],
    )
    with pytest.raises(CanvasTemplateError) as exc_info:
        resolve_template_tiles_and_data(multi, data={"nonexistent": {"x": 1}})
    assert exc_info.value.code == "invalid_inputs"


# ── Atomic State Machine Apply ───────────────────────────────────────────────


def test_apply_template_replace_preserves_extension_and_inline_surfaces() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    # 1. Existing model Canvas tile
    state, _, old_model, _ = state.render_surface(
        surface_id="old-tile",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "old"},
    )
    # 2. Existing inline card
    state, _, inline_rec, _ = state.render_surface(
        surface_id="inline-card",
        target="inline",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "stay"},
        anchor=TranscriptAnchor(tool_call_id="tc1", ordinal=0, turn_index=0),
    )
    # 3. Existing plugin-owned Canvas tile
    ext_binding = ExtensionBinding(
        extension_name="checks",
        runtime_id="rt1",
        ext_instance_uid="ext1",
        generation_id=1,
    )
    state, _, ext_rec, _ = state.render_surface(
        surface_id="checks:status",
        target="canvas",
        owner_kind="extension",
        actor="extension",
        components=_simple_components(),
        data_model={"headline": "plugin"},
        extension_binding=ext_binding,
    )

    nxt, commit, created = state.apply_template(
        tiles=[
            {
                "id": "overview",
                "title": "Overview",
                "size": "wide",
                "components": _simple_components(),
                "data_model": {"headline": "Fresh"},
            },
            {
                "id": "details",
                "title": "Details",
                "size": "compact",
                "components": _simple_components(),
                "data_model": {"headline": "More"},
            },
        ],
        owner_kind="model",
        actor="user",
        mode="replace",
    )

    assert commit.op == "apply_template"
    assert commit.canvas_rev == state.canvas_rev + 1
    assert len(created) == 2
    assert [r.surface_id for r in created] == ["overview", "details"]
    assert old_model.instance_id not in nxt.surfaces or nxt.surfaces[old_model.instance_id].placement == "removed"
    assert any(
        s.instance_id == old_model.instance_id and s.placement == "removed"
        for s in (commit.surfaces or [])
    )
    assert nxt.surfaces[inline_rec.instance_id].placement == "inline"
    assert nxt.surfaces[ext_rec.instance_id].placement == "canvas"
    assert [r.surface_id for r in nxt.active_canvas_records()] == ["checks:status", "overview", "details"]


def test_apply_template_atomic_rollback_on_failure() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    state, _, existing, _ = state.render_surface(
        surface_id="keep-me",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "intact"},
    )
    before_rev = state.canvas_rev

    # Second tile has invalid A2UI payload -> entire batch must fail without touching `state`.
    with pytest.raises(CanvasError):
        state.apply_template(
            tiles=[
                {"id": "good", "components": _simple_components()},
                {"id": "bad", "components": [{"id": "not_root", "component": "Text", "text": "x"}]},
            ],
            owner_kind="model",
            actor="model",
            mode="replace",
        )
    assert state.canvas_rev == before_rev
    assert state.surfaces[existing.instance_id].placement == "canvas"
    assert [r.surface_id for r in state.active_canvas_records()] == ["keep-me"]


def test_apply_template_append_suffixes_collisions() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    state, _, _, _ = state.render_surface(
        surface_id="summary",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "first"},
    )
    nxt, commit, created = state.apply_template(
        tiles=[
            {"id": "summary", "components": _simple_components(), "data_model": {"headline": "second"}},
            {"id": "summary-2", "components": _simple_components(), "data_model": {"headline": "third"}},
        ],
        owner_kind="model",
        actor="user",
        mode="append",
        on_conflict="suffix",
    )
    assert commit.op == "apply_template"
    assert len({r.surface_id for r in nxt.active_canvas_records()}) == 3
    assert len(created) == 2


# ── Runtime, Agent Tools, Plugin Host & REST Endpoints ───────────────────────


def test_runtime_save_apply_roundtrip_and_monty_handler(tmp_path: Path) -> None:
    async def _run() -> None:
        rt = _make_runtime(tmp_path)
        tid = rt.thread_id
        cap = rt._build_canvas_capability(tid)

        # Render a live interactive tile onto Canvas
        res, _ = await cap.on_render(
            surface_id="counter",
            target="canvas",
            title="Counter",
            components=_simple_components(with_button=True),
            data_model={"headline": "Live", "count": 4},
            size="wide",
            after_id=None,
            anchor=None,
            op_id=None,
            handler_code=_BUMP_HANDLER,
        )
        assert res.ok is True

        # Save it via the agent tool callback
        assert cap.on_save_template is not None
        save_res = await cap.on_save_template(
            name="counter-board",
            title="Counter Board",
            description="Reusable counter",
            scope="workspace",
            include_data=True,
        )
        assert save_res.ok is True
        assert save_res.tile_count == 1
        assert Path(save_res.path).is_file()

        # Manifest now advertises the saved template compactly
        assert "counter-board" in cap.get_manifest()

        # Apply onto a brand-new thread and verify Monty handler still executes!
        tid2 = "thread-fresh"
        commit, created, loaded = await rt.apply_canvas_template(tid2, name="counter-board", actor="user")
        assert commit.op == "apply_template"
        assert loaded.spec.name == "counter-board"
        assert len(created) == 1
        tile = created[0]
        assert isinstance(tile.payload, A2UIPayload)
        assert tile.payload.data_model == {"headline": "Live", "count": 4}
        assert tile.payload.handler_code == _BUMP_HANDLER

        cap2 = rt._build_canvas_capability(tid2)
        assert cap2.on_test_action is not None
        dry = await cap2.on_test_action(surface_id="counter", action="bump")
        assert dry.ok is True
        assert dry.mode == "code"
        assert dry.data_model is not None and dry.data_model["count"] == 5

    asyncio.run(_run())


def test_read_only_agent_omits_save_canvas_template_tool(tmp_path: Path) -> None:
    rt_ro = _make_runtime(tmp_path, allow_extensions=False)
    cap_ro = rt_ro._build_canvas_capability(rt_ro.thread_id)
    tool_names_ro = set(cap_ro.get_toolset().tools.keys())
    assert "search_canvas_templates" in tool_names_ro
    assert "describe_canvas_template" in tool_names_ro
    assert "apply_canvas_template" in tool_names_ro
    assert "save_canvas_template" not in tool_names_ro

    rt_rw = _make_runtime(tmp_path, allow_extensions=True)
    cap_rw = rt_rw._build_canvas_capability(rt_rw.thread_id)
    assert "save_canvas_template" in set(cap_rw.get_toolset().tools.keys())


def test_plugin_host_apply_canvas_template(tmp_path: Path) -> None:
    async def _run() -> None:
        spec = CanvasTemplateSpec(
            name="deploy-status",
            title="Deploy Status",
            tiles=[
                CanvasTemplateTile(
                    id="panel",
                    title="Deploy",
                    size="wide",
                    components=_simple_components("/status"),
                    data_model={"status": "idle"},
                )
            ],
        )
        save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)

        ext = Extension(name="deploy", description="Deploy helper")
        mounted_ids: list[str] = []

        @ext.command("/deploy-board", "Open deploy board")
        async def _open(host: Host[Any], _arg: str) -> None:
            ids = await host.apply_canvas_template("deploy-status", data={"status": "green"})
            mounted_ids.extend(ids)

        reg = PluginRegistry(
            workspace_dir=tmp_path,
            builtins=[ext],
            load_entry_points=False,
        )
        rt = _make_runtime(tmp_path, plugins=reg)
        await rt.start()
        try:
            events = [ev async for ev in rt.execute_command("/deploy-board")]
            assert any(getattr(ev, "name", None) == "ara.canvas.commit" for ev in events)
            assert mounted_ids == ["deploy:panel"]
            rec = rt.get_surface_state(rt.thread_id).get_active("deploy:panel")
            assert rec is not None
            assert rec.owner_kind == "extension"
            assert isinstance(rec.payload, A2UIPayload)
            assert rec.payload.data_model["status"] == "green"
        finally:
            await rt.aclose()

    asyncio.run(_run())


def test_core_canvas_slash_command_save_list_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    async def _run() -> None:
        rt = _make_runtime(tmp_path)
        await rt.start()
        try:
            # Render a tile on Canvas then save via `/canvas save`
            tid = rt.thread_id
            cap = rt._build_canvas_capability(tid)
            res, _ = await cap.on_render(
                surface_id="board-1",
                target="canvas",
                title="Board 1",
                components=_simple_components(),
                data_model={"headline": "Saved via slash"},
                size="normal",
                after_id=None,
                anchor=None,
                op_id=None,
            )
            assert res.ok is True

            save_events = [ev async for ev in rt.execute_command("/canvas save slash-demo")]
            assert any(
                getattr(ev, "name", None) == "ara.notice"
                and "slash-demo" in str(getattr(ev, "value", {}).get("text", ""))
                for ev in save_events
            )

            list_events = [ev async for ev in rt.execute_command("/canvas templates")]
            assert any(
                getattr(ev, "name", None) == "ara.notice"
                and "slash-demo" in str(getattr(ev, "value", {}).get("text", ""))
                for ev in list_events
            )

            open_events = [ev async for ev in rt.execute_command("/canvas open slash-demo")]
            assert any(
                getattr(ev, "name", None) == "ara.canvas.commit"
                and getattr(ev, "value", {}).get("op") == "apply_template"
                for ev in open_events
            )
        finally:
            await rt.aclose()

    asyncio.run(_run())


def test_pkg_check_validates_canvas_templates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ara.packages import check_extensions_isolated

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    spec = CanvasTemplateSpec(
        name="valid-board",
        tiles=[CanvasTemplateTile(id="t1", components=_simple_components())],
    )
    save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)

    report = check_extensions_isolated(tmp_path)
    assert report["ok"] is True
    assert "valid-board" in report.get("canvas_templates", [])

    bad = tmp_path / ".ara" / "canvases" / "broken.yaml"
    bad.write_text("version: 1\nname: broken\ntiles: []\n", encoding="utf-8")
    report2 = check_extensions_isolated(tmp_path)
    assert report2["ok"] is False
    assert any("broken.yaml" in e.get("source", "") for e in report2.get("errors", []))


def test_server_canvas_template_rest_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    rt = _make_runtime(tmp_path)
    app = create_agui_app(rt, serve_web=False)

    # Seed a model-owned tile on a thread
    tid = rt.thread_id
    cap = rt._build_canvas_capability(tid)
    res, _ = asyncio.run(
        cap.on_render(
            surface_id="overview",
            target="canvas",
            title="Overview",
            components=_simple_components(),
            data_model={"headline": "Hello REST"},
            size="wide",
            after_id=None,
            anchor=None,
            op_id=None,
        )
    )
    assert res.ok is True
    # Persist thread so owned_threads middleware recognizes it
    assert rt.session_store is not None
    rt.session_store.save(
        session_id=tid,
        messages=[],
        workspace_dir=tmp_path,
        agent_name="ara",
        model="test",
        title="T",
    )

    with TestClient(app) as client:
        # Initially empty
        r = client.get("/canvases/templates")
        assert r.status_code == 200
        assert r.json()["templates"] == []

        # Save current Canvas as template
        r = client.post(
            f"/threads/{tid}/surfaces/save-template",
            json={
                "name": "my-overview",
                "title": "My Overview",
                "description": "Saved from REST",
                "scope": "workspace",
                "includeData": True,
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["ok"] is True
        assert body["name"] == "my-overview"
        assert body["tileCount"] == 1

        # List & Get detail
        r = client.get("/canvases/templates")
        assert r.status_code == 200
        assert [t["name"] for t in r.json()["templates"]] == ["my-overview"]

        r = client.get("/canvases/templates/my-overview")
        assert r.status_code == 200
        assert r.json()["template"]["readyOutOfBox"] is True

        # Apply to another thread
        tid2 = "second-thread"
        rt.session_store.save(
            session_id=tid2,
            messages=[],
            workspace_dir=tmp_path,
            agent_name="ara",
            model="test",
            title="T2",
        )
        r = client.post(
            f"/threads/{tid2}/surfaces/apply-template",
            json={"name": "my-overview"},
        )
        assert r.status_code == 200
        res = r.json()
        assert res["ok"] is True
        assert res["templateName"] == "my-overview"
        assert res["commit"]["op"] == "apply_template"
        assert len(res["commit"]["surfaces"]) == 1

        # Delete saved template
        r = client.delete("/canvases/templates/my-overview?scope=workspace")
        assert r.status_code == 200
        assert r.json()["deleted"] is True

        r = client.get("/canvases/templates")
        assert r.json()["templates"] == []


# ── Hypothesis Property Invariants ───────────────────────────────────────────


_TILE_SPEC_ST = st.fixed_dictionaries(
    {
        "size": st.sampled_from(["compact", "normal", "wide"]),
        "headline": st.text(min_size=1, max_size=40),
        "count": st.integers(min_value=-1000, max_value=1000),
        "with_handler": st.booleans(),
    }
)


@hyp_settings(max_examples=50, deadline=None)
@given(
    tile_specs=st.lists(_TILE_SPEC_ST, min_size=1, max_size=5),
    include_ext_tile=st.booleans(),
    include_inline_card=st.booleans(),
)
def test_property_export_apply_roundtrip_and_isolation(
    tile_specs: list[dict[str, Any]],
    include_ext_tile: bool,
    include_inline_card: bool,
) -> None:
    """Exporting any model-owned Canvas to YAML and re-applying preserves exact structure & data,
    while replace-mode application never retires extension tiles or inline cards."""
    src = ThreadSurfaceState(thread_id="src")
    for idx, spec in enumerate(tile_specs):
        src, _, _, _ = src.render_surface(
            surface_id=f"tile-{idx}",
            target="canvas",
            owner_kind="model",
            actor="model",
            title=f"Tile {idx}",
            components=_simple_components(with_button=spec["with_handler"]),
            data_model={"headline": spec["headline"], "count": spec["count"]},
            size=spec["size"],
            handler_code=_BUMP_HANDLER if spec["with_handler"] else None,
        )
    if include_ext_tile:
        src, _, _, _ = src.render_surface(
            surface_id="ext:live",
            target="canvas",
            owner_kind="extension",
            actor="extension",
            components=_simple_components(),
            data_model={"headline": "ext"},
            extension_binding=ExtensionBinding(
                extension_name="ext", runtime_id="rt", ext_instance_uid="u1", generation_id=1
            ),
        )
    if include_inline_card:
        src, _, _, _ = src.render_surface(
            surface_id="inline-0",
            target="inline",
            owner_kind="model",
            actor="model",
            components=_simple_components(),
            data_model={"headline": "frozen"},
            anchor=TranscriptAnchor(tool_call_id="tc", ordinal=0, turn_index=0),
        )

    exported = export_canvas_state_to_template(src, name="roundtrip", include_data=True)
    assert len(exported.spec.tiles) == len(tile_specs)
    assert exported.skipped_extension_tiles == (["ext:live"] if include_ext_tile else [])

    # Round-trip through YAML serialization
    import yaml

    parsed = yaml.safe_load(dump_canvas_template_yaml(exported.spec))
    reloaded = CanvasTemplateSpec.model_validate(parsed)

    # Apply onto a destination thread that ALREADY has an extension tile and an inline card
    dst = ThreadSurfaceState(thread_id="dst")
    dst, _, dst_ext, _ = dst.render_surface(
        surface_id="ext:keep",
        target="canvas",
        owner_kind="extension",
        actor="extension",
        components=_simple_components(),
        data_model={"headline": "keep"},
        extension_binding=ExtensionBinding(
            extension_name="ext", runtime_id="rt", ext_instance_uid="u1", generation_id=1
        ),
    )
    dst, _, dst_inline, _ = dst.render_surface(
        surface_id="inline-keep",
        target="inline",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "inline-keep"},
        anchor=TranscriptAnchor(tool_call_id="tc2", ordinal=0, turn_index=0),
    )
    dst, _, dst_old_model, _ = dst.render_surface(
        surface_id="old-model",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "old"},
    )

    tile_inputs = [
        {
            "surface_id": t.id,
            "title": t.title,
            "size": t.size,
            "catalog_id": t.catalog_id,
            "components": t.components,
            "data_model": t.data_model,
            "handler_code": t.handler_code,
            "send_data_model": t.send_data_model,
        }
        for t in reloaded.tiles
    ]
    nxt, commit, created = dst.apply_template(
        tiles=tile_inputs,
        owner_kind="model",
        actor="user",
        mode="replace",
    )

    assert commit.op == "apply_template"
    assert commit.canvas_rev == dst.canvas_rev + 1
    assert nxt.surfaces[dst_ext.instance_id].placement == "canvas"
    assert nxt.surfaces[dst_inline.instance_id].placement == "inline"
    assert (
        dst_old_model.instance_id not in nxt.surfaces
        or nxt.surfaces[dst_old_model.instance_id].placement == "removed"
    )
    assert any(
        s.instance_id == dst_old_model.instance_id and s.placement == "removed"
        for s in (commit.surfaces or [])
    )
    assert len(created) == len(tile_specs)
    for rec, expected in zip(created, tile_specs, strict=True):
        assert rec.size == expected["size"]
        assert isinstance(rec.payload, A2UIPayload)
        assert rec.payload.data_model == {"headline": expected["headline"], "count": expected["count"]}
        assert bool(rec.payload.handler_code) is expected["with_handler"]


def test_delete_canvas_template_file_cleans_up(tmp_path: Path) -> None:
    spec = CanvasTemplateSpec(
        name="temp-board",
        tiles=[CanvasTemplateTile(id="t1", components=_simple_components())],
    )
    path = save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)
    assert path.is_file()
    deleted = delete_canvas_template_file("temp-board", scope="workspace", workspace_dir=tmp_path)
    assert deleted == path
    assert not path.exists()
