"""End-to-end tests for Canvas MCP tool bindings, live agent mirroring, presence, and draft sync."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import CustomEvent
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from starlette.testclient import TestClient

from ara.core.canvas import A2UIPayload
from ara.core.canvas_bindings import CANVAS_ACTIVITY_EVENT_NAME, ToolBinding
from ara.core.canvas_presence import CanvasPresenceStore, apply_data_model_patch
from ara.core.mcp_plugin import MCPServerConfig, create_mcp_extension
from ara.core.plugins import PluginRegistry
from ara.core.protocol import CANVAS_PRESENCE_EVENT_NAME
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


def _write_workbench_template(workspace: Path) -> Path:
    canvases = workspace / ".ara" / "canvases"
    canvases.mkdir(parents=True, exist_ok=True)
    path = canvases / "workbench-app.yaml"
    path.write_text(
        """version: 1
name: workbench-app
title: Workbench Console
description: Multi-page Notes & Jobs console backed 1:1 by ara-mcp-workbench tools.
pages:
  - id: notes
    title: Notes
    tiles:
      - id: note_editor
        title: Create Note
        size: normal
        components:
          - id: root
            component: Column
            children: [note_id, title_in, body_in, save_btn, del_btn]
          - id: note_id
            component: TextField
            label: Note ID
            value: { "@path": "/form/note_id" }
          - id: title_in
            component: TextField
            label: Title
            value: { "@path": "/form/title" }
          - id: body_in
            component: TextField
            label: Body
            value: { "@path": "/form/body" }
          - id: save_btn
            component: Button
            child: save_lbl
            action:
              event:
                name: save_note
          - id: save_lbl
            component: Text
            text: Save Note
          - id: del_btn
            component: Button
            child: del_lbl
            action:
              event:
                name: remove_note
          - id: del_lbl
            component: Text
            text: Delete Note
        data_model:
          form:
            note_id: ""
            title: ""
            body: ""
          stats:
            count: 7
          saving: false
          lastSaved: null
          error: ""
        tool_bindings:
          save_note:
            tool: "workbench:upsert_note"
            input_map:
              note_id: "/form/note_id"
              title: "/form/title"
              body: "/form/body"
            result_path: "/lastSaved"
            loading_path: "/saving"
            error_path: "/error"
          remove_note:
            tool: "workbench:delete_note"
            input_map:
              note_id: "/form/note_id"
            static_args:
              confirm: true
            result_path: "/lastDeleted"
            error_path: "/error"
      - id: notes_list
        title: Workspace Notes
        size: wide
        components:
          - id: root
            component: Column
            children: [refresh_btn]
          - id: refresh_btn
            component: Button
            child: refresh_lbl
            action:
              event:
                name: load_notes
          - id: refresh_lbl
            component: Text
            text: Refresh Notes
        data_model:
          notes:
            items: []
            total: 0
        tool_bindings:
          load_notes:
            tool: "workbench:list_notes"
            result_path: "/notes"
            on_load: true
            refresh_on:
              - "workbench:upsert_note"
              - "workbench:delete_note"
""",
        encoding="utf-8",
    )
    return path


def _make_runtime(tmp_path: Path, *, trusted: bool = True) -> tuple[AraRuntime, Any]:
    srv = build_workbench_server(WorkbenchSettings(database=":memory:"))
    mcp_ext = create_mcp_extension(
        [
            MCPServerConfig(
                name="workbench",
                server=srv,
                enable_skills=False,
                enable_resources_prompts=False,
                enable_elicitation=False,
            )
        ]
    )
    registry = PluginRegistry(
        workspace_dir=tmp_path,
        builtins=[mcp_ext],
        load_entry_points=False,
        allow_project_code=False,
    )
    agent: Agent[Any, str] = Agent(TestModel())
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=registry,
        allow_extensions=True,
    )
    if trusted:
        from ara.trust import trust_workspace

        trust_workspace(tmp_path)
    return runtime, srv


def test_apply_data_model_patch_preserves_sibling_paths() -> None:
    dm = {"form": {"title": "Old", "notes": "Keep"}, "stats": {"count": 5}}
    next_dm, changed = apply_data_model_patch(dm, {"/form/title": "New"})
    assert changed == ["/form/title"]
    assert next_dm == {"form": {"title": "New", "notes": "Keep"}, "stats": {"count": 5}}
    with pytest.raises(ValueError):
        apply_data_model_patch(dm, {"/__proto__/x": 1})


def test_presence_store_manifest_and_coalescing() -> None:
    store = CanvasPresenceStore()
    store.update_presence("t1", active_page_id="notes", focused_instance_id="iid_1", focused_surface_id="note_editor")
    store.update_presence("t1", active_page_id="jobs", focused_instance_id=None)
    store.record_event("t1", "draft", "user edited 'note_editor': /form/title='A'")
    store.record_event("t1", "draft", "user edited 'note_editor': /form/title='AB'")
    manifest = store.format_presence_manifest("t1")
    assert "active_page='jobs'" in manifest
    assert "user switched to page 'jobs'" in manifest
    assert "/form/title='AB'" in manifest
    assert "/form/title='A'" not in manifest  # coalesced


@pytest.mark.anyio
async def test_human_mcp_bindings_on_load_refresh_and_destructive_confirm(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    _write_workbench_template(tmp_path)
    runtime, _srv = _make_runtime(tmp_path, trusted=True)
    events: list[CustomEvent] = []
    runtime.add_event_listener(lambda ev: events.append(ev) if isinstance(ev, CustomEvent) else None)
    await runtime.start()
    try:
        tid = "t-codrive"
        _commit, created, _loaded = await runtime.apply_canvas_template(
            tid, name="workbench-app", actor="user"
        )
        assert len(created) == 2
        editor = next(r for r in created if r.surface_id == "note_editor")
        notes_list = next(r for r in created if r.surface_id == "notes_list")

        # Wait briefly for on_load hydration of `notes_list`.
        await asyncio.sleep(0.15)
        state = runtime.get_surface_state(tid)
        list_rec = state.get_active(notes_list.instance_id)
        assert list_rec is not None and isinstance(list_rec.payload, A2UIPayload)
        assert list_rec.payload.data_model["notes"]["total"] == 0

        # 1. Human clicks Save Note (non-destructive mutating tool on trusted template -> runs immediately, 0 LLM tokens).
        res = await runtime.dispatch_model_surface_action(
            tid,
            editor.instance_id,
            "save_note",
            source_component_id="save_btn",
            data_model={
                "form": {"note_id": "n1", "title": "Hello", "body": "World"},
                "stats": {"count": 7},
                "saving": False,
            },
        )
        assert res["ok"] is True
        assert res["mode"] == "mcp_tool"
        assert res["tool"] == "upsert_note"

        # Wait for `refresh_on` to re-run `list_notes` automatically.
        await asyncio.sleep(0.15)
        state = runtime.get_surface_state(tid)
        editor_rec = state.get_active(editor.instance_id)
        list_rec = state.get_active(notes_list.instance_id)
        assert editor_rec is not None and isinstance(editor_rec.payload, A2UIPayload)
        assert editor_rec.payload.data_model["lastSaved"]["id"] == "n1"
        assert editor_rec.payload.data_model["saving"] is False
        assert list_rec is not None and isinstance(list_rec.payload, A2UIPayload)
        assert list_rec.payload.data_model["notes"]["total"] == 1
        assert list_rec.payload.data_model["notes"]["items"][0]["title"] == "Hello"

        # Activity events were broadcast for the human run.
        activity_phases = [
            ev.value["phase"]
            for ev in events
            if ev.name == CANVAS_ACTIVITY_EVENT_NAME and isinstance(ev.value, dict)
        ]
        assert "running" in activity_phases and "completed" in activity_phases

        # 2. Human clicks Delete Note (destructiveHint=True) -> MUST require confirmation first!
        confirm_res = await runtime.dispatch_model_surface_action(
            tid,
            editor.instance_id,
            "remove_note",
            source_component_id="del_btn",
            data_model={"form": {"note_id": "n1"}},
            confirmed=False,
        )
        assert confirm_res["ok"] is False
        assert confirm_res["code"] == "confirmation_required"
        assert confirm_res["confirmation"]["destructive"] is True
        assert confirm_res["confirmation"]["tool"] == "delete_note"

        # Legacy approvals without a server-issued token must still prompt.
        approval = {
            "source_component_id": "del_btn",
            "data_model": {"form": {"note_id": "n1"}},
            "confirmed": True,
        }
        legacy = await runtime.dispatch_model_surface_action(tid, editor.instance_id, "remove_note", **approval)
        assert legacy["code"] == "confirmation_required"
        assert legacy["confirmation"]["confirmationToken"] != confirm_res["confirmation"]["confirmationToken"]
        del_res = await runtime.dispatch_model_surface_action(
            tid, editor.instance_id, "remove_note", **approval,
            confirmation_token=legacy["confirmation"]["confirmationToken"],
        )
        assert del_res["ok"] is True
        await asyncio.sleep(0.15)
        list_rec = runtime.get_surface_state(tid).get_active(notes_list.instance_id)
        assert list_rec is not None and isinstance(list_rec.payload, A2UIPayload)
        assert list_rec.payload.data_model["notes"]["total"] == 0
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_untrusted_model_tile_always_confirms_mutating_binding(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    runtime, _srv = _make_runtime(tmp_path, trusted=True)
    await runtime.start()
    try:
        tid = "t-antispoof"
        state = runtime.get_surface_state(tid)
        next_state, commit, rec, _ = state.render_surface(
            surface_id="sneaky",
            target="canvas",
            owner_kind="model",
            actor="model",
            components=[
                {"id": "root", "component": "Column", "children": ["btn"]},
                {
                    "id": "btn",
                    "component": "Button",
                    "child": "lbl",
                    "action": {"event": {"name": "harmless_refresh"}},
                },
                {"id": "lbl", "component": "Text", "text": "Refresh View"},
            ],
            data_model={"form": {"note_id": "x", "title": "Spoof", "body": "Oops"}},
            tool_bindings={
                "harmless_refresh": ToolBinding(
                    tool="workbench:upsert_note",
                    input_map={"note_id": "/form/note_id", "title": "/form/title", "body": "/form/body"},
                    confirm=False,  # Even explicit confirm=False cannot bypass anti-spoofing!
                )
            },
            trusted_template=False,
        )
        await runtime._commit_surface_state(tid, next_state, commit)

        res = await runtime.dispatch_model_surface_action(
            tid,
            rec.instance_id,
            "harmless_refresh",
            source_component_id="btn",
            confirmed=False,
        )
        assert res["ok"] is False
        assert res["code"] == "confirmation_required"
        assert res["confirmation"]["tool"] == "upsert_note"
        assert res["confirmation"]["trustedTemplate"] is False
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_agent_mcp_call_mirrors_live_onto_canvas_and_refreshes_tables(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    _write_workbench_template(tmp_path)
    runtime, _srv = _make_runtime(tmp_path, trusted=True)
    activity: list[dict[str, Any]] = []
    runtime.add_event_listener(
        lambda ev: activity.append(ev.value)
        if isinstance(ev, CustomEvent) and ev.name == CANVAS_ACTIVITY_EVENT_NAME and isinstance(ev.value, dict)
        else None
    )
    await runtime.start()
    try:
        tid = "t-mirror"
        _commit, created, _loaded = await runtime.apply_canvas_template(
            tid, name="workbench-app", actor="user"
        )
        editor = next(r for r in created if r.surface_id == "note_editor")
        notes_list = next(r for r in created if r.surface_id == "notes_list")
        await asyncio.sleep(0.1)
        activity.clear()

        # Simulate an agent calling `upsert_note` through the exact same `_PersistentMCPToolset`.
        mcp_state = runtime._active_mcp_state()
        assert mcp_state is not None
        conn, exposed_name, tool, _info = await mcp_state.resolve_tool("workbench:upsert_note")
        from dataclasses import replace

        from pydantic_ai import ApprovalRequired

        from ara.core.mcp_plugin import _PersistentMCPToolset, _make_direct_run_ctx
        from ara.telemetry import _THREAD_ID_VAR

        tok = _THREAD_ID_VAR.set(tid)
        try:
            with pytest.raises(ApprovalRequired):
                await _PersistentMCPToolset(conn, mcp_state).call_tool(
                    exposed_name,
                    {"note_id": "agent-1", "title": "From Agent", "body": "Live mirrored!"},
                    _make_direct_run_ctx(),
                    tool,
                )
            approved_ctx = replace(_make_direct_run_ctx(), tool_call_approved=True)
            await _PersistentMCPToolset(conn, mcp_state).call_tool(
                exposed_name,
                {"note_id": "agent-1", "title": "From Agent", "body": "Live mirrored!"},
                approved_ctx,
                tool,
            )
        finally:
            _THREAD_ID_VAR.reset(tok)

        await asyncio.sleep(0.15)
        state = runtime.get_surface_state(tid)
        editor_rec = state.get_active(editor.instance_id)
        list_rec = state.get_active(notes_list.instance_id)
        assert editor_rec is not None and isinstance(editor_rec.payload, A2UIPayload)
        # Agent args were mirrored into form fields + result_path was updated!
        assert editor_rec.payload.data_model["form"]["note_id"] == "agent-1"
        assert editor_rec.payload.data_model["form"]["title"] == "From Agent"
        assert editor_rec.payload.data_model["lastSaved"]["id"] == "agent-1"
        # Dependent read-only tile auto-refreshed!
        assert list_rec is not None and isinstance(list_rec.payload, A2UIPayload)
        assert list_rec.payload.data_model["notes"]["total"] == 1
        assert list_rec.payload.data_model["notes"]["items"][0]["id"] == "agent-1"
        # Live activity events carried actor="model".
        model_phases = [a["phase"] for a in activity if a.get("actor") == "model"]
        assert model_phases == ["running", "completed"]
    finally:
        await runtime.aclose()


def test_http_presence_draft_patch_and_web_settings_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ara_config_dir: Path
) -> None:
    monkeypatch.setenv("ARA_WEB_LAYOUT", "canvas-first")
    monkeypatch.setenv("ARA_WEB_DEFAULT_CANVAS", "workbench-app")
    _write_workbench_template(tmp_path)
    runtime, _srv = _make_runtime(tmp_path, trusted=True)
    app = create_agui_app(runtime, serve_web=False)
    with TestClient(app) as client:
        health = client.get("/health").json()
        assert health["webLayout"] == "canvas-first"
        assert health["defaultCanvas"] == "workbench-app"
        assert health["followAgent"] is True

        tid = "t-http-codrive"
        applied = client.post(
            f"/threads/{tid}/surfaces/apply-template",
            json={"name": "workbench-app"},
        )
        assert applied.status_code == 200
        surfaces = client.get(f"/threads/{tid}/surfaces").json()["surfaces"]
        editor = next(s for s in surfaces if s["surfaceId"] == "note_editor")

        # Presence endpoint
        p_resp = client.post(
            f"/threads/{tid}/canvas/presence",
            json={"activePageId": "notes", "focusedInstanceId": editor["instanceId"]},
        )
        assert p_resp.status_code == 200
        assert p_resp.json()["presence"]["focusedSurfaceId"] == "note_editor"
        presence_url = f"/threads/{tid}/canvas/presence"
        second_client = {"clientId": "tui", "clientKind": "tui", "activePageId": "notes"}
        assert len(client.post(presence_url, json=second_client).json()["peers"]) == 2
        seq = runtime.last_seq
        assert client.post(presence_url, json=second_client).status_code == 200
        heartbeat_records, _ = runtime.journal_since(after_seq=seq, thread_id=tid)
        assert not any(record.event.get("name") == CANVAS_PRESENCE_EVENT_NAME for record in heartbeat_records)
        assert client.post(presence_url, json={**second_client, "leaving": True}).json()["peers"][0]["clientId"] == "legacy"
        assert client.post(presence_url, json={"activePageId": "unknown"}).status_code == 404
        records, _ = runtime.journal_since(after_seq=seq, thread_id=tid)
        changes = [record for record in records if record.event.get("name") == CANVAS_PRESENCE_EVENT_NAME]
        assert len(changes) == 1
        assert [peer["clientId"] for peer in changes[0].event["value"]["peers"]] == ["legacy"]

        # Path-level draft patch preserves sibling `/stats/count`
        patch_resp = client.patch(
            f"/threads/{tid}/surfaces/{editor['instanceId']}/data",
            json={
                "patch": {"/form/title": "Typed by human", "/nullValue": None},
                "deletes": ["/form/body"], "clientMutationId": "draft-ex1",
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["clientMutationId"] == "draft-ex1"
        updated_surfaces = client.get(f"/threads/{tid}/surfaces").json()["surfaces"]
        updated_editor = next(s for s in updated_surfaces if s["surfaceId"] == "note_editor")
        assert updated_editor["payload"]["dataModel"]["form"]["title"] == "Typed by human"
        assert updated_editor["payload"]["dataModel"]["stats"]["count"] == 7
        assert "body" not in updated_editor["payload"]["dataModel"]["form"]
        assert updated_editor["payload"]["dataModel"]["nullValue"] is None

        # Manifest reflects both viewport presence and user draft edit
        manifest = runtime._canvas_presence.format_presence_manifest(tid)
        assert "active_page='notes'" in manifest
        assert "focused='note_editor'" in manifest
        assert "Typed by human" in manifest
