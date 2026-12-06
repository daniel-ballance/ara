"""Async `httpx2` Fleet (`osquery`) REST client with optional deterministic demo fixture."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx2
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from ara.mcp.fleet_models import (
    MAX_PAGE_SIZE,
    HostDetail,
    HostList,
    HostPolicyState,
    HostSummary,
    LiveQueryPlan,
    LiveQueryResult,
    LiveQueryRow,
    LiveQueryTarget,
    PolicyList,
    PolicySummary,
    compute_fleet_plan_digest,
)


class FleetClientError(RuntimeError):
    """Sanitized Fleet BFF client error."""


class FleetSettings(BaseSettings):
    """Configuration for the Ara Fleet (`osquery`) MCP server (`ARA_MCP_FLEET_*`)."""

    model_config = SettingsConfigDict(
        env_prefix="ARA_MCP_FLEET_",
        extra="ignore",
    )

    url: str = Field(default="http://127.0.0.1:8082", description="Fleet server base URL.")
    token: str = Field(default="", description="Fleet API bearer token.")
    demo: bool = Field(default=False, description="Serve deterministic in-memory osquery dataset.")
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    default_page_size: int = Field(default=50, ge=1, le=MAX_PAGE_SIZE)


def _demo_hosts() -> list[dict[str, Any]]:
    return [
        {
            "host_id": 101, "hostname": "nyc-edge-gw-01", "platform": "ubuntu",
            "os_version": "Ubuntu 24.04.2 LTS", "status": "online", "primary_ip": "10.10.1.11",
            "osquery_version": "5.14.1", "site_slug": "nyc-core", "memory_gb": 32.0,
            "cpu_cores": 8, "uptime_hours": 412, "failing_policies_count": 0,
            "policies": [
                {"policy_id": 1, "name": "Disk encryption enabled", "response": "pass"},
                {"policy_id": 2, "name": "SSH password auth disabled", "response": "pass"},
            ],
        },
        {
            "host_id": 102, "hostname": "nyc-k8s-node-02", "platform": "ubuntu",
            "os_version": "Ubuntu 24.04.2 LTS", "status": "online", "primary_ip": "10.10.1.22",
            "osquery_version": "5.14.1", "site_slug": "nyc-core", "memory_gb": 64.0,
            "cpu_cores": 16, "uptime_hours": 188, "failing_policies_count": 1,
            "policies": [
                {"policy_id": 1, "name": "Disk encryption enabled", "response": "pass"},
                {"policy_id": 2, "name": "SSH password auth disabled", "response": "fail"},
            ],
        },
        {
            "host_id": 103, "hostname": "fra-edge-gw-01", "platform": "fedora",
            "os_version": "Fedora 44", "status": "online", "primary_ip": "10.20.1.11",
            "osquery_version": "5.14.1", "site_slug": "fra-edge", "memory_gb": 16.0,
            "cpu_cores": 4, "uptime_hours": 72, "failing_policies_count": 0,
            "policies": [
                {"policy_id": 1, "name": "Disk encryption enabled", "response": "pass"},
                {"policy_id": 2, "name": "SSH password auth disabled", "response": "pass"},
            ],
        },
        {
            "host_id": 104, "hostname": "fra-build-02", "platform": "ubuntu",
            "os_version": "Ubuntu 24.04.1 LTS", "status": "offline", "primary_ip": "10.20.1.24",
            "osquery_version": "5.13.0", "site_slug": "fra-edge", "memory_gb": 32.0,
            "cpu_cores": 8, "uptime_hours": 0, "failing_policies_count": 1,
            "policies": [
                {"policy_id": 1, "name": "Disk encryption enabled", "response": "fail"},
                {"policy_id": 2, "name": "SSH password auth disabled", "response": "pass"},
            ],
        },
    ]


def _demo_policies() -> list[PolicySummary]:
    return [
        PolicySummary(
            policy_id=1,
            name="Disk encryption enabled",
            description="Verifies dm-crypt / LUKS or FileVault disk encryption is enabled.",
            query="SELECT 1 FROM disk_encryption WHERE encrypted = 1;",
            passing_host_count=3,
            failing_host_count=1,
        ),
        PolicySummary(
            policy_id=2,
            name="SSH password auth disabled",
            description="Ensures sshd_config disables PasswordAuthentication.",
            query="SELECT 1 FROM augeas WHERE path='/etc/ssh/sshd_config' AND label='PasswordAuthentication' AND value='no';",
            passing_host_count=3,
            failing_host_count=1,
        ),
    ]


class FleetClient:
    """Bounded async Fleet (`osquery`) client using `httpx2`."""

    def __init__(
        self,
        settings: FleetSettings,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._demo = settings.demo or settings.url.startswith("demo://")
        self._hosts = _demo_hosts()
        self._campaign_seq = 500
        headers: dict[str, str] = {"Accept": "application/json"}
        if settings.token:
            headers["Authorization"] = f"Bearer {settings.token}"
        self._client = httpx2.AsyncClient(
            base_url=settings.url.rstrip("/") if not self._demo else "http://demo.fleet.local",
            headers=headers,
            timeout=settings.timeout_seconds,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            resp = await self._client.get(path, params=params)
        except httpx2.HTTPError as exc:
            raise FleetClientError(f"Fleet request failed: {exc}") from None
        if resp.status_code in (401, 403):
            raise FleetClientError(f"Fleet authentication failed ({resp.status_code}).")
        if resp.status_code == 404:
            raise FleetClientError(f"Fleet resource not found: {path}")
        if resp.status_code >= 400:
            raise FleetClientError(f"Fleet returned HTTP {resp.status_code} for {path}.")
        body = resp.json()
        return body if isinstance(body, dict) else {}

    async def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._client.post(path, json=payload)
        except httpx2.HTTPError as exc:
            raise FleetClientError(f"Fleet POST failed: {exc}") from None
        if resp.status_code in (401, 403):
            raise FleetClientError(f"Fleet authentication failed ({resp.status_code}).")
        if resp.status_code >= 400:
            raise FleetClientError(f"Fleet returned HTTP {resp.status_code} for POST {path}.")
        body = resp.json()
        return body if isinstance(body, dict) else {}

    async def list_hosts(
        self,
        *,
        status: str | None = None,
        platform: str | None = None,
        site_slug: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> HostList:
        cap = max(1, min(limit, MAX_PAGE_SIZE))
        if self._demo:
            rows = list(self._hosts)
            if status:
                rows = [r for r in rows if r["status"].lower() == status.lower()]
            if platform:
                rows = [r for r in rows if r["platform"].lower() == platform.lower()]
            if site_slug:
                rows = [r for r in rows if (r.get("site_slug") or "").lower() == site_slug.lower()]
            if query:
                q = query.lower()
                rows = [r for r in rows if q in r["hostname"].lower() or q in r["os_version"].lower()]
            total = len(rows)
            sliced = rows[offset : offset + cap]
            items = [
                HostSummary(**{k: r[k] for k in HostSummary.model_fields if k in r})
                for r in sliced
            ]
            nxt = offset + cap if (offset + cap) < total else None
            return HostList(items=items, total=total, next_offset=nxt)

        page = offset // cap
        params: dict[str, Any] = {"page": page, "per_page": cap}
        if status:
            params["status"] = status
        if query:
            params["query"] = query
        data = await self._get_json("/api/v1/fleet/hosts", params=params)
        raw_hosts = data.get("hosts") or []
        items = [
            HostSummary(
                host_id=int(h["id"]),
                hostname=str(h.get("hostname") or h.get("display_name") or h["id"]),
                platform=str(h.get("platform") or "unknown"),
                os_version=str(h.get("os_version") or ""),
                status=str(h.get("status") or "unknown"),
                primary_ip=h.get("primary_ip"),
                osquery_version=str(h.get("osquery_version") or ""),
                failing_policies_count=int((h.get("issues") or {}).get("failing_policies_count", 0)),
            )
            for h in raw_hosts
            if isinstance(h, dict) and h.get("id") is not None
        ]
        return HostList(items=items, total=len(items), next_offset=None)

    async def get_host_detail(self, host_id: int) -> HostDetail:
        if self._demo:
            hit = next((h for h in self._hosts if h["host_id"] == host_id), None)
            if hit is None:
                raise FleetClientError(f"Host {host_id} not found.")
            return HostDetail(
                **{k: hit[k] for k in HostDetail.model_fields if k in hit and k != "policies"},
                policies=[HostPolicyState(**p) for p in hit.get("policies", [])],
            )
        data = await self._get_json(f"/api/v1/fleet/hosts/{host_id}")
        h = data.get("host") if isinstance(data.get("host"), dict) else data
        policies = [
            HostPolicyState(
                policy_id=int(p["id"]),
                name=str(p.get("name") or p["id"]),
                response=str(p.get("response") or "unknown"),
            )
            for p in (h.get("policies") or [])
            if isinstance(p, dict) and p.get("id") is not None
        ]
        return HostDetail(
            host_id=int(h["id"]),
            hostname=str(h.get("hostname") or h["id"]),
            platform=str(h.get("platform") or "unknown"),
            os_version=str(h.get("os_version") or ""),
            status=str(h.get("status") or "unknown"),
            primary_ip=h.get("primary_ip"),
            osquery_version=str(h.get("osquery_version") or ""),
            memory_gb=round(float(h.get("memory", 0)) / (1024**3), 1),
            cpu_cores=int(h.get("cpu_logical_cores") or 0),
            uptime_hours=int(h.get("uptime", 0) // (3600 * 10**9)),
            policies=policies,
        )

    async def list_policies(self) -> PolicyList:
        if self._demo:
            items = _demo_policies()
            return PolicyList(items=items, total=len(items))
        data = await self._get_json("/api/v1/fleet/global/policies")
        raw = data.get("policies") or []
        items = [
            PolicySummary(
                policy_id=int(p["id"]),
                name=str(p.get("name") or p["id"]),
                description=str(p.get("description") or ""),
                query=str(p.get("query") or ""),
                passing_host_count=int(p.get("passing_host_count") or 0),
                failing_host_count=int(p.get("failing_host_count") or 0),
            )
            for p in raw
            if isinstance(p, dict) and p.get("id") is not None
        ]
        return PolicyList(items=items, total=len(items))

    async def preview_live_query(self, host_ids: Sequence[int], query_sql: str) -> LiveQueryPlan:
        cleaned_sql = query_sql.strip()
        if not cleaned_sql.upper().startswith("SELECT "):
            raise FleetClientError("Live osquery SQL must be a read-only SELECT statement.")
        unique_ids = sorted({int(hid) for hid in host_ids})
        if not unique_ids:
            raise FleetClientError("At least one host_id is required.")

        targets: list[LiveQueryTarget] = []
        warnings: list[str] = []
        for hid in unique_ids:
            detail = await self.get_host_detail(hid)
            targets.append(LiveQueryTarget(host_id=detail.host_id, hostname=detail.hostname, status=detail.status))
            if detail.status != "online":
                warnings.append(f"Host {detail.hostname} (#{detail.host_id}) is currently {detail.status}.")

        digest = compute_fleet_plan_digest(
            {
                "query_sql": cleaned_sql,
                "targets": [t.model_dump(mode="json") for t in targets],
            }
        )
        return LiveQueryPlan(
            query_sql=cleaned_sql,
            targets=targets,
            affected_count=len(targets),
            warnings=warnings,
            plan_digest=digest,
            summary=f"Run live osquery on {len(targets)} host(s).",
        )

    async def run_live_query(
        self,
        host_ids: Sequence[int],
        query_sql: str,
        *,
        plan_digest: str,
    ) -> LiveQueryResult:
        live_plan = await self.preview_live_query(host_ids, query_sql)
        if live_plan.plan_digest != plan_digest.strip():
            raise FleetClientError(
                f"Live query plan drift detected (expected {plan_digest!r}, live {live_plan.plan_digest!r}). "
                "Re-preview before running."
            )
        if self._demo:
            self._campaign_seq += 1
            rows: list[LiveQueryRow] = []
            for target in live_plan.targets:
                if target.status == "online":
                    rows.append(
                        LiveQueryRow(
                            host_id=target.host_id,
                            hostname=target.hostname,
                            rows=[{"hostname": target.hostname, "status": target.status, "query": live_plan.query_sql}],
                        )
                    )
            return LiveQueryResult(
                campaign_id=self._campaign_seq,
                query_sql=live_plan.query_sql,
                plan_digest=live_plan.plan_digest,
                responded_hosts=len(rows),
                results=rows,
                summary=f"Campaign #{self._campaign_seq} returned rows from {len(rows)}/{len(live_plan.targets)} online hosts.",
            )

        data = await self._post_json(
            "/api/v1/fleet/queries/run",
            {"query": live_plan.query_sql, "selected": {"hosts": [t.host_id for t in live_plan.targets]}},
        )
        campaign = data.get("campaign") if isinstance(data.get("campaign"), dict) else data
        return LiveQueryResult(
            campaign_id=int(campaign.get("id") or 0),
            query_sql=live_plan.query_sql,
            plan_digest=live_plan.plan_digest,
            responded_hosts=0,
            results=[],
            summary=f"Dispatched Fleet live query campaign #{campaign.get('id', 0)}.",
        )
