"""Idempotent Phase 0 seeder for the NetBox + Kestra battle-test lab.

Seeds two NetBox sites (one >75% IPv4 utilized with nested prefixes, one <50%
utilized), tenants with owner contacts, sample devices with journal entries,
and a live Kestra `ops/site-health-audit` flow with correlated SUCCESS and
FAILED executions carrying immutable NetBox `site_id` labels.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx2

REPO_ROOT = Path(__file__).resolve().parents[2]
FLOWS_DIR = Path(__file__).resolve().parent / "flows"


def _load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        raise FileNotFoundError(f"Lab env file not found: {path}. Run `make infra-ops-up` first.")
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip()
    return values


async def _wait_until_ready(
    client: httpx2.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    auth: tuple[str, str] | None = None,
    label: str,
    timeout_s: float = 240.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    last_err = "not checked"
    while time.monotonic() < deadline:
        try:
            resp = await client.get(url, headers=headers, auth=auth, timeout=5.0)
            if 200 <= resp.status_code < 400:
                print(f"[ready] {label} ({url}) -> HTTP {resp.status_code}", flush=True)
                return
            last_err = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(2.5)
    raise RuntimeError(f"Timed out waiting for {label} at {url} (last: {last_err})")


async def _nb_get_or_create(
    client: httpx2.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    endpoint: str,
    lookup_params: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/{endpoint.strip('/')}/"
    resp = await client.get(url, headers=headers, params=lookup_params)
    resp.raise_for_status()
    results = resp.json().get("results") or []
    if results:
        return dict(results[0])
    created = await client.post(url, headers=headers, json=payload)
    if created.status_code >= 400:
        raise RuntimeError(f"NetBox POST {url} failed ({created.status_code}): {created.text[:400]}")
    return dict(created.json())


async def _seed_netbox(
    client: httpx2.AsyncClient,
    base_url: str,
    token: str,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Token {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    await _wait_until_ready(client, f"{base_url}/api/status/", headers=headers, label="NetBox")

    us_east = await _nb_get_or_create(
        client, base_url, headers, "dcim/regions",
        {"slug": "us-east"}, {"name": "US East", "slug": "us-east"},
    )
    eu_west = await _nb_get_or_create(
        client, base_url, headers, "dcim/regions",
        {"slug": "eu-west"}, {"name": "EU West", "slug": "eu-west"},
    )

    core_tenant = await _nb_get_or_create(
        client, base_url, headers, "tenancy/tenants",
        {"slug": "core-platform"},
        {"name": "Core Platform", "slug": "core-platform", "description": "Primary production infrastructure"},
    )
    edge_tenant = await _nb_get_or_create(
        client, base_url, headers, "tenancy/tenants",
        {"slug": "edge-network"},
        {"name": "Edge Network", "slug": "edge-network", "description": "Regional edge routing"},
    )

    owner_role = await _nb_get_or_create(
        client, base_url, headers, "tenancy/contact-roles",
        {"slug": "owner"}, {"name": "Owner", "slug": "owner"},
    )
    alice = await _nb_get_or_create(
        client, base_url, headers, "tenancy/contacts",
        {"email": "alice.chen@infra.example"},
        {"name": "Alice Chen", "title": "Core Platform Lead", "email": "alice.chen@infra.example", "phone": "+1-555-0101"},
    )
    bob = await _nb_get_or_create(
        client, base_url, headers, "tenancy/contacts",
        {"email": "bob.meyer@infra.example"},
        {"name": "Bob Meyer", "title": "Edge Ops Lead", "email": "bob.meyer@infra.example", "phone": "+1-555-0102"},
    )

    nyc_site = await _nb_get_or_create(
        client, base_url, headers, "dcim/sites",
        {"slug": "nyc-core"},
        {
            "name": "NYC Core",
            "slug": "nyc-core",
            "status": "active",
            "region": us_east["id"],
            "tenant": core_tenant["id"],
            "description": "Primary US East core datacenter (high IPv4 pressure fixture)",
        },
    )
    fra_site = await _nb_get_or_create(
        client, base_url, headers, "dcim/sites",
        {"slug": "fra-edge"},
        {
            "name": "FRA Edge",
            "slug": "fra-edge",
            "status": "active",
            "region": eu_west["id"],
            "tenant": edge_tenant["id"],
            "description": "EU West edge PoP (healthy utilization fixture)",
        },
    )

    for obj_type, obj_id, contact_id in (
        ("tenancy.tenant", core_tenant["id"], alice["id"]),
        ("dcim.site", nyc_site["id"], alice["id"]),
        ("tenancy.tenant", edge_tenant["id"], bob["id"]),
        ("dcim.site", fra_site["id"], bob["id"]),
    ):
        await _nb_get_or_create(
            client, base_url, headers, "tenancy/contact-assignments",
            {"object_type": obj_type, "object_id": obj_id, "contact_id": contact_id},
            {
                "object_type": obj_type,
                "object_id": obj_id,
                "contact": contact_id,
                "role": owner_role["id"],
                "priority": "primary",
            },
        )

    # Nested + top-level prefixes on NYC Core to test non-double-counted site utilization:
    # 10.10.0.0/28 has 14 usable host addresses; 12 allocated IPs => 85.7% (>75%).
    await _nb_get_or_create(
        client, base_url, headers, "ipam/prefixes",
        {"prefix": "10.10.0.0/28"},
        {
            "prefix": "10.10.0.0/28",
            "status": "active",
            "scope_type": "dcim.site",
            "scope_id": nyc_site["id"],
            "tenant": core_tenant["id"],
            "description": "NYC Core management pool (top-level /28)",
        },
    )
    await _nb_get_or_create(
        client, base_url, headers, "ipam/prefixes",
        {"prefix": "10.10.0.0/29"},
        {
            "prefix": "10.10.0.0/29",
            "status": "active",
            "scope_type": "dcim.site",
            "scope_id": nyc_site["id"],
            "tenant": core_tenant["id"],
            "description": "NYC Core nested child /29 (must not double-count site capacity)",
        },
    )
    for host in range(1, 13):
        await _nb_get_or_create(
            client, base_url, headers, "ipam/ip-addresses",
            {"address": f"10.10.0.{host}/28"},
            {
                "address": f"10.10.0.{host}/28",
                "status": "active",
                "tenant": core_tenant["id"],
                "description": f"nyc-core node {host}",
            },
        )

    # FRA Edge: 10.20.0.0/28 (14 usable hosts); 4 allocated IPs => 28.6% (<75%).
    await _nb_get_or_create(
        client, base_url, headers, "ipam/prefixes",
        {"prefix": "10.20.0.0/28"},
        {
            "prefix": "10.20.0.0/28",
            "status": "active",
            "scope_type": "dcim.site",
            "scope_id": fra_site["id"],
            "tenant": edge_tenant["id"],
            "description": "FRA Edge management pool (/28)",
        },
    )
    for host in range(1, 5):
        await _nb_get_or_create(
            client, base_url, headers, "ipam/ip-addresses",
            {"address": f"10.20.0.{host}/28"},
            {
                "address": f"10.20.0.{host}/28",
                "status": "active",
                "tenant": edge_tenant["id"],
                "description": f"fra-edge node {host}",
            },
        )

    # Seed representative devices + interfaces + journal entry.
    mfr = await _nb_get_or_create(
        client, base_url, headers, "dcim/manufacturers",
        {"slug": "arista"}, {"name": "Arista", "slug": "arista"},
    )
    dtype = await _nb_get_or_create(
        client, base_url, headers, "dcim/device-types",
        {"slug": "dcs-7050sx"},
        {"manufacturer": mfr["id"], "model": "DCS-7050SX", "slug": "dcs-7050sx"},
    )
    sw_role = await _nb_get_or_create(
        client, base_url, headers, "dcim/device-roles",
        {"slug": "core-switch"},
        {"name": "Core Switch", "slug": "core-switch", "color": "2196f3"},
    )
    rt_role = await _nb_get_or_create(
        client, base_url, headers, "dcim/device-roles",
        {"slug": "edge-router"},
        {"name": "Edge Router", "slug": "edge-router", "color": "4caf50"},
    )

    device_specs = [
        ("nyc-sw-01", nyc_site["id"], core_tenant["id"], sw_role["id"], "active"),
        ("nyc-sw-02", nyc_site["id"], core_tenant["id"], sw_role["id"], "active"),
        ("nyc-rt-01", nyc_site["id"], core_tenant["id"], rt_role["id"], "active"),
        ("nyc-rt-02", nyc_site["id"], core_tenant["id"], rt_role["id"], "active"),
        ("fra-rt-01", fra_site["id"], edge_tenant["id"], rt_role["id"], "active"),
        ("fra-rt-02", fra_site["id"], edge_tenant["id"], rt_role["id"], "staged"),
    ]
    devices: dict[str, dict[str, Any]] = {}
    for name, site_id, tenant_id, role_id, status in device_specs:
        dev = await _nb_get_or_create(
            client, base_url, headers, "dcim/devices",
            {"name": name},
            {
                "name": name,
                "device_type": dtype["id"],
                "role": role_id,
                "site": site_id,
                "tenant": tenant_id,
                "status": status,
            },
        )
        devices[name] = dev
        await _nb_get_or_create(
            client, base_url, headers, "dcim/interfaces",
            {"device_id": dev["id"], "name": "Management1"},
            {"device": dev["id"], "name": "Management1", "type": "1000base-t"},
        )

    await _nb_get_or_create(
        client, base_url, headers, "extras/journal-entries",
        {"assigned_object_type": "dcim.device", "assigned_object_id": devices["nyc-sw-01"]["id"]},
        {
            "assigned_object_type": "dcim.device",
            "assigned_object_id": devices["nyc-sw-01"]["id"],
            "kind": "warning",
            "comments": "Baseline lab fixture: observed intermittent BGP flap during maintenance window.",
        },
    )

    return {
        "nyc_site": nyc_site,
        "fra_site": fra_site,
        "core_tenant": core_tenant,
        "edge_tenant": edge_tenant,
        "devices": {name: d["id"] for name, d in devices.items()},
    }


async def _detect_kestra_prefix(
    client: httpx2.AsyncClient,
    base_url: str,
    auth: tuple[str, str],
) -> str:
    for prefix in ("/api/v1/main", "/api/v1"):
        resp = await client.get(f"{base_url}{prefix}/flows/search", auth=auth, params={"size": 1})
        if resp.status_code == 200:
            return prefix
    raise RuntimeError(f"Could not detect Kestra API prefix at {base_url}")


async def _upsert_kestra_flow(
    client: httpx2.AsyncClient,
    base_url: str,
    prefix: str,
    auth: tuple[str, str],
    namespace: str,
    flow_id: str,
    yaml_path: Path,
) -> dict[str, Any]:
    flow_yaml = yaml_path.read_text(encoding="utf-8")
    put_url = f"{base_url}{prefix}/flows/{namespace}/{flow_id}"
    resp = await client.put(
        put_url,
        auth=auth,
        headers={"Content-Type": "application/x-yaml"},
        content=flow_yaml.encode("utf-8"),
    )
    if resp.status_code == 404:
        resp = await client.post(
            f"{base_url}{prefix}/flows",
            auth=auth,
            headers={"Content-Type": "application/x-yaml"},
            content=flow_yaml.encode("utf-8"),
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Kestra flow upsert ({namespace}/{flow_id}) failed ({resp.status_code}): {resp.text[:400]}")
    return dict(resp.json())


async def _seed_kestra(
    client: httpx2.AsyncClient,
    base_url: str,
    auth: tuple[str, str],
    *,
    nyc_site_id: int,
    fra_site_id: int,
    netbox_token: str,
) -> dict[str, Any]:
    await _wait_until_ready(client, f"{base_url}/api/v1/configs", auth=auth, label="Kestra")
    prefix = await _detect_kestra_prefix(client, base_url, auth)

    flow_obj = await _upsert_kestra_flow(
        client, base_url, prefix, auth, "ops", "site-health-audit", FLOWS_DIR / "site-health-audit.yaml"
    )
    maint_obj = await _upsert_kestra_flow(
        client, base_url, prefix, auth, "ops", "device-maintenance-window", FLOWS_DIR / "device-maintenance-window.yaml"
    )

    # Check if seeded executions for these sites already exist so re-running seed is idempotent.
    search_resp = await client.get(
        f"{base_url}{prefix}/executions/search",
        auth=auth,
        params={"namespace": "ops", "flowId": "site-health-audit", "size": 25},
    )
    search_resp.raise_for_status()
    existing = search_resp.json().get("results") or []
    seen_pairs: set[tuple[str, str]] = set()
    for ex in existing:
        inputs = ex.get("inputs") or {}
        state_cur = (ex.get("state") or {}).get("current", "")
        if "site_id" in inputs:
            seen_pairs.add((str(inputs["site_id"]), str(state_cur)))

    triggered: list[dict[str, Any]] = []
    targets = [
        (nyc_site_id, "nyc-core", True, "FAILED"),
        (fra_site_id, "fra-edge", False, "SUCCESS"),
    ]
    for site_id, slug, fail_flag, expected_state in targets:
        if (str(site_id), expected_state) in seen_pairs:
            continue
        exec_url = f"{base_url}{prefix}/executions/ops/site-health-audit"
        run_resp = await client.post(
            exec_url,
            auth=auth,
            params={"wait": "true"},
            files={
                "site_id": (None, str(site_id)),
                "site_slug": (None, slug),
                "simulate_failure": (None, "true" if fail_flag else "false"),
                "netbox_token": (None, netbox_token),
            },
            timeout=60.0,
        )
        if run_resp.status_code >= 400:
            raise RuntimeError(
                f"Kestra execution trigger for {slug} failed ({run_resp.status_code}): {run_resp.text[:400]}"
            )
        ex_data = run_resp.json()
        triggered.append(
            {
                "id": ex_data.get("id"),
                "site_id": site_id,
                "site_slug": slug,
                "state": (ex_data.get("state") or {}).get("current"),
            }
        )

    return {
        "api_prefix": prefix,
        "flow": f"{flow_obj.get('namespace')}/{flow_obj.get('id')}@rev{flow_obj.get('revision')}",
        "maintenance_flow": f"{maint_obj.get('namespace')}/{maint_obj.get('id')}@rev{maint_obj.get('revision')}",
        "triggered": triggered,
        "existing_count": len(existing),
    }


async def main() -> None:
    config_dir = Path(
        os.environ.get("ARA_CONFIG_DIR")
        or os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")) + "/ara"
    )
    env_file = Path(os.environ.get("ARA_INFRA_OPS_ENV_FILE") or (config_dir / "infra-ops.env"))
    env = _load_env_file(env_file)

    netbox_url = f"http://127.0.0.1:{env.get('NETBOX_HOST_PORT', '8080')}"
    kestra_url = f"http://127.0.0.1:{env.get('KESTRA_HOST_PORT', '8081')}"
    netbox_token = env["NETBOX_API_TOKEN"]
    kestra_auth = (env["KESTRA_USERNAME"], env["KESTRA_PASSWORD"])

    async with httpx2.AsyncClient(timeout=30.0) as client:
        nb_summary = await _seed_netbox(client, netbox_url, netbox_token)
        k_summary = await _seed_kestra(
            client,
            kestra_url,
            kestra_auth,
            nyc_site_id=int(nb_summary["nyc_site"]["id"]),
            fra_site_id=int(nb_summary["fra_site"]["id"]),
            netbox_token=netbox_token,
        )

    print(
        json.dumps(
            {
                "netbox_url": netbox_url,
                "kestra_url": kestra_url,
                "sites": {
                    "nyc-core": nb_summary["nyc_site"]["id"],
                    "fra-edge": nb_summary["fra_site"]["id"],
                },
                "devices": nb_summary["devices"],
                "kestra": k_summary,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
