"""Unit, API, plugin, and Hypothesis property tests for Declarative Canvas Templates."""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from starlette.testclient import TestClient

from ara.core.canvas import (
    A2UIPayload,
)
from ara.core.canvas_templates import (
    CanvasTemplateSpec,
    CanvasTemplateTile,
    save_canvas_template_file,
)
from ara.core.plugins import Extension, Host, PluginRegistry
from ara.core.server import create_agui_app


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


# ── Schema, Validation & Discovery ───────────────────────────────────────────


def test_runtime_save_apply_roundtrip_and_monty_handler(tmp_path: Path, make_runtime) -> None:
    async def _run() -> None:
        rt = make_runtime(tmp_path, sessions=True)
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


def test_read_only_agent_omits_save_canvas_template_tool(tmp_path: Path, make_runtime) -> None:
    rt_ro = make_runtime(tmp_path, sessions=True, allow_extensions=False)
    cap_ro = rt_ro._build_canvas_capability(rt_ro.thread_id)
    tool_names_ro = set(cap_ro.get_toolset().tools.keys())
    assert "search_canvas_templates" in tool_names_ro
    assert "describe_canvas_template" in tool_names_ro
    assert "apply_canvas_template" in tool_names_ro
    assert "save_canvas_template" not in tool_names_ro

    rt_rw = make_runtime(tmp_path, sessions=True, allow_extensions=True)
    cap_rw = rt_rw._build_canvas_capability(rt_rw.thread_id)
    assert "save_canvas_template" in set(cap_rw.get_toolset().tools.keys())


@pytest.mark.parametrize("kind", ["template", "snapshot"])
def test_plugin_host_apply_canvas_template(tmp_path: Path, make_runtime, asgi_client, kind) -> None:
    async def _run() -> None:
        spec = CanvasTemplateSpec(
            name="deploy-status",
            title="Deploy Status",
            kind=kind,
            tiles=[
                CanvasTemplateTile(
                    id="panel",
                    title="Deploy",
                    size="wide",
                    components=_simple_components("/status", with_button=True),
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
        rt = make_runtime(tmp_path, sessions=True, plugins=reg)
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
            if kind == "snapshot":
                assert rec.frozen
                assert all("action" not in component for component in rec.payload.components)
                async with asgi_client(create_agui_app(rt, serve_web=False)) as client:
                    refused = await client.post("/a2ui/action", json={
                        "threadId": rt.thread_id,
                        "action": {
                            "name": "bump", "surfaceId": rec.surface_id, "sourceComponentId": "btn",
                            "timestamp": "2026-12-03T19:00:00Z", "context": {},
                        },
                    })
                assert refused.status_code == 400 and "Frozen snapshot" in refused.text
        finally:
            await rt.aclose()

    asyncio.run(_run())


def test_core_canvas_slash_command_save_list_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_runtime) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    async def _run() -> None:
        rt = make_runtime(tmp_path, sessions=True)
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


def test_server_canvas_template_rest_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_runtime) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    rt = make_runtime(tmp_path, sessions=True)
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


@pytest.mark.anyio
async def test_template_model_save_preserves_provenance_and_full_trust_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_runtime, ara_config_dir: Path,
) -> None:
    from ara.core.runtime.template_service import ThreadTemplateTools
    from ara.trust import trust_workspace

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ARA_TRUST_PROJECT", raising=False)
    monkeypatch.setenv("ARA_TRUST_PROJECT_MCP", "1")
    workspace = tmp_path / "project"
    workspace.mkdir()
    components = _simple_components(with_button=True)
    components[-1]["action"] = {"event": {"name": "run", "context": {"target": {"@path": "/target"}}}}
    spec = CanvasTemplateSpec(name="human", tiles=[CanvasTemplateTile(
        id="tile", components=components, data_model={"headline": "original", "target": "original"},
        tool_bindings={"run": {"tool": "svc:run", "input_map": {"arg": "/headline"}}},
    )])
    for scope in ("user", "workspace"):
        save_canvas_template_file(
            spec.model_copy(update={"name": f"human-{scope}"}), scope=scope, workspace_dir=workspace,
        )
    runtime = make_runtime(workspace)
    tools = ThreadTemplateTools(runtime, runtime.thread_id)
    try:
        _, records, _ = await runtime.apply_canvas_template(runtime.thread_id, name="human-workspace")
        assert records[0].payload.trusted_template is False
        trust_workspace(workspace)
        _, records, _ = await runtime.apply_canvas_template("trusted", name="human-user")
        assert records[0].payload.trusted_template is True
        _, records, _ = await runtime.apply_canvas_template(
            "model-input", name="human-user", actor="model", data={"headline": "changed"},
        )
        assert records[0].payload.trusted_template is False
        _, records, _ = await runtime.apply_canvas_template(
            "model-context", name="human-workspace", actor="model", data={"target": "changed"},
        )
        assert records[0].payload.trusted_template is False
        _, records, _ = await runtime.apply_canvas_template(
            "model-sibling", name="human-workspace", actor="model", data={"unrelated": "changed"},
        )
        assert records[0].payload.trusted_template is True

        for scope in ("user", "workspace"):
            refused = await tools.save_template(name=f"human-{scope}", scope=scope, overwrite=True)
            assert not refused.ok and refused.code == "already_exists"
            saved = await tools.save_template(name=f"model-{scope}", scope=scope)
            assert saved.ok
            loaded = runtime.get_canvas_template(f"model-{scope}")
            assert loaded.spec.authored_by == "model"
            _, records, _ = await runtime.apply_canvas_template(f"applied-{scope}", name=f"model-{scope}")
            assert records[0].payload.trusted_template is False
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_package_and_user_templates_require_user_provenance(
    tmp_path: Path, make_runtime, monkeypatch: pytest.MonkeyPatch, ara_config_dir: Path,
) -> None:
    from ara.trust import is_workspace_trusted

    workspace = tmp_path / "project"
    workspace.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ARA_TRUST_PROJECT", raising=False)
    assert not is_workspace_trusted(workspace)
    package = tmp_path / "installed" / ".ara" / "canvases"
    monkeypatch.setattr("ara.packages.discover_resource_subdirs", lambda *args, **kwargs: [("example", package)])
    for source, root in (("package", tmp_path / "installed"), ("user", None)):
        for author in ("model", "user"):
            spec = CanvasTemplateSpec(
                name=f"{source}-{author}", authored_by=author,
                tiles=[CanvasTemplateTile(id="tile", components=_simple_components())],
            )
            save_canvas_template_file(spec, scope="user" if root is None else "workspace", workspace_dir=root)
    runtime = make_runtime(workspace)
    try:
        for source in ("package", "user"):
            for author in ("model", "user"):
                name = f"{source}-{author}"
                _, records, loaded = await runtime.apply_canvas_template(name, name=name)
                assert loaded.source == source
                assert records[0].payload.trusted_template is (author == "user")
    finally:
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("feature", ["binding", "handler"])
async def test_http_save_preserves_model_provenance_unless_operator_reviewed(
    feature: str, tmp_path: Path, make_runtime, asgi_client, ara_config_dir: Path,
) -> None:
    from ara.trust import trust_workspace

    trust_workspace(tmp_path)
    runtime = make_runtime(tmp_path)
    thread = runtime.thread_id
    try:
        state, commit, _, _ = runtime.get_surface_state(thread).render_surface(
            surface_id="counter", owner_kind="model", actor="model", target="canvas",
            components=_simple_components(with_button=True), data_model={"count": 1}, **(
                {"tool_bindings": {"bump": {"tool": "svc:bump"}}} if feature == "binding"
                else {"handler_code": _BUMP_HANDLER}
            ),
        )
        await runtime._commit_surface_state(thread, state, commit)
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            url = f"/threads/{thread}/surfaces/save-template"
            for name, reviewed in (("model-save", {}), ("reviewed-save", {"operatorReviewed": True})):
                response = await client.post(url, json={"name": name, **reviewed})
                assert response.status_code == 201, response.text
                _, records, loaded = await runtime.apply_canvas_template(name, name=name)
                assert loaded.spec.authored_by == ("user" if reviewed else "model")
                assert records[0].payload.trusted_template is bool(reviewed)
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_template_save_snapshots_under_surface_lock_then_releases_for_disk_io(
    tmp_path: Path, make_runtime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = make_runtime(tmp_path)
    thread = runtime.thread_id
    writing = asyncio.Event()
    release_write = Event()
    loop = asyncio.get_running_loop()

    def gated_save(*args, **kwargs):
        loop.call_soon_threadsafe(writing.set)
        assert release_write.wait(timeout=5)
        return save_canvas_template_file(*args, **kwargs)

    monkeypatch.setattr("ara.core.canvas_templates.save_canvas_template_file", gated_save)
    save = None
    try:
        async with runtime._canvas.surface_lock(thread):
            save = asyncio.create_task(runtime.save_canvas_template(thread, name="snapshot"))
            await asyncio.sleep(0)
            assert not save.done()
            state, commit, tile, _ = runtime.get_surface_state(thread).render_surface(
                surface_id="tile", owner_kind="model", actor="model", target="canvas",
                components=_simple_components(), data_model={"headline": "snapshot"},
            )
            await runtime._commit_surface_state(thread, state, commit)
        await asyncio.wait_for(writing.wait(), 5)
        await asyncio.wait_for(runtime.user_patch_surface_data(
            thread, tile.instance_id, patch={"/headline": "edited later"},
        ), 5)
        release_write.set()
        assert (await asyncio.wait_for(save, 5))["ok"]
        assert runtime.get_canvas_template("snapshot").spec.tiles[0].data_model == {"headline": "snapshot"}
    finally:
        release_write.set()
        if save is not None:
            await asyncio.gather(save, return_exceptions=True)
        await runtime.aclose()


@pytest.mark.anyio
async def test_only_if_pristine_is_atomic_and_dismissal_does_not_reset_it(
    tmp_path: Path, make_runtime, asgi_client,
) -> None:
    spec = CanvasTemplateSpec(
        name="seed", tiles=[CanvasTemplateTile(id="tile", components=_simple_components())],
    )
    save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)
    runtime = make_runtime(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    commit = runtime._commit_surface_state

    async def gated_commit(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await commit(*args, **kwargs)

    runtime._commit_surface_state = gated_commit
    thread = runtime.thread_id
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            url = f"/threads/{thread}/canvas/templates/apply"
            first = asyncio.create_task(client.post(url, json={"name": "seed", "onlyIfPristine": True}))
            await asyncio.wait_for(entered.wait(), 5)
            second = asyncio.create_task(client.post(url, json={"name": "seed", "onlyIfPristine": True}))
            await asyncio.sleep(0)
            assert not second.done()
            release.set()
            applied, skipped = await asyncio.gather(first, second)
            assert applied.status_code == skipped.status_code == 200
            assert applied.json()["tileCount"] == 1
            reason = {"ok": True, "skipped": True, "reason": "not_pristine"}
            assert skipped.json() == reason
            records = runtime.get_surface_state(thread).active_canvas_records()
            assert len(records) == 1
            await runtime.user_dismiss_surface(thread, records[0].instance_id)
            assert runtime.get_surface_state(thread).active_canvas_records() == []
            assert (await client.post(url, json={"name": "seed", "onlyIfPristine": True})).json() == reason
    finally:
        release.set()
        await runtime.aclose()
