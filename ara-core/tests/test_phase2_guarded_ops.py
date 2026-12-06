"""End-to-end Phase 2 verification: ModuleSurfaceState, PageState, guarded preview/confirm,
Kestra Pause->Resume, changed-selection, upstream drift, tainted @page/*, observe mode,
on_change cancellation, visibility-gated changelog refresh, and zero-LLM determinism.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx2
import pytest
import yaml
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
from ara.mcp.kestra import KestraClient, KestraSettings, build_kestra_server
from ara.mcp.netbox import NetBoxClient, NetBoxSettings, build_netbox_server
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


def _six_devices() -> dict[int, dict[str, Any]]:
    names = ["nyc-sw-01", "nyc-sw-02", "fra-rt-01", "fra-rt-02", "nyc-rt-01", "nyc-rt-02"]
    return {
        idx: {
            "id": idx,
            "name": name,
            "status": {"value": "active", "label": "Active"},
            "site": {
                "id": 1 if "nyc" in name else 2,
                "name": "NYC" if "nyc" in name else "FRA",
                "slug": "nyc" if "nyc" in name else "fra",
            },
            "role": {
                "id": 1,
                "name": "Switch" if "sw" in name else "Router",
                "slug": "switch" if "sw" in name else "router",
            },
            "device_type": {"model": "Arista 7050"},
            "description": f"Seeded {name}",
            "last_updated": "2026-12-06T00:00:00Z",
        }
        for idx, name in enumerate(names, start=1)
    }


@dataclass
class _OpsLabState:
    devices: dict[int, dict[str, Any]] = field(default_factory=_six_devices)
    changelog: list[dict[str, Any]] = field(default_factory=list)
    list_devices_calls: int = 0
    kestra_revision: int = 1
    kestra_triggers: int = 0
    kestra_resumes: int = 0
    executions: dict[str, dict[str, Any]] = field(default_factory=dict)
    detail_gates: dict[int, asyncio.Event] = field(default_factory=dict)
    detail_started: dict[int, asyncio.Event] = field(default_factory=dict)


def _netbox_async_transport(lab: _OpsLabState) -> httpx2.MockTransport:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/dcim/devices/" and request.method == "GET":
            lab.list_devices_calls += 1
            items = [lab.devices[k] for k in sorted(lab.devices)]
            return httpx2.Response(200, json={"count": len(items), "next": None, "results": items})
        if path.startswith("/api/dcim/devices/") and path.endswith("/"):
            dev_id = int(path.rstrip("/").split("/")[-1])
            dev = lab.devices.get(dev_id)
            if dev is None:
                return httpx2.Response(404, json={"detail": "Not found"})
            if request.method == "GET":
                started = lab.detail_started.get(dev_id)
                if started is not None:
                    started.set()
                gate = lab.detail_gates.get(dev_id)
                if gate is not None:
                    await gate.wait()
                return httpx2.Response(200, json=dev)
            if request.method == "PATCH":
                body = json.loads(request.content.decode("utf-8"))
                if "status" in body:
                    st = str(body["status"])
                    dev["status"] = {"value": st, "label": st.title()}
                return httpx2.Response(200, json=dev)
        if path in ("/api/dcim/interfaces/", "/api/extras/journal-entries/"):
            return httpx2.Response(200, json={"count": 0, "next": None, "results": []})
        if path == "/api/core/object-changes/":
            qs = parse_qs(request.url.query.decode("utf-8"))
            after = int((qs.get("id__gt") or ["0"])[0])
            items = [c for c in lab.changelog if c["id"] > after]
            return httpx2.Response(200, json={"count": len(items), "next": None, "results": items})
        return httpx2.Response(404, json={"detail": f"Unhandled {path}"})

    return httpx2.MockTransport(handler)


def _kestra_async_transport(lab: _OpsLabState) -> httpx2.MockTransport:
    def flow_doc() -> dict[str, Any]:
        return {
            "id": "device-maintenance-window",
            "namespace": "ops",
            "revision": lab.kestra_revision,
            "description": "Guarded maintenance window with Pause approval.",
            "inputs": [
                {"id": "device_ids", "type": "JSON", "required": True},
                {"id": "target_status", "type": "STRING", "defaults": "staged", "required": False},
                {"id": "reason", "type": "STRING", "required": True},
            ],
            "tasks": [
                {"id": "prepare", "type": "io.kestra.plugin.core.log.Log"},
                {"id": "approval_gate", "type": "io.kestra.plugin.core.flow.Pause"},
            ],
        }

    async def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/v1/main/flows/search" and request.method == "GET":
            return httpx2.Response(200, json={"total": 1, "results": [flow_doc()]})
        if path == "/api/v1/main/flows/ops/device-maintenance-window" and request.method == "GET":
            return httpx2.Response(200, json=flow_doc())
        if path == "/api/v1/main/flows/ops/device-maintenance-window/revisions" and request.method == "GET":
            return httpx2.Response(200, json=[flow_doc()])
        if path == "/api/v1/main/executions/ops/device-maintenance-window" and request.method == "POST":
            lab.kestra_triggers += 1
            exec_id = f"kexec-{lab.kestra_triggers}"
            rec = {
                "id": exec_id,
                "namespace": "ops",
                "flowId": "device-maintenance-window",
                "flowRevision": lab.kestra_revision,
                "state": {"current": "PAUSED", "startDate": "2026-12-06T00:00:00Z"},
                "inputs": {},
                "taskRunList": [],
            }
            lab.executions[exec_id] = rec
            return httpx2.Response(200, json=rec)
        if path.startswith("/api/v1/main/executions/") and path.endswith("/resume") and request.method == "POST":
            exec_id = path.split("/")[-2]
            rec = lab.executions.get(exec_id)
            if rec is None:
                return httpx2.Response(404, json={"message": "Not found"})
            lab.kestra_resumes += 1
            rec["state"]["current"] = "SUCCESS"
            return httpx2.Response(204)
        if path.startswith("/api/v1/main/executions/") and request.method == "GET":
            exec_id = path.split("/")[-1]
            rec = lab.executions.get(exec_id)
            if rec is None:
                return httpx2.Response(404, json={"message": "Not found"})
            return httpx2.Response(200, json=rec)
        return httpx2.Response(404, json={"message": f"Unhandled {path}"})

    return httpx2.MockTransport(handler)


def _grid_and_detail_tiles() -> list[dict[str, Any]]:
    return [
        {
            "id": "devices_grid",
            "title": "Devices",
            "size": "wide",
            "components": [
                {
                    "id": "root",
                    "component": "DataGrid",
                    "title": "Fleet Devices",
                    "rowKey": "device_id",
                    "selectionMode": "multi",
                    "columns": [
                        {"key": "name", "label": "Name"},
                        {"key": "status", "label": "Status", "format": "badge"},
                    ],
                    "rows": {"@path": "/devices/items"},
                    "selectedIds": {"@path": "/selected"},
                }
            ],
            "dataModel": {"devices": {"items": []}, "selected": []},
            "toolBindings": {
                "load_devices": {
                    "tool": "netbox:list_devices",
                    "onLoad": True,
                    "resultPath": "/devices",
                    "subscribeOn": [{"server": "netbox", "event": "changelog", "mode": "refresh"}],
                }
            },
        },
        {
            "id": "device_detail",
            "title": "Device Inspector",
            "components": [
                {
                    "id": "root",
                    "component": "RecordView",
                    "title": "Selected Device",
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
                "inspect_device": {
                    "tool": "netbox:get_device_detail",
                    "inputMap": {"device_id": "@page/activeRecord"},
                    "onChange": ["@page/activeRecord"],
                    "resultPath": "/record",
                }
            },
        },
    ]


def _maintenance_action_tile() -> dict[str, Any]:
    return {
        "id": "maint_actions",
        "title": "Maintenance Controls",
        "components": [
            {"id": "root", "component": "Column", "children": ["maint_form", "resume_btn", "taint_btn"]},
            {
                "id": "maint_form",
                "component": "ActionForm",
                "title": "Schedule Maintenance",
                "revision": 1,
                "inputSchema": {
                    "type": "object",
                    "required": ["reason"],
                    "properties": {
                        "target_status": {"type": "string", "enum": ["staged", "offline"]},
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
            "form": {"target_status": "staged", "reason": "Quarterly OS upgrade"},
            "execution": {},
            "resumed": {},
            "probe": {},
        },
        "toolBindings": {
            "schedule": {
                "tool": "kestra:trigger_flow_execution",
                "previewTool": "kestra:preview_flow_execution",
                "staticArgs": {"namespace": "ops", "flow_id": "device-maintenance-window"},
                "inputMap": {
                    "inputs.device_ids": "@page/selection",
                    "inputs.target_status": "/form/target_status",
                    "inputs.reason": "/form/reason",
                },
                "resultPath": "/execution",
            },
            "approve_resume": {
                "tool": "kestra:resume_paused_execution",
                "staticArgs": {"on_resume": {"approved_by": "operator"}},
                "inputMap": {"execution_id": "/execution/execution_id"},
                "resultPath": "/resumed",
            },
            "probe_suggested": {
                "tool": "kestra:resume_paused_execution",
                "inputMap": {"execution_id": "@page/agent/suggested_exec_id"},
                "resultPath": "/probe",
            },
        },
    }


def _write_fleet_module_template(workspace: Path) -> None:
    tpl_dir = workspace / ".ara" / "canvases"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "version": 1,
        "name": "fleet-ops",
        "title": "Fleet Maintenance Ops",
        "kind": "live_module",
        "description": "Guarded NetBox + Kestra Phase 2 module.",
        "tiles": [*_grid_and_detail_tiles(), _maintenance_action_tile()],
    }
    (tpl_dir / "fleet-ops.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _make_runtime(workspace: Path, lab: _OpsLabState, model: _ForbiddenModel) -> AraRuntime:
    trust_workspace(workspace)
    nb_cfg = NetBoxSettings(url="https://netbox.test", api_token="nb-secret")
    nb_client = NetBoxClient(nb_cfg, transport=_netbox_async_transport(lab))
    k_cfg = KestraSettings(url="https://kestra.test", username="ops", password="k-secret")
    k_client = KestraClient(k_cfg, transport=_kestra_async_transport(lab))
    servers = [
        MCPServerConfig(
            name="netbox",
            server=build_netbox_server(nb_cfg, client=nb_client),
            enable_skills=False,
            enable_resources_prompts=False,
            enable_elicitation=False,
        ),
        MCPServerConfig(
            name="kestra",
            server=build_kestra_server(k_cfg, client=k_client),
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


async def _step_isolation_and_on_change(client: httpx2.AsyncClient, lab: _OpsLabState) -> None:
    r1 = await client.patch(
        "/scopes/mod:fleet-ops/views/win-1/page-state",
        json={"patch": {"/selection": [1, 2, 3, 4, 5, 6]}, "writer": "user"},
    )
    r2 = await client.patch(
        "/scopes/mod:fleet-ops/views/win-2/page-state",
        json={"patch": {"/selection": [3]}, "writer": "user"},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["pageState"]["data"]["selection"] == [1, 2, 3, 4, 5, 6]
    assert r2.json()["pageState"]["data"]["selection"] == [3]

    lab.detail_gates[1] = asyncio.Event()
    lab.detail_started[1] = asyncio.Event()
    await client.patch(
        "/scopes/mod:fleet-ops/views/win-1/page-state",
        json={"patch": {"/activeRecord": 1}, "writer": "user"},
    )
    await asyncio.wait_for(lab.detail_started[1].wait(), timeout=2.0)
    await client.patch(
        "/scopes/mod:fleet-ops/views/win-1/page-state",
        json={"patch": {"/activeRecord": 2}, "writer": "user"},
    )
    lab.detail_gates[1].set()
    await asyncio.sleep(0.15)
    detail_rec = (await client.get("/modules/fleet-ops/surfaces")).json()["surfaces"]["surfaces"]
    detail_dm = next(s["payload"]["dataModel"] for s in detail_rec if s["surfaceId"] == "device_detail")
    assert detail_dm["record"]["device_id"] == 2
    assert detail_dm["record"]["name"] == "nyc-sw-02"


async def _step_selection_change_and_drift(
    client: httpx2.AsyncClient, lab: _OpsLabState, maint_id: str,
) -> None:
    preview_resp = (
        await client.post(
            "/modules/fleet-ops/surface-action",
            json={"instanceId": maint_id, "actionId": "schedule", "sourceComponentId": "maint_form", "viewId": "win-1"},
        )
    ).json()
    assert preview_resp["ok"] is False and preview_resp["code"] == "confirmation_required"
    conf = preview_resp["confirmation"]
    assert conf["planDigest"].startswith("sha256:")
    assert conf["preview"]["will_pause"] is True
    assert conf["args"]["inputs"]["device_ids"] == [1, 2, 3, 4, 5, 6]

    await client.patch(
        "/scopes/mod:fleet-ops/views/win-1/page-state",
        json={"patch": {"/selection": [1, 2, 3, 4, 5]}, "writer": "user"},
    )
    stale_redeem = await client.post(
        "/modules/fleet-ops/surface-action",
        json={
            "instanceId": maint_id,
            "actionId": "schedule",
            "sourceComponentId": "maint_form",
            "viewId": "win-1",
            "confirmed": True,
            "confirmationToken": conf["confirmationToken"],
            "planDigest": conf["planDigest"],
        },
    )
    stale_body = stale_redeem.json()
    assert stale_body["ok"] is False and stale_body.get("code") == "stale_confirmation" and lab.kestra_triggers == 0

    await client.patch(
        "/scopes/mod:fleet-ops/views/win-1/page-state",
        json={"patch": {"/selection": [1, 2, 3, 4, 5, 6]}, "writer": "user"},
    )
    drift_preview = (
        await client.post(
            "/modules/fleet-ops/surface-action",
            json={"instanceId": maint_id, "actionId": "schedule", "sourceComponentId": "maint_form", "viewId": "win-1"},
        )
    ).json()["confirmation"]
    lab.kestra_revision = 2
    drift_res = (
        await client.post(
            "/modules/fleet-ops/surface-action",
            json={
                "instanceId": maint_id,
                "actionId": "schedule",
                "sourceComponentId": "maint_form",
                "viewId": "win-1",
                "confirmed": True,
                "confirmationToken": drift_preview["confirmationToken"],
                "planDigest": drift_preview["planDigest"],
            },
        )
    ).json()
    assert drift_res["ok"] is False
    assert "plan_digest_mismatch" in (drift_res.get("detail") or drift_res.get("error") or "")
    assert lab.kestra_triggers == 0


async def _step_pause_resume_and_changelog(
    client: httpx2.AsyncClient, runtime: AraRuntime, lab: _OpsLabState, maint_id: str,
) -> None:
    fresh_conf = (
        await client.post(
            "/modules/fleet-ops/surface-action",
            json={"instanceId": maint_id, "actionId": "schedule", "sourceComponentId": "maint_form", "viewId": "win-1"},
        )
    ).json()["confirmation"]
    exec_res = (
        await client.post(
            "/modules/fleet-ops/surface-action",
            json={
                "instanceId": maint_id,
                "actionId": "schedule",
                "sourceComponentId": "maint_form",
                "viewId": "win-1",
                "confirmed": True,
                "confirmationToken": fresh_conf["confirmationToken"],
                "planDigest": fresh_conf["planDigest"],
            },
        )
    ).json()
    assert exec_res["ok"] is True
    assert lab.kestra_triggers == 1

    dup_redeem = await client.post(
        "/modules/fleet-ops/surface-action",
        json={
            "instanceId": maint_id,
            "actionId": "schedule",
            "sourceComponentId": "maint_form",
            "viewId": "win-1",
            "confirmed": True,
            "confirmationToken": fresh_conf["confirmationToken"],
            "planDigest": fresh_conf["planDigest"],
        },
    )
    dup_body = dup_redeem.json()
    assert dup_body["ok"] is False and dup_body.get("code") == "stale_confirmation" and lab.kestra_triggers == 1

    reconnected = (await client.get("/modules/fleet-ops/surfaces")).json()["surfaces"]["surfaces"]
    maint_dm = next(s["payload"]["dataModel"] for s in reconnected if s["surfaceId"] == "maint_actions")
    assert maint_dm["execution"]["state"] == "PAUSED"

    resume_res = (
        await client.post(
            "/modules/fleet-ops/surface-action",
            json={"instanceId": maint_id, "actionId": "approve_resume", "sourceComponentId": "resume_btn", "viewId": "win-1"},
        )
    ).json()
    assert resume_res["ok"] is True
    assert lab.kestra_resumes == 1
    assert lab.executions[maint_dm["execution"]["execution_id"]]["state"]["current"] == "SUCCESS"
    after_resume = (await client.get("/modules/fleet-ops/surfaces")).json()["surfaces"]["surfaces"]
    after_maint_dm = next(s["payload"]["dataModel"] for s in after_resume if s["surfaceId"] == "maint_actions")
    assert after_maint_dm["resumed"]["resumed"] is True

    lab.devices[1]["status"] = {"value": "staged", "label": "Staged"}
    lab.changelog.append(
        {
            "id": 501,
            "time": "2026-12-06T00:05:00Z",
            "action": {"value": "update"},
            "changed_object_type": "dcim.device",
            "changed_object_id": 1,
            "object_repr": "nyc-sw-01",
            "user_name": "kestra",
        }
    )
    poller = ChangeLogCursorPoller(
        server_name="netbox",
        tool_spec="netbox:list_changelog",
        resolve_mcp_tool=runtime._extensions.resolve_mcp_tool_for_canvas,
        on_event=runtime._modules.subscriptions.on_event,
        is_open=lambda: not runtime._closed,
    )
    before_calls = lab.list_devices_calls
    entries = await poller.poll_once()
    assert len(entries) == 1 and poller.cursor == 501
    assert ("mod:fleet-ops", "main") in runtime._modules.subscriptions.dirty_pages()
    assert lab.list_devices_calls == before_calls

    await client.post(
        "/modules/fleet-ops/presence",
        json={"clientId": "web-1", "clientKind": "web", "activePageId": "main", "leaving": False},
    )
    await runtime._modules.subscriptions.flush_pending()
    assert lab.list_devices_calls == before_calls + 1
    refreshed = (await client.get("/modules/fleet-ops/surfaces")).json()["surfaces"]["surfaces"]
    grid_items = next(s["payload"]["dataModel"]["devices"]["items"] for s in refreshed if s["surfaceId"] == "devices_grid")
    assert next(d for d in grid_items if d["device_id"] == 1)["status"] == "staged"


def test_phase2_exit_proof_guarded_workflow_and_live_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    asyncio.run(_run_phase2_exit_proof(tmp_path))


async def _run_phase2_exit_proof(workspace: Path) -> None:
    _write_fleet_module_template(workspace)
    lab = _OpsLabState()
    model = _ForbiddenModel()
    runtime = _make_runtime(workspace, lab, model)
    await runtime.start()
    app = create_agui_app(runtime)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://ara.test") as client:
            mounted = (
                await client.post(
                    "/modules/fleet-ops/mount",
                    json={"templateName": "fleet-ops", "waitForHydration": True},
                )
            ).json()
            assert mounted["ok"] is True and mounted["module"]["scopeId"] == "mod:fleet-ops"
            surfaces = {s["surfaceId"]: s for s in mounted["surfaces"]["surfaces"]}
            assert all(s["ownerKind"] == "module" for s in surfaces.values())
            assert len(surfaces["devices_grid"]["payload"]["dataModel"]["devices"]["items"]) == 6
            maint_id = surfaces["maint_actions"]["instanceId"]

            await _step_isolation_and_on_change(client, lab)
            await _step_selection_change_and_drift(client, lab, maint_id)
            await _step_pause_resume_and_changelog(client, runtime, lab, maint_id)
            assert model.calls == 0
    finally:
        await runtime.aclose()


def test_phase2_taint_single_writer_observe_mode_and_mirroring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    asyncio.run(_run_phase2_safety_boundaries(tmp_path))


async def _run_phase2_safety_boundaries(workspace: Path) -> None:
    _write_fleet_module_template(workspace)
    lab = _OpsLabState()
    model = _ForbiddenModel()
    runtime = _make_runtime(workspace, lab, model)
    await runtime.start()
    app = create_agui_app(runtime)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://ara.test") as client:
            mounted = (
                await client.post(
                    "/modules/fleet-ops/mount",
                    json={"templateName": "fleet-ops", "waitForHydration": True},
                )
            ).json()
            surfaces = {s["surfaceId"]: s for s in mounted["surfaces"]["surfaces"]}
            maint_id = surfaces["maint_actions"]["instanceId"]
            grid_id = surfaces["devices_grid"]["instanceId"]

            forbidden = await client.patch(
                "/scopes/mod:fleet-ops/views/win-1/page-state",
                json={"patch": {"/selection": [1, 2]}, "writer": "model"},
            )
            assert forbidden.status_code == 403

            ok_agent = await client.patch(
                "/scopes/mod:fleet-ops/views/win-1/page-state",
                json={"patch": {"/agent/suggested_exec_id": "kexec-99"}, "writer": "model"},
            )
            assert ok_agent.status_code == 200
            tainted_click = (
                await client.post(
                    "/modules/fleet-ops/surface-action",
                    json={"instanceId": maint_id, "actionId": "probe_suggested", "sourceComponentId": "taint_btn", "viewId": "win-1"},
                )
            ).json()
            assert tainted_click["ok"] is False and tainted_click["code"] == "confirmation_required"
            assert "agent-proposed" in (tainted_click["confirmation"].get("reason") or "").lower()

            obs = await client.put("/runtime/autonomy", json={"mode": "observe"})
            assert obs.status_code == 200 and obs.json()["autonomyMode"] == "observe"
            assert (await client.get("/runtime/autonomy")).json()["autonomyMode"] == "observe"

            blocked = await client.post(
                "/modules/fleet-ops/surface-action",
                json={"instanceId": maint_id, "actionId": "schedule", "sourceComponentId": "maint_form", "viewId": "win-1"},
            )
            assert blocked.status_code == 403 and lab.kestra_triggers == 0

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
                k.endswith(("apply_device_status_change", "trigger_flow_execution", "resume_paused_execution"))
                for k in visible
            )
            assert any(k.endswith("list_devices") for k in visible)
            assert any(k.endswith("list_flows") for k in visible)

            # Direct call_tool on a mutating tool in observe mode must raise PermissionError!
            await client.put("/runtime/autonomy", json={"mode": "assist"})
            assist_tools = await combined_ts.get_tools(run_ctx)
            trigger_name, trigger_tool = next(
                (k, v) for k, v in assist_tools.items() if k.endswith("trigger_flow_execution")
            )
            await client.put("/runtime/autonomy", json={"mode": "observe"})
            with pytest.raises(PermissionError, match=r"(?i)observe"):
                await combined_ts.call_tool(
                    trigger_name,
                    {"namespace": "ops", "flow_id": "x", "plan_digest": "sha256:0"},
                    run_ctx,
                    trigger_tool,
                )

            before_grid = runtime.get_surface_state("mod:fleet-ops").get_active(grid_id)
            assert before_grid is not None and isinstance(before_grid.payload, A2UIPayload)
            before_dm = dict(before_grid.payload.data_model)
            await runtime._canvas_bindings.on_agent_tool_start(
                thread_id="mod:fleet-ops",
                server_name="netbox",
                raw_tool_name="list_devices",
                exposed_name="netbox_list_devices",
                args={},
                call_id="tc-agent-1",
            )
            await runtime._canvas_bindings.on_agent_tool_finish(
                thread_id="mod:fleet-ops",
                server_name="netbox",
                raw_tool_name="list_devices",
                exposed_name="netbox_list_devices",
                args={},
                call_id="tc-agent-1",
                result={"items": [{"device_id": 999, "name": "mutated-by-agent"}]},
            )
            after_grid = runtime.get_surface_state("mod:fleet-ops").get_active(grid_id)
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
            mailbox.enqueue("netbox", "changelog", {"seq": idx})
        assert mailbox.dropped_count == 2
        await asyncio.sleep(0.05)
        assert received == [2, 3, 4]
        await mailbox.aclose()

    asyncio.run(_run())
