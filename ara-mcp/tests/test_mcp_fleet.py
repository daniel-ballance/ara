"""Tests for pure FastMCP 4 Fleet (`osquery`) BFF server (3rd-service proof)."""

from __future__ import annotations

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ara.mcp.fleet import build_fleet_server
from ara.mcp.fleet_client import FleetClient, FleetSettings


@pytest.mark.anyio
async def test_fleet_bff_demo_tools_and_guarded_plan_digest() -> None:
    cfg = FleetSettings(demo=True)
    client = FleetClient(cfg)
    server = build_fleet_server(cfg, client=client)
    try:
        async with Client(server) as mcp:
            hosts_res = await mcp.call_tool("list_hosts", {"site_slug": "nyc-core"})
            hosts = hosts_res.structured_content
            assert hosts["total"] == 2
            assert {h["hostname"] for h in hosts["items"]} == {"nyc-edge-gw-01", "nyc-k8s-node-02"}

            detail_res = await mcp.call_tool("get_host_detail", {"host_id": 102})
            detail = detail_res.structured_content
            assert detail["hostname"] == "nyc-k8s-node-02"
            assert len(detail["policies"]) == 2

            pol_res = await mcp.call_tool("list_policies", {})
            assert pol_res.structured_content["total"] == 2

            plan_res = await mcp.call_tool(
                "preview_live_query",
                {"host_ids": [101, 102], "query_sql": "SELECT hostname, version FROM os_version;"},
            )
            plan = plan_res.structured_content
            assert plan["affected_count"] == 2
            assert plan["plan_digest"].startswith("sha256:")

            # Wrong plan_digest fails closed!
            with pytest.raises(ToolError, match="drift"):
                await mcp.call_tool(
                    "run_live_query",
                    {
                        "host_ids": [101, 102],
                        "query_sql": "SELECT hostname, version FROM os_version;",
                        "plan_digest": "sha256:0000000000000000",
                    },
                )

            # Matching plan_digest succeeds!
            run_res = await mcp.call_tool(
                "run_live_query",
                {
                    "host_ids": [101, 102],
                    "query_sql": "SELECT hostname, version FROM os_version;",
                    "plan_digest": plan["plan_digest"],
                },
            )
            result = run_res.structured_content
            assert result["ok"] is True
            assert result["responded_hosts"] == 2
    finally:
        await client.aclose()
