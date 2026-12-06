"""Pure FastMCP 4 (MCP 2.0) behavioral contract tests for `ara-mcp-netbox`."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ara.mcp.netbox import NetBoxSettings, build_netbox_server
from ara.mcp.netbox_client import NetBoxClient
from ara.mcp.netbox_models import compute_non_overlapping_utilization

_STATIC_RESPONSES: dict[str, dict[str, Any]] = {
    "/api/dcim/sites/": {
        "count": 2,
        "results": [
            {
                "id": 1,
                "name": "NYC Core",
                "slug": "nyc-core",
                "status": {"value": "active"},
                "region": {"slug": "us-east"},
                "tenant": {"id": 10, "name": "Core Platform"},
            },
            {
                "id": 2,
                "name": "FRA Edge",
                "slug": "fra-edge",
                "status": {"value": "active"},
                "region": {"slug": "eu-west"},
                "tenant": {"id": 11, "name": "Edge Network"},
            },
        ],
    },
    "/api/ipam/prefixes/": {
        "count": 3,
        "results": [
            {
                "id": 1,
                "prefix": "10.10.0.0/28",
                "status": {"value": "active"},
                "scope_type": "dcim.site",
                "scope_id": 1,
                "scope": {"id": 1, "slug": "nyc-core"},
                "tenant": {"id": 10, "name": "Core Platform"},
                "is_pool": False,
            },
            {
                "id": 2,
                "prefix": "10.10.0.0/29",
                "status": {"value": "active"},
                "scope_type": "dcim.site",
                "scope_id": 1,
                "scope": {"id": 1, "slug": "nyc-core"},
                "tenant": {"id": 10, "name": "Core Platform"},
                "is_pool": False,
            },
            {
                "id": 3,
                "prefix": "10.20.0.0/28",
                "status": {"value": "active"},
                "scope_type": "dcim.site",
                "scope_id": 2,
                "scope": {"id": 2, "slug": "fra-edge"},
                "tenant": {"id": 11, "name": "Edge Network"},
                "is_pool": False,
            },
        ],
    },
    "/api/tenancy/contacts/": {"count": 2, "results": []},
    "/api/tenancy/contacts/101/": {
        "id": 101,
        "name": "Alice Chen",
        "email": "alice@infra.example",
        "phone": "+1-555-0101",
        "title": "Lead",
    },
    "/api/tenancy/contacts/102/": {
        "id": 102,
        "name": "Bob Meyer",
        "email": "bob@infra.example",
        "phone": "+1-555-0102",
        "title": "Ops",
    },
    "/api/dcim/devices/": {
        "count": 1,
        "results": [
            {
                "id": 1,
                "name": "nyc-sw-01",
                "status": {"value": "active"},
                "site": {"id": 1, "slug": "nyc-core"},
                "role": {"slug": "core-switch"},
                "device_type": {"model": "DCS-7050SX"},
                "tenant": {"id": 10, "name": "Core Platform"},
            }
        ],
    },
    "/api/dcim/devices/1/": {
        "id": 1,
        "name": "nyc-sw-01",
        "status": {"value": "active"},
        "site": {"id": 1, "name": "NYC Core", "slug": "nyc-core"},
        "role": {"slug": "core-switch"},
        "device_type": {"model": "DCS-7050SX"},
        "tenant": {"id": 10, "name": "Core Platform"},
    },
    "/api/dcim/interfaces/": {
        "count": 1,
        "results": [{"id": 50, "name": "Management1", "type": {"value": "1000base-t"}, "enabled": True}],
    },
    "/api/extras/journal-entries/": {
        "count": 1,
        "results": [{"id": 70, "kind": {"value": "warning"}, "comments": "BGP flap", "created": "2026-12-06T12:00:00Z"}],
    },
    "/api/core/object-changes/": {
        "count": 1,
        "results": [
            {
                "id": 42,
                "time": "2026-12-06T12:01:00Z",
                "action": {"value": "update"},
                "changed_object_type": "dcim.device",
                "changed_object_id": 1,
                "changed_object": {"display": "nyc-sw-01"},
                "user_name": "admin",
            }
        ],
    },
}

_IPS_BY_PARENT: dict[str, list[dict[str, str]]] = {
    "10.10.0.0/28": [{"address": f"10.10.0.{i}/28"} for i in range(1, 13)],
    "10.10.0.0/29": [{"address": f"10.10.0.{i}/29"} for i in range(1, 7)],
    "10.20.0.0/28": [{"address": f"10.20.0.{i}/28"} for i in range(1, 5)],
}

_CONTACT_ASSIGNMENTS: dict[tuple[str | None, str | None], list[dict[str, Any]]] = {
    ("dcim.site", "1"): [
        {
            "contact": {"id": 101, "name": "Alice Chen"},
            "role": {"name": "Owner"},
            "priority": {"value": "primary"},
            "object_type": "dcim.site",
            "object_id": 1,
        }
    ],
    ("tenancy.tenant", "11"): [
        {
            "contact": {"id": 102, "name": "Bob Meyer"},
            "role": {"name": "Owner"},
            "priority": {"value": "primary"},
            "object_type": "tenancy.tenant",
            "object_id": 11,
        }
    ],
}


def _make_mock_netbox_transport(seen_auth: list[str]) -> httpx2.MockTransport:
    def _handler(request: httpx2.Request) -> httpx2.Response:
        seen_auth.append(request.headers.get("authorization", ""))
        path = request.url.path
        params = dict(request.url.params)
        if path in _STATIC_RESPONSES:
            return httpx2.Response(200, json=_STATIC_RESPONSES[path])
        if path == "/api/ipam/ip-addresses/":
            ips = _IPS_BY_PARENT.get(params.get("parent", ""), [])
            return httpx2.Response(200, json={"count": len(ips), "results": ips})
        if path == "/api/tenancy/contact-assignments/":
            rows = _CONTACT_ASSIGNMENTS.get((params.get("object_type"), params.get("object_id")), [])
            return httpx2.Response(200, json={"count": len(rows), "results": rows})
        return httpx2.Response(404, json={"detail": f"Not found: {path}"})

    return httpx2.MockTransport(_handler)


def test_non_overlapping_utilization_excludes_nested_prefixes_and_dedupes_ips() -> None:
    """Nested child prefixes never double-count site capacity and duplicate host IPs count once."""
    util = compute_non_overlapping_utilization(
        prefixes=[("10.10.0.0/28", False), ("10.10.0.0/29", False), ("10.10.0.8/29", False)],
        ip_addresses=[
            *[f"10.10.0.{i}/28" for i in range(1, 13)],
            "10.10.0.1/29",
            "192.168.1.1/24",
        ],
        family=4,
    )
    assert util.top_level_prefix_count == 1
    assert util.nested_prefix_count == 2
    assert util.usable_ips == 14
    assert util.allocated_ips == 12
    assert util.utilization_pct == 85.7


def test_netbox_mcp_tools_annotations_schemas_and_queries() -> None:
    """Verify readOnlyHint annotations, typed schemas, site utilization rollup, tenant fallback contact, and errors."""
    seen_auth: list[str] = []
    settings = NetBoxSettings(url="http://netbox.local", token="abc123")
    nb_client = NetBoxClient(settings, transport=_make_mock_netbox_transport(seen_auth))
    server = build_netbox_server(settings, client=nb_client)

    async def _run() -> None:
        await nb_client.open()
        try:
            async with Client(server) as client:
                tools = {t.name: t for t in await client.list_tools()}
                read_only_tools = {
                    "list_sites",
                    "list_prefixes",
                    "list_contacts",
                    "list_devices",
                    "get_device_detail",
                    "list_changelog",
                    "preview_device_status_change",
                }
                assert set(tools) == read_only_tools | {"apply_device_status_change"}
                for name, tool in tools.items():
                    assert tool.output_schema is not None
                    assert tool.annotations is not None
                    if name in read_only_tools:
                        assert tool.annotations.read_only_hint is True
                        assert tool.annotations.destructive_hint is False
                    else:
                        assert tool.annotations.read_only_hint is False
                        assert tool.annotations.destructive_hint is True

                sites = (await client.call_tool("list_sites", {})).structured_content
                assert sites is not None
                by_slug: dict[str, Any] = {s["slug"]: s for s in sites["items"]}
                assert by_slug["nyc-core"]["ipv4_utilization_pct"] == 85.7
                assert by_slug["nyc-core"]["top_level_prefix_count"] == 1
                assert by_slug["nyc-core"]["owner_contact"]["email"] == "alice@infra.example"
                assert by_slug["fra-edge"]["ipv4_utilization_pct"] == 28.6
                assert by_slug["fra-edge"]["owner_contact"]["email"] == "bob@infra.example"

                prefixes = (await client.call_tool("list_prefixes", {"site_id": 1})).structured_content
                assert prefixes is not None
                assert {p["prefix"]: p["is_nested"] for p in prefixes["items"]} == {
                    "10.10.0.0/28": False,
                    "10.10.0.0/29": True,
                }

                detail = (await client.call_tool("get_device_detail", {"device_id": 1})).structured_content
                assert detail is not None
                assert detail["interfaces"][0]["name"] == "Management1"
                assert detail["journal_entries"][0]["comments"] == "BGP flap"

                clog = (await client.call_tool("list_changelog", {"after_id": 40})).structured_content
                assert clog is not None
                assert clog["last_id"] == 42
                assert clog["items"][0]["object_repr"] == "nyc-sw-01"

                summary_res = await client.read_resource("netbox://summary")
                parsed_summary = json.loads(summary_res[0].text)
                assert parsed_summary["site_count"] == 2 and parsed_summary["device_count"] == 1

                with pytest.raises(ToolError, match="not found"):
                    await client.call_tool("get_device_detail", {"device_id": 999})
        finally:
            await nb_client.close()

    asyncio.run(_run())
    assert seen_auth and all(h == "Token abc123" for h in seen_auth)
