"""End-to-end Phase 2 verification: ModuleSurfaceState, PageState, guarded preview/confirm,
Job Pause->Resume, changed-selection, upstream drift, tainted @page/*, observe mode,
on_change cancellation, visibility-gated changelog refresh, and zero-LLM determinism.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from ara.core.canvas import A2UIPayload
from ara.core.mcp_plugin import MCPServerConfig, create_mcp_extension
from ara.core.mcp_toolset import PushEventMailbox
from ara.core.modules.reactive import ChangeLogCursorPoller
from ara.core.plugins import PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.trust import trust_workspace


class _ForbiddenModel(Model):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    @property
    def model_name(self) -> str:
        return "forbidden-llm"

    @property
    def system(self) -> str:
        return "test"

    async def request(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise AssertionError("LLM provider must not be invoked during Phase 2 deterministic ops.")


@dataclass
class _ReviewState:
    """A controllable Notes and Jobs service for cancellation and revision races."""

    notes: dict[int, dict[str, Any]] = field(default_factory=lambda: {
        i: {"note_id": i, "name": f"Draft {i}", "status": "draft"} for i in range(1, 7)
    })
    changelog: list[dict[str, Any]] = field(default_factory=list)
    list_notes_calls: int = 0
    revision: int = 1
    starts: int = 0
    resumes: int = 0
    jobs: dict[str, str] = field(default_factory=dict)
    detail_gates: dict[int, asyncio.Event] = field(default_factory=dict)
    detail_started: dict[int, asyncio.Event] = field(default_factory=dict)


def _review_server(lab: _ReviewState) -> FastMCP:
    server = FastMCP("review")
    read = {"readOnlyHint": True, "destructiveHint": False}

    @server.tool(annotations=read)
    async def list_notes() -> dict[str, Any]:
        lab.list_notes_calls += 1
        return {"items": list(lab.notes.values())}

    @server.tool(annotations=read)
    async def get_note_detail(note_id: int) -> dict[str, Any]:
        if note_id in lab.detail_gates:
            lab.detail_started[note_id].set()
            await lab.detail_gates[note_id].wait()
        return lab.notes[note_id]

    @server.tool(annotations=read)
    async def list_changelog(limit: int, after_id: int = 0) -> dict[str, Any]:
        return {"items": [c for c in lab.changelog if c["changelog_id"] > after_id][:limit]}

    def digest(inputs: dict[str, Any]) -> str:
        payload = json.dumps([inputs, lab.revision], sort_keys=True).encode()
        return "sha256:" + hashlib.sha256(payload).hexdigest()

    @server.tool(annotations=read)
    async def preview_review(inputs: dict[str, Any]) -> dict[str, Any]:
        return {"plan_digest": digest(inputs), "will_pause": True}

    @server.tool(annotations={"readOnlyHint": False, "destructiveHint": True})
    async def start_review(inputs: dict[str, Any], plan_digest: str, idempotency_key: str) -> dict[str, str]:
        if digest(inputs) != plan_digest:
            raise ToolError("plan_digest_mismatch")
        if idempotency_key not in lab.jobs:
            lab.starts += 1
            lab.jobs[idempotency_key] = "PAUSED"
        return {"job_id": idempotency_key, "state": lab.jobs[idempotency_key]}

    @server.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
    async def resume_review(job_id: str) -> dict[str, bool]:
        if lab.jobs.get(job_id) != "PAUSED":
            raise ToolError("Review is not paused")
        lab.jobs[job_id] = "SUCCESS"
        lab.resumes += 1
        return {"resumed": True}

    return server


def _grid_and_detail_tiles() -> list[dict[str, Any]]:
    return [
        {
            "id": "notes_grid",
            "title": "Notes",
            "size": "wide",
            "components": [
                {
                    "id": "root",
                    "component": "DataGrid",
                    "title": "Selected Notes",
                    "rowKey": "note_id",
                    "selectionMode": "multi",
                    "columns": [
                        {"key": "name", "label": "Name"},
                        {"key": "status", "label": "Status", "format": "badge"},
                    ],
                    "rows": {"@path": "/notes/items"},
                    "selectedIds": {"@path": "/selected"},
                }
            ],
            "dataModel": {"notes": {"items": []}, "selected": []},
            "toolBindings": {
                "load_notes": {
                    "tool": "review:list_notes",
                    "onLoad": True,
                    "resultPath": "/notes",
                    "subscribeOn": [{"server": "review", "event": "changelog", "mode": "refresh"}],
                }
            },
        },
        {
            "id": "note_detail",
            "title": "Note Inspector",
            "components": [
                {
                    "id": "root",
                    "component": "RecordView",
                    "title": "Selected Note",
                    "record": {"@path": "/record"},
                    "sections": [
                        {
                            "title": "Identity",
                            "fields": [
                                {"key": "name", "label": "Name"},
                                {"key": "status", "label": "Status", "format": "badge"},
                            ],
                        }
                    ],
                }
            ],
            "dataModel": {"record": None},
            "toolBindings": {
                "inspect_note": {
                    "tool": "review:get_note_detail",
                    "inputMap": {"note_id": "@page/activeRecord"},
                    "onChange": ["@page/activeRecord"],
                    "resultPath": "/record",
                }
            },
        },
    ]


def _review_action_tile() -> dict[str, Any]:
    return {
        "id": "review_actions",
        "title": "Review Controls",
        "components": [
            {"id": "root", "component": "Column", "children": ["review_form", "resume_btn", "taint_btn"]},
            {
                "id": "review_form",
                "component": "ActionForm",
                "title": "Schedule Review",
                "revision": 1,
                "inputSchema": {
                    "type": "object",
                    "required": ["reason"],
                    "properties": {
                        "target_status": {"type": "string", "enum": ["reviewed", "archived"]},
                        "reason": {"type": "string"},
                    },
                },
                "values": {"@path": "/form"},
                "action": {"event": {"name": "schedule"}},
            },
            {
                "id": "resume_btn",
                "component": "Button",
                "child": "resume_lbl",
                "action": {"event": {"name": "approve_resume"}},
            },
            {"id": "resume_lbl", "component": "Text", "text": "Approve & Resume"},
            {
                "id": "taint_btn",
                "component": "Button",
                "child": "taint_lbl",
                "action": {"event": {"name": "probe_suggested"}},
            },
            {"id": "taint_lbl", "component": "Text", "text": "Inspect Suggested"},
        ],
        "dataModel": {
            "form": {"target_status": "reviewed", "reason": "Prepare for publication"},
            "execution": {},
            "resumed": {},
            "probe": {},
        },
        "toolBindings": {
            "schedule": {
                "tool": "review:start_review",
                "previewTool": "review:preview_review",
                "inputMap": {
                    "inputs.note_ids": "@page/selection",
                    "inputs.target_status": "/form/target_status",
                    "inputs.reason": "/form/reason",
                },
                "resultPath": "/execution",
            },
            "approve_resume": {
                "tool": "review:resume_review",
                "inputMap": {"job_id": "/execution/job_id"},
                "resultPath": "/resumed",
            },
            "probe_suggested": {
                "tool": "review:resume_review",
                "inputMap": {"job_id": "@page/agent/suggested_job_id"},
                "resultPath": "/probe",
            },
        },
    }


def _write_review_module_template(workspace: Path) -> None:
    tpl_dir = workspace / ".ara" / "canvases"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "version": 1,
        "name": "note-review",
        "title": "Note Review",
        "kind": "live_module",
        "description": "Review selected notes.",
        "tiles": [*_grid_and_detail_tiles(), _review_action_tile()],
    }
    (tpl_dir / "note-review.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _make_runtime(workspace: Path, lab: _ReviewState, model: _ForbiddenModel) -> AraRuntime:
    trust_workspace(workspace)
    servers = [
        MCPServerConfig(
            name="review",
            server=_review_server(lab),
            enable_skills=False,
            enable_resources_prompts=False,
            enable_elicitation=False,
        ),
    ]
    registry = PluginRegistry(
        workspace_dir=workspace,
        builtins=[create_mcp_extension(servers)],
        load_entry_points=False,
        allow_project_code=False,
    )
    return AraRuntime(
        Agent(model),
        workspace_dir=workspace,
        plugins=registry,
        allow_extensions=True,
    )


async def _step_isolation_and_on_change(client: httpx2.AsyncClient, lab: _ReviewState) -> None:
    r1 = await client.patch(
        "/scopes/mod:note-review/views/win-1/page-state",
        json={"patch": {"/selection": [1, 2, 3, 4, 5, 6]}, "writer": "user"},
    )
    r2 = await client.patch(
        "/scopes/mod:note-review/views/win-2/page-state",
        json={"patch": {"/selection": [3]}, "writer": "user"},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["pageState"]["data"]["selection"] == [1, 2, 3, 4, 5, 6]
    assert r2.json()["pageState"]["data"]["selection"] == [3]

    lab.detail_gates[1] = asyncio.Event()
    lab.detail_started[1] = asyncio.Event()
    await client.patch(
        "/scopes/mod:note-review/views/win-1/page-state",
        json={"patch": {"/activeRecord": 1}, "writer": "user"},
    )
    await asyncio.wait_for(lab.detail_started[1].wait(), timeout=2.0)
    await client.patch(
        "/scopes/mod:note-review/views/win-1/page-state",
        json={"patch": {"/activeRecord": 2}, "writer": "user"},
    )
    lab.detail_gates[1].set()
    await asyncio.sleep(0.15)
    detail_rec = (await client.get("/modules/note-review/surfaces")).json()["surfaces"]["surfaces"]
    detail_dm = next(s["payload"]["dataModel"] for s in detail_rec if s["surfaceId"] == "note_detail")
    assert detail_dm["record"]["note_id"] == 2
    assert detail_dm["record"]["name"] == "Draft 2"


async def _step_selection_change_and_drift(
    client: httpx2.AsyncClient, lab: _ReviewState, review_id: str,
) -> None:
    preview_resp = (
        await client.post(
            "/modules/note-review/surface-action",
            json={"instanceId": review_id, "actionId": "schedule", "sourceComponentId": "review_form", "viewId": "win-1"},
        )
    ).json()
    assert preview_resp["ok"] is False and preview_resp["code"] == "confirmation_required"
    conf = preview_resp["confirmation"]
    assert conf["planDigest"].startswith("sha256:")
    assert conf["preview"]["will_pause"] is True
    assert conf["args"]["inputs"]["note_ids"] == [1, 2, 3, 4, 5, 6]

    await client.patch(
        "/scopes/mod:note-review/views/win-1/page-state",
        json={"patch": {"/selection": [1, 2, 3, 4, 5]}, "writer": "user"},
    )
    stale_redeem = await client.post(
        "/modules/note-review/surface-action",
        json={
            "instanceId": review_id,
            "actionId": "schedule",
            "sourceComponentId": "review_form",
            "viewId": "win-1",
            "confirmed": True,
            "confirmationToken": conf["confirmationToken"],
            "planDigest": conf["planDigest"],
        },
    )
    stale_body = stale_redeem.json()
    assert stale_body["ok"] is False and stale_body.get("code") == "stale_confirmation" and lab.starts == 0

    await client.patch(
        "/scopes/mod:note-review/views/win-1/page-state",
        json={"patch": {"/selection": [1, 2, 3, 4, 5, 6]}, "writer": "user"},
    )
    drift_preview = (
        await client.post(
            "/modules/note-review/surface-action",
            json={"instanceId": review_id, "actionId": "schedule", "sourceComponentId": "review_form", "viewId": "win-1"},
        )
    ).json()["confirmation"]
    lab.revision = 2
    drift_res = (
        await client.post(
            "/modules/note-review/surface-action",
            json={
                "instanceId": review_id,
                "actionId": "schedule",
                "sourceComponentId": "review_form",
                "viewId": "win-1",
                "confirmed": True,
                "confirmationToken": drift_preview["confirmationToken"],
                "planDigest": drift_preview["planDigest"],
            },
        )
    ).json()
    assert drift_res["ok"] is False
    assert "plan_digest_mismatch" in (drift_res.get("detail") or drift_res.get("error") or "")
    assert lab.starts == 0


async def _step_pause_resume_and_changelog(
    client: httpx2.AsyncClient, runtime: AraRuntime, lab: _ReviewState, review_id: str,
) -> None:
    fresh_conf = (
        await client.post(
            "/modules/note-review/surface-action",
            json={"instanceId": review_id, "actionId": "schedule", "sourceComponentId": "review_form", "viewId": "win-1"},
        )
    ).json()["confirmation"]
    exec_res = (
        await client.post(
            "/modules/note-review/surface-action",
            json={
                "instanceId": review_id,
                "actionId": "schedule",
                "sourceComponentId": "review_form",
                "viewId": "win-1",
                "confirmed": True,
                "confirmationToken": fresh_conf["confirmationToken"],
                "planDigest": fresh_conf["planDigest"],
            },
        )
    ).json()
    assert exec_res["ok"] is True
    assert lab.starts == 1

    dup_redeem = await client.post(
        "/modules/note-review/surface-action",
        json={
            "instanceId": review_id,
            "actionId": "schedule",
            "sourceComponentId": "review_form",
            "viewId": "win-1",
            "confirmed": True,
            "confirmationToken": fresh_conf["confirmationToken"],
            "planDigest": fresh_conf["planDigest"],
        },
    )
    dup_body = dup_redeem.json()
    assert dup_body["ok"] is False and dup_body.get("code") == "stale_confirmation" and lab.starts == 1

    reconnected = (await client.get("/modules/note-review/surfaces")).json()["surfaces"]["surfaces"]
    review_dm = next(s["payload"]["dataModel"] for s in reconnected if s["surfaceId"] == "review_actions")
    assert review_dm["execution"]["state"] == "PAUSED"

    resume_res = (
        await client.post(
            "/modules/note-review/surface-action",
            json={"instanceId": review_id, "actionId": "approve_resume", "sourceComponentId": "resume_btn", "viewId": "win-1"},
        )
    ).json()
    assert resume_res["ok"] is True
    assert lab.resumes == 1
    assert lab.jobs[review_dm["execution"]["job_id"]] == "SUCCESS"
    after_resume = (await client.get("/modules/note-review/surfaces")).json()["surfaces"]["surfaces"]
    after_review_dm = next(s["payload"]["dataModel"] for s in after_resume if s["surfaceId"] == "review_actions")
    assert after_review_dm["resumed"]["resumed"] is True

    lab.notes[1]["status"] = "reviewed"
    lab.changelog.append({"changelog_id": 501, "note_id": 1})
    poller = ChangeLogCursorPoller(
        server_name="review",
        tool_spec="review:list_changelog",
        resolve_mcp_tool=runtime._extensions.resolve_mcp_tool_for_canvas,
        on_event=runtime._modules.subscriptions.on_event,
        is_open=lambda: not runtime._closed,
    )
    before_calls = lab.list_notes_calls
    entries = await poller.poll_once()
    assert len(entries) == 1 and poller.cursor == 501
    assert ("mod:note-review", "main") in runtime._modules.subscriptions.dirty_pages()
    assert lab.list_notes_calls == before_calls

    await client.post(
        "/modules/note-review/presence",
        json={"clientId": "web-1", "clientKind": "web", "activePageId": "main", "leaving": False},
    )
    await runtime._modules.subscriptions.flush_pending()
    assert lab.list_notes_calls == before_calls + 1
    refreshed = (await client.get("/modules/note-review/surfaces")).json()["surfaces"]["surfaces"]
    grid_items = next(s["payload"]["dataModel"]["notes"]["items"] for s in refreshed if s["surfaceId"] == "notes_grid")
    assert next(d for d in grid_items if d["note_id"] == 1)["status"] == "reviewed"


def test_phase2_exit_proof_guarded_workflow_and_live_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    asyncio.run(_run_phase2_exit_proof(tmp_path))


async def _run_phase2_exit_proof(workspace: Path) -> None:
    _write_review_module_template(workspace)
    lab = _ReviewState()
    model = _ForbiddenModel()
    runtime = _make_runtime(workspace, lab, model)
    await runtime.start()
    app = create_agui_app(runtime)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://ara.test") as client:
            mounted = (
                await client.post(
                    "/modules/note-review/mount",
                    json={"templateName": "note-review", "waitForHydration": True},
                )
            ).json()
            assert mounted["ok"] is True and mounted["module"]["scopeId"] == "mod:note-review"
            surfaces = {s["surfaceId"]: s for s in mounted["surfaces"]["surfaces"]}
            assert all(s["ownerKind"] == "module" for s in surfaces.values())
            assert len(surfaces["notes_grid"]["payload"]["dataModel"]["notes"]["items"]) == 6
            review_id = surfaces["review_actions"]["instanceId"]

            await _step_isolation_and_on_change(client, lab)
            await _step_selection_change_and_drift(client, lab, review_id)
            await _step_pause_resume_and_changelog(client, runtime, lab, review_id)
            assert model.calls == 0
    finally:
        await runtime.aclose()


def test_phase2_taint_single_writer_observe_mode_and_mirroring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    asyncio.run(_run_phase2_safety_boundaries(tmp_path))


async def _run_phase2_safety_boundaries(workspace: Path) -> None:
    _write_review_module_template(workspace)
    lab = _ReviewState()
    model = _ForbiddenModel()
    runtime = _make_runtime(workspace, lab, model)
    await runtime.start()
    app = create_agui_app(runtime)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://ara.test") as client:
            mounted = (
                await client.post(
                    "/modules/note-review/mount",
                    json={"templateName": "note-review", "waitForHydration": True},
                )
            ).json()
            surfaces = {s["surfaceId"]: s for s in mounted["surfaces"]["surfaces"]}
            review_id = surfaces["review_actions"]["instanceId"]
            grid_id = surfaces["notes_grid"]["instanceId"]

            forbidden = await client.patch(
                "/scopes/mod:note-review/views/win-1/page-state",
                json={"patch": {"/selection": [1, 2]}, "writer": "model"},
            )
            assert forbidden.status_code == 403

            ok_agent = await client.patch(
                "/scopes/mod:note-review/views/win-1/page-state",
                json={"patch": {"/agent/suggested_job_id": "job-99"}, "writer": "model"},
            )
            assert ok_agent.status_code == 200
            tainted_click = (
                await client.post(
                    "/modules/note-review/surface-action",
                    json={"instanceId": review_id, "actionId": "probe_suggested", "sourceComponentId": "taint_btn", "viewId": "win-1"},
                )
            ).json()
            assert tainted_click["ok"] is False and tainted_click["code"] == "confirmation_required"
            assert "agent-proposed" in (tainted_click["confirmation"].get("reason") or "").lower()

            obs = await client.put("/runtime/autonomy", json={"mode": "observe"})
            assert obs.status_code == 200 and obs.json()["autonomyMode"] == "observe"
            assert (await client.get("/runtime/autonomy")).json()["autonomyMode"] == "observe"

            blocked = await client.post(
                "/modules/note-review/surface-action",
                json={"instanceId": review_id, "actionId": "schedule", "sourceComponentId": "review_form", "viewId": "win-1"},
            )
            assert blocked.status_code == 403 and lab.starts == 0

            run_ctx = RunContext(deps=None, model=model, usage=RunUsage())
            mcp_cap = next(
                cap
                for ext in runtime.plugins.current.extensions
                for cap in ext.resolved_uses
                if getattr(cap, "id", None) == "ext-mcp-servers"
            )
            combined_ts = mcp_cap.get_toolset()
            assert combined_ts is not None
            visible = await combined_ts.get_tools(run_ctx)
            assert not any(
                k.endswith(("start_review", "resume_review"))
                for k in visible
            )
            assert any(k.endswith("list_notes") for k in visible)
            assert any(k.endswith("preview_review") for k in visible)

            # Direct call_tool on a mutating tool in observe mode must raise PermissionError!
            await client.put("/runtime/autonomy", json={"mode": "assist"})
            assist_tools = await combined_ts.get_tools(run_ctx)
            trigger_name, trigger_tool = next(
                (k, v) for k, v in assist_tools.items() if k.endswith("start_review")
            )
            await client.put("/runtime/autonomy", json={"mode": "observe"})
            with pytest.raises(PermissionError, match=r"(?i)observe"):
                await combined_ts.call_tool(
                    trigger_name,
                    {"inputs": {}, "plan_digest": "sha256:0", "idempotency_key": "blocked"},
                    run_ctx,
                    trigger_tool,
                )

            before_grid = runtime.get_surface_state("mod:note-review").get_active(grid_id)
            assert before_grid is not None and isinstance(before_grid.payload, A2UIPayload)
            before_dm = dict(before_grid.payload.data_model)
            await runtime._canvas_bindings.on_agent_tool_start(
                thread_id="mod:note-review",
                server_name="review",
                raw_tool_name="list_notes",
                exposed_name="review_list_notes",
                args={},
                call_id="tc-agent-1",
            )
            await runtime._canvas_bindings.on_agent_tool_finish(
                thread_id="mod:note-review",
                server_name="review",
                raw_tool_name="list_notes",
                exposed_name="review_list_notes",
                args={},
                call_id="tc-agent-1",
                result={"items": [{"note_id": 999, "name": "mutated-by-agent"}]},
            )
            after_grid = runtime.get_surface_state("mod:note-review").get_active(grid_id)
            assert after_grid is not None and isinstance(after_grid.payload, A2UIPayload)
            assert after_grid.payload.data_model == before_dm
            assert model.calls == 0
    finally:
        await runtime.aclose()


def test_push_event_mailbox_bounded_o1_drop() -> None:
    async def _run() -> None:
        received: list[int] = []
        mailbox = PushEventMailbox(maxsize=3)
        mailbox.set_listener(lambda _srv, _ev, data: received.append(int(data["seq"])))
        for idx in range(5):
            mailbox.enqueue("review", "changelog", {"seq": idx})
        assert mailbox.dropped_count == 2
        await asyncio.sleep(0.05)
        assert received == [2, 3, 4]
        await mailbox.aclose()

    asyncio.run(_run())
