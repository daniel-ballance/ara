"""Pure FastMCP 4 (MCP 2.0) behavioral contract tests for `ara-mcp-kestra`."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ara.mcp.kestra import KestraSettings, build_kestra_server
from ara.mcp.kestra_client import KestraClient, build_flow_input_json_schema

_KESTRA_RESPONSES: dict[str, Any] = {
    "/api/v1/main/flows/search": {
        "total": 1,
        "results": [
            {
                "namespace": "ops",
                "id": "site-health-audit",
                "revision": 3,
                "description": "Audit NetBox site",
                "inputs": [{"id": "site_id", "type": "INT"}],
                "triggers": [],
                "labels": [{"key": "service", "value": "netbox"}],
            }
        ],
    },
    "/api/v1/main/flows/ops/site-health-audit": {
        "namespace": "ops",
        "id": "site-health-audit",
        "revision": 3,
        "description": "Audit NetBox site",
        "inputs": [
            {"id": "site_id", "type": "INT", "displayName": "Site ID"},
            {"id": "simulate_failure", "type": "BOOL", "defaults": "false"},
            {"id": "mode", "type": "ENUM", "values": ["fast", "deep"], "defaults": "fast"},
        ],
    },
    "/api/v1/main/flows/ops/site-health-audit/revisions": [
        {
            "namespace": "ops",
            "id": "site-health-audit",
            "revision": 2,
            "inputs": [{"id": "site_id", "type": "INT"}],
        }
    ],
    "/api/v1/main/executions/search": {
        "total": 2,
        "results": [
            {
                "id": "exec-fail-1",
                "namespace": "ops",
                "flowId": "site-health-audit",
                "flowRevision": 3,
                "state": {
                    "current": "FAILED",
                    "startDate": "2026-12-06T15:00:00Z",
                    "endDate": "2026-12-06T15:00:01.500Z",
                },
                "labels": [{"key": "site_id", "value": "1"}, {"key": "site_slug", "value": "nyc-core"}],
                "inputs": {"site_id": 1, "site_slug": "nyc-core"},
            },
            {
                "id": "exec-ok-2",
                "namespace": "ops",
                "flowId": "site-health-audit",
                "flowRevision": 3,
                "state": {
                    "current": "SUCCESS",
                    "startDate": "2026-12-05T10:00:00Z",
                    "endDate": "2026-12-05T10:00:00.250Z",
                },
                "labels": [{"key": "site_id", "value": "2"}],
                "inputs": {"site_id": 2, "site_slug": "fra-edge"},
            },
        ],
    },
    "/api/v1/main/executions/exec-fail-1": {
        "id": "exec-fail-1",
        "namespace": "ops",
        "flowId": "site-health-audit",
        "flowRevision": 3,
        "state": {"current": "FAILED", "startDate": "2026-12-06T15:00:00Z"},
        "labels": [{"key": "site_id", "value": "1"}],
        "inputs": {"site_id": 1, "netbox_token": "super-secret-value"},
        "taskRunList": [
            {
                "id": "tr-1",
                "taskId": "fail_audit",
                "state": {"current": "FAILED", "startDate": "2026-12-06T15:00:01Z"},
                "attempts": [{}],
            }
        ],
    },
    "/api/v1/main/logs/exec-fail-1": [
        {"timestamp": "2026-12-06T15:00:00Z", "level": "INFO", "taskId": "fetch_site", "message": "HTTP 200"},
        {"timestamp": "2026-12-06T15:00:01Z", "level": "ERROR", "taskId": "fail_audit", "message": "Threshold exceeded"},
        {"timestamp": "2026-12-06T15:00:02Z", "level": "ERROR", "taskId": "fail_audit", "message": "Aborting"},
    ],
}


def _make_mock_kestra_transport() -> httpx2.MockTransport:
    def _handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path in _KESTRA_RESPONSES:
            return httpx2.Response(200, json=_KESTRA_RESPONSES[request.url.path])
        return httpx2.Response(404, json={"message": f"Not found: {request.url.path}"})

    return httpx2.MockTransport(_handler)


def test_build_flow_input_json_schema_coerces_string_defaults() -> None:
    """Kestra string-serialized defaults coerce cleanly to native JSON Schema primitive types."""
    schema = build_flow_input_json_schema(
        [
            {"id": "site_id", "type": "INT"},
            {"id": "retries", "type": "INT", "defaults": "3"},
            {"id": "dry_run", "type": "BOOL", "defaults": "false"},
            {"id": "threshold", "type": "FLOAT", "defaults": "75.5"},
            {"id": "tags", "type": "MULTISELECT", "values": ["core", "edge"], "required": False},
        ]
    )
    assert schema["required"] == ["site_id"]
    assert schema["properties"]["retries"]["default"] == 3
    assert schema["properties"]["dry_run"]["default"] is False
    assert schema["properties"]["threshold"]["default"] == 75.5
    assert schema["properties"]["tags"]["items"]["enum"] == ["core", "edge"]


def test_kestra_mcp_tools_annotations_redaction_and_correlation() -> None:
    """Verify readOnlyHint annotations, pinned flow schemas, site_id extraction, secret redaction, and log cursors."""
    settings = KestraSettings(url="http://kestra.local", username="admin@infra.example", password="Password123")
    k_client = KestraClient(settings, transport=_make_mock_kestra_transport())
    server = build_kestra_server(settings, client=k_client)

    async def _run() -> None:
        await k_client.open()
        try:
            async with Client(server) as client:
                tools = {t.name: t for t in await client.list_tools()}
                read_only_tools = {
                    "list_flows",
                    "get_flow_revision_schema",
                    "list_executions",
                    "get_execution_detail",
                    "get_execution_logs",
                    "preview_flow_execution",
                }
                assert set(tools) == read_only_tools | {
                    "trigger_flow_execution",
                    "resume_paused_execution",
                }
                for name, tool in tools.items():
                    assert tool.output_schema is not None
                    assert tool.annotations is not None
                    if name in read_only_tools:
                        assert tool.annotations.read_only_hint is True
                        assert tool.annotations.destructive_hint is False
                    elif name == "trigger_flow_execution":
                        assert tool.annotations.read_only_hint is False
                        assert tool.annotations.destructive_hint is True
                    else:
                        assert tool.annotations.read_only_hint is False
                        assert tool.annotations.destructive_hint is False

                flows = (await client.call_tool("list_flows", {"namespace": "ops"})).structured_content
                assert flows is not None and flows["items"][0]["revision"] == 3

                rev_schema = (
                    await client.call_tool(
                        "get_flow_revision_schema",
                        {"namespace": "ops", "flow_id": "site-health-audit"},
                    )
                ).structured_content
                assert rev_schema is not None
                assert rev_schema["revision"] == 3
                assert rev_schema["input_schema"]["properties"]["simulate_failure"]["default"] is False

                pinned_rev = (
                    await client.call_tool(
                        "get_flow_revision_schema",
                        {"namespace": "ops", "flow_id": "site-health-audit", "revision": 2},
                    )
                ).structured_content
                assert pinned_rev is not None and pinned_rev["revision"] == 2

                filtered = (
                    await client.call_tool(
                        "list_executions",
                        {"site_id": 1, "state": "FAILED", "since": "2026-12-06T00:00:00Z"},
                    )
                ).structured_content
                assert filtered is not None
                assert [e["execution_id"] for e in filtered["items"]] == ["exec-fail-1"]
                assert filtered["items"][0]["duration_ms"] == 1500

                detail = (await client.call_tool("get_execution_detail", {"execution_id": "exec-fail-1"})).structured_content
                assert detail is not None
                assert detail["inputs"]["netbox_token"] == "<redacted>"
                assert detail["task_runs"][0]["task_id"] == "fail_audit"

                page1 = (
                    await client.call_tool(
                        "get_execution_logs",
                        {"execution_id": "exec-fail-1", "task_id": "fail_audit", "cursor": 0, "limit": 1},
                    )
                ).structured_content
                assert page1 is not None
                assert len(page1["items"]) == 1
                assert page1["next_cursor"] == 1
                assert page1["truncated"] is True

                summary_res = await client.read_resource("kestra://summary")
                parsed = json.loads(summary_res[0].text)
                assert parsed["flow_count"] == 1 and parsed["execution_count"] == 2

                with pytest.raises(ToolError, match="not found"):
                    await client.call_tool("get_execution_detail", {"execution_id": "missing"})
        finally:
            await k_client.close()

    asyncio.run(_run())


def test_kestra_normalizes_microsecond_since_timestamp() -> None:
    """Kestra v1.1 rejects 6-digit microsecond startDate strings; client trims to milliseconds."""
    seen_start_dates: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/main/flows/search":
            return httpx2.Response(200, json={"total": 0, "results": []})
        if request.url.path == "/api/v1/main/executions/search":
            from urllib.parse import parse_qs

            qs = parse_qs(request.url.query.decode("utf-8"))
            seen_start_dates.extend(qs.get("startDate", []))
            return httpx2.Response(200, json={"total": 0, "results": []})
        return httpx2.Response(404, json={"message": "not found"})

    async def _run() -> None:
        cfg = KestraSettings(url="https://kestra.local", username="u", password="p")
        client = KestraClient(cfg, transport=httpx2.MockTransport(handler))
        try:
            await client.list_executions(since="2026-12-04T18:11:39.275054+00:00")
        finally:
            await client.close()

    asyncio.run(_run())
    assert seen_start_dates == ["2026-12-04T18:11:39.275Z"]
