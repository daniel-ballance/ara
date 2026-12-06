"""Unit, API, template, fork, and Hypothesis property tests for Multi-Page Canvases."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import given, settings as hyp_settings, strategies as st
from starlette.testclient import TestClient

from ara.core.canvas import (
    A2UIPayload,
    CanvasError,
    DEFAULT_PAGE_ID,
    ExtensionBinding,
    ThreadSurfaceState,
    TranscriptAnchor,
)
from ara.core.canvas_templates import (
    CanvasTemplatePage,
    CanvasTemplateSpec,
    CanvasTemplateTile,
    dump_canvas_template_yaml,
    export_canvas_state_to_template,
    save_canvas_template_file,
)
from ara.core.plugins import PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore


def _comps(text_path: str = "/headline") -> list[dict[str, Any]]:
    return [
        {"id": "root", "component": "Column", "children": ["h"]},
        {"id": "h", "component": "Text", "text": {"@path": text_path}},
    ]


def _make_runtime(tmp_path: Path) -> AraRuntime:
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel

    agent = Agent(TestModel(custom_output_text="ok"), name="ara")
    return AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(workspace_dir=tmp_path, load_entry_points=False),
        session_store=SessionStore(tmp_path / "sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=True,
    )


def _assert_layout_invariants(state: ThreadSurfaceState) -> None:
    assert len(state.layout.pages) >= 1
    flattened = [iid for p in state.layout.pages for iid in p.order]
    assert state.layout.order == flattened
    assert len(flattened) == len(set(flattened))
    for p in state.layout.pages:
        for iid in p.order:
            rec = state.surfaces[iid]
            assert rec.placement == "canvas"
            assert rec.page_id == p.id


# ── Core Multi-Page Transitions ──────────────────────────────────────────────


def test_render_and_promote_auto_create_pages_and_restore_preserves_page() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    state, c1, t1, _ = state.render_surface(
        surface_id="kpi",
        target="canvas",
        owner_kind="model",
        actor="model",
        title="KPI",
        components=_comps(),
        data_model={"headline": "Overview"},
    )
    assert c1 is not None and c1.reveal_page_id == DEFAULT_PAGE_ID
    assert t1.page_id == DEFAULT_PAGE_ID

    state, c2, t2, _ = state.render_surface(
        surface_id="bench",
        target="canvas",
        owner_kind="model",
        actor="model",
        title="Benchmarks",
        components=_comps(),
        data_model={"headline": "Fast"},
        page_id="metrics",
        page_title="Benchmarks",
    )
    assert c2 is not None and c2.reveal_page_id == "metrics"
    assert t2.page_id == "metrics"
    assert [(p.id, p.title) for p in state.layout.pages] == [
        ("main", "Main"),
        ("metrics", "Benchmarks"),
    ]
    _assert_layout_invariants(state)

    # Promote an inline card directly onto a new page
    state, _, inline_rec, _ = state.render_surface(
        surface_id="note",
        target="inline",
        owner_kind="model",
        actor="model",
        components=_comps(),
        data_model={"headline": "Inline"},
        anchor=TranscriptAnchor(tool_call_id="tc1", ordinal=0, turn_index=0),
    )
    state, c3, promoted, already = state.promote_surface(
        surface_ref=inline_rec.instance_id,
        actor="user",
        page_id="notes",
        page_title="Notes",
    )
    assert already is False
    assert c3 is not None and c3.reveal_page_id == "notes"
    assert promoted.page_id == "notes"
    _assert_layout_invariants(state)

    # Dismiss tile on `metrics` and restore via undo -> must return to `metrics`!
    state, _, _, undo_tok = state.remove_surface(surface_ref=t2.instance_id, actor="user")
    assert undo_tok is not None
    state, c_rest, restored = state.restore_surface(instance_id=t2.instance_id, undo_token=undo_tok)
    assert restored.page_id == "metrics"
    assert c_rest.reveal_page_id == "metrics"
    assert t2.instance_id in state.layout.get_page("metrics").order  # type: ignore[union-attr]
    _assert_layout_invariants(state)


def test_page_crud_move_reorder_and_extension_protection() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    state, _, p2 = state.create_page(title="Second View", actor="user")
    assert p2.id == "second-view"
    state, _, t1, _ = state.render_surface(
        surface_id="tile-1",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_comps(),
        data_model={"headline": "One"},
    )
    # Move tile to page 2
    state, c_mv, moved = state.move_tile_to_page(
        surface_ref=t1.instance_id, target_page_id="second-view", actor="user"
    )
    assert c_mv is not None and c_mv.reveal_page_id == "second-view"
    assert moved.page_id == "second-view"

    # Rename page 2
    state, _, renamed = state.rename_page(page_id="second-view", title="Deep Dive", actor="user")
    assert renamed.title == "Deep Dive"

    # Reorder pages
    state, _ = state.reorder_pages(page_order=["second-view", "main"], actor="user")
    assert [p.id for p in state.layout.pages] == ["second-view", "main"]
    _assert_layout_invariants(state)

    # Put a plugin tile on `second-view`: model cannot remove that page, user migrates ext tile safely
    ext_binding = ExtensionBinding(
        extension_name="checks", runtime_id="rt", ext_instance_uid="u1", generation_id=1
    )
    state, _, ext_tile, _ = state.render_surface(
        surface_id="checks:ci",
        target="canvas",
        owner_kind="extension",
        actor="extension",
        components=_comps(),
        data_model={"headline": "CI"},
        page_id="second-view",
        extension_binding=ext_binding,
    )
    with pytest.raises(CanvasError) as exc_info:
        state.remove_page(page_id="second-view", actor="model")
    assert exc_info.value.code == "not_owner"

    # User removes `second-view` -> model tile retired, extension tile migrated to `main`!
    state, c_rm = state.remove_page(page_id="second-view", actor="user")
    assert c_rm.op == "pages"
    assert [p.id for p in state.layout.pages] == ["main"]
    assert state.surfaces[ext_tile.instance_id].placement == "canvas"
    assert state.surfaces[ext_tile.instance_id].page_id == "main"
    _assert_layout_invariants(state)

    # Cannot remove last page
    with pytest.raises(CanvasError) as exc_last:
        state.remove_page(page_id="main", actor="user")
    assert exc_last.value.code == "cannot_remove_last_page"


def test_turn_checkpoint_fork_preserves_multipage_layout() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    state, _, t1, _ = state.render_surface(
        surface_id="overview",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_comps(),
        data_model={"headline": "T0"},
        page_id="main",
        page_title="Overview",
    )
    state, _, t2, _ = state.render_surface(
        surface_id="chart",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_comps(),
        data_model={"headline": "Charts"},
        page_id="charts",
        page_title="Charts",
    )
    state = state.record_turn_checkpoint(0)

    # Turn 1 adds a 3rd page and moves t2
    state, _, _ = state.create_page(title="Extra", actor="model")
    state, _, _ = state.move_tile_to_page(surface_ref=t2.instance_id, target_page_id="extra", actor="model")
    state = state.record_turn_checkpoint(1)

    fork0 = state.fork_for_thread("fork-0", turn_index=0)
    assert [(p.id, p.title) for p in fork0.layout.pages] == [
        ("main", "Overview"),
        ("charts", "Charts"),
    ]
    assert fork0.surfaces[t1.instance_id].page_id == "main"
    assert fork0.surfaces[t2.instance_id].page_id == "charts"
    _assert_layout_invariants(fork0)


# ── Multi-Page Templates & `mode="new_page"` ─────────────────────────────────


def test_multipage_template_export_apply_and_new_page_mode(tmp_path: Path) -> None:
    spec = CanvasTemplateSpec(
        name="release-suite",
        title="Release Suite",
        pages=[
            CanvasTemplatePage(
                id="overview",
                title="Overview",
                tiles=[
                    CanvasTemplateTile(
                        id="summary",
                        title="Summary",
                        size="wide",
                        components=_comps(),
                        data_model={"headline": "v2.0"},
                    )
                ],
            ),
            CanvasTemplatePage(
                id="checks",
                title="Checks",
                tiles=[
                    CanvasTemplateTile(
                        id="tests",
                        title="Tests",
                        size="compact",
                        components=_comps(),
                        data_model={"headline": "309 passed"},
                    )
                ],
            ),
        ],
    )
    path = save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)
    assert "pages:" in path.read_text(encoding="utf-8")

    async def _run() -> None:
        rt = _make_runtime(tmp_path)
        tid = rt.thread_id
        commit, created, loaded = await rt.apply_canvas_template(tid, name="release-suite", actor="user")
        assert loaded.spec.is_multipage is True
        assert commit.reveal_page_id == "overview"
        assert len(created) == 2
        st_after = rt.get_surface_state(tid)
        assert [(p.id, p.title) for p in st_after.layout.pages] == [
            ("overview", "Overview"),
            ("checks", "Checks"),
        ]
        _assert_layout_invariants(st_after)

        # Export whole multi-page Canvas -> preserves both pages
        exported_all = export_canvas_state_to_template(st_after, name="exported-all")
        assert [p.id for p in exported_all.spec.pages] == ["overview", "checks"]

        # Export single page -> compact single-page `tiles:` template
        exported_one = export_canvas_state_to_template(st_after, name="exported-one", page_id="checks")
        assert not exported_one.spec.pages
        assert [t.id for t in exported_one.spec.tiles] == ["tests"]
        save_canvas_template_file(exported_one.spec, scope="workspace", workspace_dir=tmp_path)

        # Apply single-page template with `mode="new_page"` -> adds 3rd page without touching existing pages!
        commit_np, created_np, _ = await rt.apply_canvas_template(
            tid, name="exported-one", actor="user", mode="new_page"
        )
        assert len(created_np) == 1
        assert commit_np.reveal_page_id == "exported-one"
        st_np = rt.get_surface_state(tid)
        assert [p.id for p in st_np.layout.pages] == ["overview", "checks", "exported-one"]
        _assert_layout_invariants(st_np)

    asyncio.run(_run())


# ── REST Endpoints & Agent `manage_canvas_pages` Tool ────────────────────────


def test_server_multipage_rest_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    rt = _make_runtime(tmp_path)
    app = create_agui_app(rt, serve_web=False)
    tid = rt.thread_id
    assert rt.session_store is not None
    rt.session_store.save(
        session_id=tid,
        messages=[],
        workspace_dir=tmp_path,
        agent_name="ara",
        model="test",
        title="T",
    )

    cap = rt._build_canvas_capability(tid)
    res, _ = asyncio.run(
        cap.on_render(
            surface_id="card-a",
            target="canvas",
            title="Card A",
            components=_comps(),
            data_model={"headline": "A"},
            size="normal",
            after_id=None,
            anchor=None,
            op_id=None,
        )
    )
    assert res.ok and res.instance_id

    with TestClient(app) as client:
        # Create page
        r = client.post(f"/threads/{tid}/surfaces/pages", json={"title": "Analytics"})
        assert r.status_code == 201
        assert r.json()["page"]["id"] == "analytics"

        # Rename page
        r = client.patch(f"/threads/{tid}/surfaces/pages/analytics", json={"title": "Metrics"})
        assert r.status_code == 200
        assert r.json()["page"]["title"] == "Metrics"

        # Move tile onto `analytics`
        r = client.post(
            f"/threads/{tid}/surfaces/{res.instance_id}/move-page",
            json={"targetPageId": "analytics"},
        )
        assert r.status_code == 200
        assert r.json()["pageId"] == "analytics"

        # Reorder pages
        r = client.post(
            f"/threads/{tid}/surfaces/pages/reorder",
            json={"pageOrder": ["analytics", "main"]},
        )
        assert r.status_code == 200
        assert [p["id"] for p in r.json()["commit"]["layout"]["pages"]] == ["analytics", "main"]

        # Delete `main` page
        r = client.delete(f"/threads/{tid}/surfaces/pages/main")
        assert r.status_code == 200
        assert [p["id"] for p in r.json()["commit"]["layout"]["pages"]] == ["analytics"]


def test_agent_manage_canvas_pages_and_slash_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    async def _run() -> None:
        rt = _make_runtime(tmp_path)
        await rt.start()
        try:
            tid = rt.thread_id
            cap = rt._build_canvas_capability(tid)
            assert cap.on_manage_pages is not None

            r1, c1 = await cap.on_manage_pages(action="create", title="Roadmap")
            assert r1.ok is True and r1.page_id == "roadmap"
            assert c1 is not None and c1.reveal_page_id == "roadmap"
            assert "roadmap" in cap.get_manifest()

            events = [ev async for ev in rt.execute_command("/canvas page new Ops")]
            assert any(
                getattr(ev, "name", None) == "ara.canvas.commit"
                and getattr(ev, "value", {}).get("revealPageId") == "ops"
                for ev in events
            )

            list_evs = [ev async for ev in rt.execute_command("/canvas pages")]
            assert any(
                getattr(ev, "name", None) == "ara.notice"
                and "ops" in str(getattr(ev, "value", {}).get("text", ""))
                for ev in list_evs
            )
        finally:
            await rt.aclose()

    asyncio.run(_run())


# ── Hypothesis Property Invariant ────────────────────────────────────────────


@hyp_settings(max_examples=40, deadline=None)
@given(
    page_counts=st.lists(st.integers(min_value=1, max_value=3), min_size=2, max_size=4),
)
def test_property_multipage_invariants_and_yaml_roundtrip(page_counts: list[int]) -> None:
    """Multi-page Canvas maintains strict page/order invariants and round-trips cleanly through YAML."""
    state = ThreadSurfaceState(thread_id="prop")
    idx = 0
    for p_i, n_tiles in enumerate(page_counts):
        pid = f"p{p_i}"
        ptitle = f"Page {p_i}"
        for _ in range(n_tiles):
            state, _, _, _ = state.render_surface(
                surface_id=f"tile-{idx}",
                target="canvas",
                owner_kind="model",
                actor="model",
                title=f"Tile {idx}",
                components=_comps(),
                data_model={"headline": f"val-{idx}"},
                page_id=pid,
                page_title=ptitle,
            )
            idx += 1
        _assert_layout_invariants(state)

    exported = export_canvas_state_to_template(state, name="multi-prop", include_data=True)
    assert len(exported.spec.pages) == len(page_counts)
    reloaded = CanvasTemplateSpec.model_validate(yaml.safe_load(dump_canvas_template_yaml(exported.spec)))

    dst = ThreadSurfaceState(thread_id="dst")
    pages_spec = [
        {
            "id": p.id,
            "title": p.title,
            "tiles": [
                {
                    "surface_id": t.id,
                    "title": t.title,
                    "size": t.size,
                    "components": t.components,
                    "data_model": t.data_model,
                }
                for t in p.tiles
            ],
        }
        for p in reloaded.pages
    ]
    nxt, commit, created = dst.apply_template(pages_spec=pages_spec, owner_kind="model", actor="user", mode="replace")
    assert commit.op == "apply_template"
    assert len(created) == sum(page_counts)
    assert [p.id for p in nxt.layout.pages] == [f"p{i}" for i in range(len(page_counts))]
    assert [len(p.order) for p in nxt.layout.pages] == page_counts
    _assert_layout_invariants(nxt)
