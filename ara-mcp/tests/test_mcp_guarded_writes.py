"""Behavioral tests for Phase 2 guarded NetBox and Kestra MCP write tools."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ara.mcp.kestra import KestraClient, KestraSettings, build_kestra_server
from ara.mcp.netbox import NetBoxClient, NetBoxSettings, build_netbox_server


def _netbox_stateful_transport() -> tuple[httpx2.MockTransport, dict[str, Any]]:
    state: dict[str, Any] = {
        "devices": {
            1: {
                "id": 1,
                "name": "nyc-sw-01",
                "status": {"value": "active", "label": "Active"},
                "site": {"id": 10, "name": "New York", "slug": "nyc"},
                "role": {"id": 1, "name": "Switch", "slug": "switch"},
                "last_updated": "2026-12-06T00:00:00Z",
            },
            2: {
                "id": 2,
                "name": "nyc-sw-02",
                "status": {"value": "active", "label": "Active"},
                "site": {"id": 10, "name": "New York", "slug": "nyc"},
                "role": {"id": 1, "name": "Switch", "slug": "switch"},
                "last_updated": "2026-12-06T00:00:00Z",
            },
        },
        "patch_calls": 0,
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path.startswith("/api/dcim/devices/") and path.endswith("/"):
            dev_id = int(path.rstrip("/").split("/")[-1])
            dev = state["devices"].get(dev_id)
            if dev is None:
                return httpx2.Response(404, json={"detail": "Not found."})
            if request.method == "GET":
                return httpx2.Response(200, json=dev)
            if request.method == "PATCH":
                state["patch_calls"] += 1
                body = json.loads(request.content.decode("utf-8"))
                if "status" in body:
                    val = str(body["status"])
                    dev["status"] = {"value": val, "label": val.title()}
                    dev["last_updated"] = f"2026-12-06T00:00:0{state['patch_calls']}Z"
                return httpx2.Response(200, json=dev)
        return httpx2.Response(404, json={"detail": f"Unhandled {path}"})

    return httpx2.MockTransport(handler), state


def _kestra_stateful_transport() -> tuple[httpx2.MockTransport, dict[str, Any]]:
    state: dict[str, Any] = {
        "revision": 1,
        "trigger_calls": 0,
        "resume_calls": 0,
        "executions": {},
    }

    def _flow_payload() -> dict[str, Any]:
        return {
            "id": "device-maintenance-window",
            "namespace": "ops",
            "revision": state["revision"],
            "description": "Pause before maintenance",
            "inputs": [
                {"id": "device_ids", "type": "JSON", "required": True},
                {"id": "target_status", "type": "STRING", "defaults": "staged", "required": False},
                {"id": "reason", "type": "STRING", "required": True},
            ],
            "tasks": [
                {"id": "plan", "type": "io.kestra.plugin.core.log.Log"},
                {"id": "approval_gate", "type": "io.kestra.plugin.core.flow.Pause"},
            ],
        }

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/v1/main/flows/search" and request.method == "GET":
            return httpx2.Response(200, json={"total": 1, "results": [_flow_payload()]})
        if path == "/api/v1/main/flows/ops/device-maintenance-window" and request.method == "GET":
            return httpx2.Response(200, json=_flow_payload())
        if path == "/api/v1/main/flows/ops/device-maintenance-window/revisions" and request.method == "GET":
            return httpx2.Response(200, json=[_flow_payload()])
        if path.startswith("/api/v1/main/flows/ops/device-maintenance-window/revisions/") and request.method == "GET":
            return httpx2.Response(200, json=_flow_payload())
        if path == "/api/v1/main/executions/ops/device-maintenance-window" and request.method == "POST":
            state["trigger_calls"] += 1
            exec_id = f"exec-{state['trigger_calls']}"
            rec = {
                "id": exec_id,
                "namespace": "ops",
                "flowId": "device-maintenance-window",
                "flowRevision": state["revision"],
                "state": {"current": "PAUSED", "startDate": "2026-12-06T00:00:00Z"},
                "inputs": {},
                "taskRunList": [],
            }
            state["executions"][exec_id] = rec
            return httpx2.Response(200, json=rec)
        if path.startswith("/api/v1/main/executions/") and path.endswith("/resume") and request.method == "POST":
            exec_id = path.split("/")[-2]
            rec = state["executions"].get(exec_id)
            if rec is None:
                return httpx2.Response(404, json={"message": "Not found"})
            state["resume_calls"] += 1
            rec["state"]["current"] = "SUCCESS"
            return httpx2.Response(204)
        if path.startswith("/api/v1/main/executions/") and request.method == "GET":
            exec_id = path.split("/")[-1]
            rec = state["executions"].get(exec_id)
            if rec is None:
                return httpx2.Response(404, json={"message": "Not found"})
            return httpx2.Response(200, json=rec)
        return httpx2.Response(404, json={"message": f"Unhandled {path}"})

    return httpx2.MockTransport(handler), state


def test_netbox_preview_apply_drift_and_dedup() -> None:
    asyncio.run(_test_netbox_preview_apply_drift_and_dedup())


async def _test_netbox_preview_apply_drift_and_dedup() -> None:
    transport, state = _netbox_stateful_transport()
    cfg = NetBoxSettings(url="http://netbox.test", api_token="tok")
    client = NetBoxClient(cfg, transport=transport)
    await client.open()
    try:
        mcp = build_netbox_server(cfg, client=client)
        async with Client(mcp) as c:
            preview = (
                await c.call_tool(
                    "preview_device_status_change",
                    {"device_ids": [2, 1], "target_status": "staged", "comment": "maint"},
                )
            ).data
            assert preview.plan_digest.startswith("sha256:")
            assert [d.device_id for d in preview.devices] == [1, 2]

            # Upstream drift: device 1 status changes before apply -> fails closed!
            state["devices"][1]["status"] = {"value": "offline", "label": "Offline"}
            with pytest.raises(ToolError, match="plan_digest_mismatch"):
                await c.call_tool(
                    "apply_device_status_change",
                    {
                        "device_ids": [1, 2],
                        "target_status": "staged",
                        "plan_digest": preview.plan_digest,
                        "idempotency_key": "idem-drift",
                    },
                )
            assert state["patch_calls"] == 0

            # Fresh preview + apply + duplicate idempotency_key deduplication.
            fresh = (
                await c.call_tool(
                    "preview_device_status_change",
                    {"device_ids": [1, 2], "target_status": "staged"},
                )
            ).data
            first = (
                await c.call_tool(
                    "apply_device_status_change",
                    {
                        "device_ids": [1, 2],
                        "target_status": "staged",
                        "plan_digest": fresh.plan_digest,
                        "idempotency_key": "idem-apply-1",
                    },
                )
            ).data
            assert first.deduplicated is False
            assert state["patch_calls"] == 2
            assert state["devices"][1]["status"]["value"] == "staged"

            second = (
                await c.call_tool(
                    "apply_device_status_change",
                    {
                        "device_ids": [1, 2],
                        "target_status": "staged",
                        "plan_digest": fresh.plan_digest,
                        "idempotency_key": "idem-apply-1",
                    },
                )
            ).data
            assert second.deduplicated is True
            assert state["patch_calls"] == 2
    finally:
        await client.close()


def test_kestra_preview_trigger_drift_dedup_and_resume() -> None:
    asyncio.run(_test_kestra_preview_trigger_drift_dedup_and_resume())


async def _test_kestra_preview_trigger_drift_dedup_and_resume() -> None:
    transport, state = _kestra_stateful_transport()
    cfg = KestraSettings(url="http://kestra.test", username="u", password="p")
    client = KestraClient(cfg, transport=transport)
    await client.open()
    try:
        mcp = build_kestra_server(cfg, client=client)
        async with Client(mcp) as c:
            inputs = {"device_ids": [1, 2, 3, 4, 5, 6], "target_status": "staged", "reason": "upgrade"}
            plan = (
                await c.call_tool(
                    "preview_flow_execution",
                    {"namespace": "ops", "flow_id": "device-maintenance-window", "inputs": inputs},
                )
            ).data
            assert plan.will_pause is True
            assert plan.revision == 1
            assert plan.plan_digest.startswith("sha256:")

            # Upstream drift: flow revision bumps 1 -> 2 before trigger -> fails closed!
            state["revision"] = 2
            with pytest.raises(ToolError, match="plan_digest_mismatch"):
                await c.call_tool(
                    "trigger_flow_execution",
                    {
                        "namespace": "ops",
                        "flow_id": "device-maintenance-window",
                        "inputs": inputs,
                        "plan_digest": plan.plan_digest,
                        "idempotency_key": "idem-k-drift",
                    },
                )
            assert state["trigger_calls"] == 0

            # Fresh preview at rev 2 + trigger + duplicate dedup + resume + fail-closed second resume.
            plan2 = (
                await c.call_tool(
                    "preview_flow_execution",
                    {"namespace": "ops", "flow_id": "device-maintenance-window", "inputs": inputs},
                )
            ).data
            triggered = (
                await c.call_tool(
                    "trigger_flow_execution",
                    {
                        "namespace": "ops",
                        "flow_id": "device-maintenance-window",
                        "inputs": inputs,
                        "plan_digest": plan2.plan_digest,
                        "idempotency_key": "idem-k-run-1",
                    },
                )
            ).data
            assert triggered.deduplicated is False
            assert triggered.state == "PAUSED"
            assert state["trigger_calls"] == 1

            dup = (
                await c.call_tool(
                    "trigger_flow_execution",
                    {
                        "namespace": "ops",
                        "flow_id": "device-maintenance-window",
                        "inputs": inputs,
                        "plan_digest": plan2.plan_digest,
                        "idempotency_key": "idem-k-run-1",
                    },
                )
            ).data
            assert dup.deduplicated is True
            assert dup.execution_id == triggered.execution_id
            assert state["trigger_calls"] == 1

            resumed = (
                await c.call_tool(
                    "resume_paused_execution",
                    {
                        "execution_id": triggered.execution_id,
                        "on_resume": {"approved_by": "ops"},
                        "idempotency_key": "idem-resume-1",
                    },
                )
            ).data
            assert resumed.resumed is True
            assert resumed.deduplicated is False
            assert state["resume_calls"] == 1

            # Duplicate resume with same key deduplicates cleanly.
            resumed_dup = (
                await c.call_tool(
                    "resume_paused_execution",
                    {
                        "execution_id": triggered.execution_id,
                        "idempotency_key": "idem-resume-1",
                    },
                )
            ).data
            assert resumed_dup.deduplicated is True
            assert state["resume_calls"] == 1

            # Fresh resume attempt on already-SUCCESS execution fails closed!
            with pytest.raises(ToolError, match="not PAUSED"):
                await c.call_tool(
                    "resume_paused_execution",
                    {"execution_id": triggered.execution_id, "idempotency_key": "idem-resume-2"},
                )
    finally:
        await client.close()
