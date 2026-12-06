"""Read-only async NetBox v4 REST API client (`httpx2`).

Pure standalone module using `httpx2` + `pydantic-settings` (zero `ara-core` imports).
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
import ipaddress
from typing import Any

import httpx2
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from ara.mcp.netbox_models import (
    MAX_PAGE_SIZE,
    VALID_DEVICE_STATUSES,
    ChangeLogEntry,
    ChangeLogList,
    ContactList,
    ContactSummary,
    DeviceDetail,
    DeviceList,
    DeviceMutationPlan,
    DeviceMutationResult,
    DeviceMutationTarget,
    DeviceStatusValue,
    DeviceSummary,
    InterfaceSummary,
    JournalEntrySummary,
    NetBoxSummaryResource,
    PrefixList,
    PrefixSummary,
    SiteList,
    SiteSummary,
    compute_device_plan_digest,
    compute_non_overlapping_utilization,
)

__all__ = [
    "MAX_PAGE_SIZE",
    "VALID_DEVICE_STATUSES",
    "ChangeLogEntry",
    "ChangeLogList",
    "ContactList",
    "ContactSummary",
    "DeviceDetail",
    "DeviceList",
    "DeviceMutationPlan",
    "DeviceMutationResult",
    "DeviceMutationTarget",
    "DeviceStatusValue",
    "DeviceSummary",
    "InterfaceSummary",
    "JournalEntrySummary",
    "NetBoxClient",
    "NetBoxClientError",
    "NetBoxSettings",
    "NetBoxSummaryResource",
    "PrefixList",
    "PrefixSummary",
    "SiteList",
    "SiteSummary",
    "compute_non_overlapping_utilization",
]


class NetBoxClientError(RuntimeError):
    """Actionable upstream NetBox HTTP/API error."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class NetBoxSettings(BaseSettings):
    """Configuration for the Ara NetBox MCP server (`ARA_MCP_NETBOX_*`)."""

    model_config = SettingsConfigDict(
        env_prefix="ARA_MCP_NETBOX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    url: str = "http://127.0.0.1:8080"
    """Base URL of the NetBox instance (e.g. `http://127.0.0.1:8080`)."""

    token: str = ""
    """NetBox API token (sent via `Authorization: Token <token>` or `Bearer`)."""

    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    default_page_size: int = Field(default=50, ge=1, le=MAX_PAGE_SIZE)
    mask_error_details: bool = True


def _choice_value(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("value") or raw.get("label") or "")
    return str(raw or "")


def _nested_str(obj: Any, key: str) -> str | None:
    if isinstance(obj, dict) and obj.get(key) is not None:
        return str(obj[key])
    return None


def _nested_int(obj: Any, key: str) -> int | None:
    if isinstance(obj, dict) and isinstance(obj.get(key), int):
        return int(obj[key])
    return None


def _prefix_site_meta(raw: dict[str, Any]) -> tuple[int | None, str | None]:
    scope_type = str(raw.get("scope_type") or "")
    scope = raw.get("scope")
    if scope_type == "dcim.site":
        scope_id = _nested_int(scope, "id") or (
            raw.get("scope_id") if isinstance(raw.get("scope_id"), int) else None
        )
        return scope_id, _nested_str(scope, "slug")
    site = raw.get("site")
    if isinstance(site, dict):
        return _nested_int(site, "id"), _nested_str(site, "slug")
    return None, None


def _top_level_v4_networks(site_prefixes: list[tuple[str, bool]]) -> list[ipaddress.IPv4Network]:
    parsed: list[ipaddress.IPv4Network] = []
    for cidr, _ in site_prefixes:
        try:
            net = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            continue
        if isinstance(net, ipaddress.IPv4Network):
            parsed.append(net)
    return [
        net
        for net in parsed
        if not any(net != other and net.subnet_of(other) for other in parsed)
    ]


class NetBoxClient:
    """Read-only async NetBox v4 REST API client."""

    def __init__(
        self,
        settings: NetBoxSettings,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._base_url = settings.url.rstrip("/")
        self._transport = transport
        self._http: httpx2.AsyncClient | None = None
        self._idempotency_receipts: OrderedDict[str, DeviceMutationResult] = OrderedDict()

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        token = self.settings.token.strip()
        if token:
            prefix = "Bearer" if token.startswith("nbt_") else "Token"
            headers["Authorization"] = f"{prefix} {token}"
        return headers

    async def open(self) -> None:
        if self._http is None:
            self._http = httpx2.AsyncClient(
                base_url=self._base_url,
                headers=self._headers(),
                timeout=self.settings.timeout_seconds,
                transport=self._transport,
            )

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._http is None:
            await self.open()
        assert self._http is not None
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            resp = await self._http.get(f"/api/{path.strip('/')}/", params=clean_params)
        except Exception as exc:
            raise NetBoxClientError(f"NetBox request failed for {path}: {exc}") from exc
        if resp.status_code == 404:
            raise NetBoxClientError(f"NetBox resource not found: {path}", status_code=404)
        if resp.status_code >= 400:
            raise NetBoxClientError(
                f"NetBox API error ({resp.status_code}) on {path}: {resp.text[:240]}",
                status_code=resp.status_code,
            )
        return dict(resp.json())

    async def _fetch_prefix_ips(self, cidr: str) -> list[str]:
        data = await self._get("ipam/ip-addresses", {"parent": cidr, "limit": MAX_PAGE_SIZE})
        return [str(item.get("address", "")) for item in (data.get("results") or []) if item.get("address")]

    async def list_contacts(
        self,
        *,
        tenant_id: int | None = None,
        site_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ContactList:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if site_id is not None:
            params["object_type"] = "dcim.site"
            params["object_id"] = site_id
        elif tenant_id is not None:
            params["object_type"] = "tenancy.tenant"
            params["object_id"] = tenant_id
        data = await self._get("tenancy/contact-assignments", params)
        raw_items = data.get("results") or []
        total = int(data.get("count") or len(raw_items))
        items: list[ContactSummary] = []
        for assign in raw_items:
            contact = assign.get("contact") if isinstance(assign.get("contact"), dict) else {}
            contact_id = _nested_int(contact, "id")
            if contact_id is None:
                continue
            detail = await self._get(f"tenancy/contacts/{contact_id}")
            items.append(
                ContactSummary(
                    contact_id=contact_id,
                    name=str(detail.get("name") or contact.get("name") or ""),
                    email=str(detail.get("email") or ""),
                    phone=str(detail.get("phone") or ""),
                    title=str(detail.get("title") or ""),
                    role=_nested_str(assign.get("role"), "name"),
                    priority=_choice_value(assign.get("priority")) or None,
                    assigned_object_type=str(assign.get("object_type") or "") or None,
                    assigned_object_id=(
                        assign.get("object_id") if isinstance(assign.get("object_id"), int) else None
                    ),
                )
            )
        next_offset = offset + len(items) if offset + len(items) < total else None
        return ContactList(items=items, total=total, limit=limit, offset=offset, next_offset=next_offset)

    async def list_prefixes(
        self,
        *,
        site_id: int | None = None,
        status: str | None = None,
        min_utilization_pct: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> PrefixList:
        params: dict[str, Any] = {"limit": MAX_PAGE_SIZE, "offset": 0}
        if status:
            params["status"] = status
        raw_items = (await self._get("ipam/prefixes", params)).get("results") or []
        filtered: list[tuple[dict[str, Any], int | None, str | None]] = []
        by_scope: dict[int | None, list[ipaddress.IPv4Network | ipaddress.IPv6Network]] = {}
        for row in raw_items:
            row_site_id, row_site_slug = _prefix_site_meta(row)
            if site_id is not None and row_site_id != site_id:
                continue
            try:
                net = ipaddress.ip_network(str(row.get("prefix", "")), strict=False)
            except ValueError:
                continue
            filtered.append((row, row_site_id, row_site_slug))
            by_scope.setdefault(row_site_id, []).append(net)

        summaries: list[PrefixSummary] = []
        for row, row_site_id, row_site_slug in filtered:
            cidr = str(row.get("prefix") or "")
            net = ipaddress.ip_network(cidr, strict=False)
            is_pool = bool(row.get("is_pool", False))
            peers = by_scope.get(row_site_id, [])
            is_nested = any(net != other and net.version == other.version and net.subnet_of(other) for other in peers)
            ips = await self._fetch_prefix_ips(cidr)
            util = compute_non_overlapping_utilization([(cidr, is_pool)], ips, family=net.version)
            if min_utilization_pct is not None and util.utilization_pct < min_utilization_pct:
                continue
            summaries.append(
                PrefixSummary(
                    prefix_id=int(row["id"]),
                    prefix=cidr,
                    family=net.version,
                    status=_choice_value(row.get("status")),
                    site_id=row_site_id,
                    site_slug=row_site_slug,
                    tenant_id=_nested_int(row.get("tenant"), "id"),
                    tenant_name=_nested_str(row.get("tenant"), "name"),
                    description=str(row.get("description") or ""),
                    is_pool=is_pool,
                    is_nested=is_nested,
                    allocated_ips=util.allocated_ips,
                    usable_ips=util.usable_ips,
                    utilization_pct=util.utilization_pct,
                )
            )
        total = len(summaries)
        page = summaries[offset : offset + limit]
        next_offset = offset + len(page) if offset + len(page) < total else None
        return PrefixList(items=page, total=total, limit=limit, offset=offset, next_offset=next_offset)

    async def _resolve_site_owner(self, site_id: int, tenant_id: int | None) -> ContactSummary | None:
        contacts = await self.list_contacts(site_id=site_id, limit=5)
        if contacts.items:
            return contacts.items[0]
        if tenant_id is not None:
            tenant_contacts = await self.list_contacts(tenant_id=tenant_id, limit=5)
            if tenant_contacts.items:
                return tenant_contacts.items[0]
        return None

    async def list_sites(
        self,
        *,
        region: str | None = None,
        status: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> SiteList:
        params: dict[str, Any] = {"limit": limit, "offset": offset, "region": region, "status": status, "q": query}
        data = await self._get("dcim/sites", params)
        raw_sites = data.get("results") or []
        total = int(data.get("count") or len(raw_sites))

        all_prefixes = (await self._get("ipam/prefixes", {"limit": MAX_PAGE_SIZE})).get("results") or []
        prefixes_by_site: dict[int, list[tuple[str, bool]]] = {}
        for row in all_prefixes:
            row_site_id, _ = _prefix_site_meta(row)
            if row_site_id is not None and row.get("prefix"):
                prefixes_by_site.setdefault(row_site_id, []).append(
                    (str(row["prefix"]), bool(row.get("is_pool", False)))
                )

        items: list[SiteSummary] = []
        for site in raw_sites:
            sid = int(site["id"])
            tenant_id = _nested_int(site.get("tenant"), "id")
            site_prefixes = prefixes_by_site.get(sid, [])
            ips: list[str] = []
            for net in _top_level_v4_networks(site_prefixes):
                ips.extend(await self._fetch_prefix_ips(str(net)))
            util = compute_non_overlapping_utilization(site_prefixes, ips, family=4)
            owner = await self._resolve_site_owner(sid, tenant_id)
            items.append(
                SiteSummary(
                    site_id=sid,
                    name=str(site.get("name") or ""),
                    slug=str(site.get("slug") or ""),
                    status=_choice_value(site.get("status")),
                    region=_nested_str(site.get("region"), "slug"),
                    tenant_id=tenant_id,
                    tenant_name=_nested_str(site.get("tenant"), "name"),
                    description=str(site.get("description") or ""),
                    owner_contact=owner,
                    ipv4_utilization_pct=util.utilization_pct if util.usable_ips > 0 else None,
                    ipv4_allocated_ips=util.allocated_ips,
                    ipv4_usable_ips=util.usable_ips,
                    top_level_prefix_count=util.top_level_prefix_count,
                )
            )
        next_offset = offset + len(items) if offset + len(items) < total else None
        return SiteList(items=items, total=total, limit=limit, offset=offset, next_offset=next_offset)

    async def list_devices(
        self,
        *,
        site_id: int | None = None,
        role: str | None = None,
        status: str | None = None,
        tenant_id: int | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> DeviceList:
        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
            "site_id": site_id,
            "role": role,
            "status": status,
            "tenant_id": tenant_id,
            "q": query,
        }
        data = await self._get("dcim/devices", params)
        raw_items = data.get("results") or []
        total = int(data.get("count") or len(raw_items))
        items = [
            DeviceSummary(
                device_id=int(d["id"]),
                name=str(d.get("name") or ""),
                status=_choice_value(d.get("status")),
                site_id=_nested_int(d.get("site"), "id"),
                site_slug=_nested_str(d.get("site"), "slug"),
                role=_nested_str(d.get("role"), "slug"),
                device_type=_nested_str(d.get("device_type"), "model"),
                tenant_id=_nested_int(d.get("tenant"), "id"),
                tenant_name=_nested_str(d.get("tenant"), "name"),
                primary_ip4=_nested_str(d.get("primary_ip4"), "address"),
            )
            for d in raw_items
        ]
        next_offset = offset + len(items) if offset + len(items) < total else None
        return DeviceList(items=items, total=total, limit=limit, offset=offset, next_offset=next_offset)

    async def get_device_detail(self, device_id: int) -> DeviceDetail:
        d = await self._get(f"dcim/devices/{device_id}")
        ifaces_raw = (
            await self._get("dcim/interfaces", {"device_id": device_id, "limit": MAX_PAGE_SIZE})
        ).get("results") or []
        journals_raw = (
            await self._get(
                "extras/journal-entries",
                {"assigned_object_type": "dcim.device", "assigned_object_id": device_id, "limit": 50},
            )
        ).get("results") or []
        return DeviceDetail(
            device_id=int(d["id"]),
            name=str(d.get("name") or ""),
            status=_choice_value(d.get("status")),
            site_id=_nested_int(d.get("site"), "id"),
            site_name=_nested_str(d.get("site"), "name"),
            site_slug=_nested_str(d.get("site"), "slug"),
            role=_nested_str(d.get("role"), "slug"),
            device_type=_nested_str(d.get("device_type"), "model"),
            tenant_id=_nested_int(d.get("tenant"), "id"),
            tenant_name=_nested_str(d.get("tenant"), "name"),
            primary_ip4=_nested_str(d.get("primary_ip4"), "address"),
            description=str(d.get("description") or ""),
            interfaces=[
                InterfaceSummary(
                    interface_id=int(i["id"]),
                    name=str(i.get("name") or ""),
                    kind=_choice_value(i.get("type")),
                    enabled=bool(i.get("enabled", True)),
                    description=str(i.get("description") or ""),
                )
                for i in ifaces_raw
            ],
            journal_entries=[
                JournalEntrySummary(
                    entry_id=int(j["id"]),
                    kind=_choice_value(j.get("kind")),
                    comments=str(j.get("comments") or ""),
                    created=str(j.get("created") or ""),
                )
                for j in journals_raw
            ],
        )

    async def list_changelog(
        self,
        *,
        after_id: int | None = None,
        object_type: str | None = None,
        limit: int = 50,
    ) -> ChangeLogList:
        params: dict[str, Any] = {"limit": limit, "ordering": "id"}
        if after_id is not None:
            params["id__gt"] = after_id
        if object_type:
            params["changed_object_type"] = object_type
        data = await self._get("core/object-changes", params)
        raw_items = data.get("results") or []
        total = int(data.get("count") or len(raw_items))
        items = [
            ChangeLogEntry(
                changelog_id=int(entry["id"]),
                time=str(entry.get("time") or ""),
                action=_choice_value(entry.get("action")),
                changed_object_type=str(entry.get("changed_object_type") or ""),
                changed_object_id=(
                    entry.get("changed_object_id") if isinstance(entry.get("changed_object_id"), int) else None
                ),
                object_repr=(
                    _nested_str(entry.get("changed_object"), "display")
                    or str(entry.get("object_repr") or entry.get("display") or "")
                ),
                user_name=str(entry.get("user_name") or ""),
            )
            for entry in raw_items
        ]
        last_id = items[-1].changelog_id if items else after_id
        return ChangeLogList(items=items, total=total, limit=limit, last_id=last_id)

    async def _patch(self, subpath: str, payload: dict[str, Any]) -> Any:
        if self._http is None:
            await self.open()
        assert self._http is not None
        url = f"/api/{subpath.strip('/')}/"
        try:
            resp = await self._http.patch(url, json=payload)
        except Exception as exc:
            raise NetBoxClientError(f"NetBox PATCH failed for {subpath}: {exc}") from exc
        if resp.status_code == 404:
            raise NetBoxClientError(f"NetBox resource not found: {subpath}", status_code=404)
        if resp.status_code >= 400:
            raise NetBoxClientError(
                f"NetBox API error ({resp.status_code}) on PATCH {subpath}: {resp.text[:240]}",
                status_code=resp.status_code,
            )
        return resp.json()

    async def _resolve_device_targets(
        self,
        device_ids: Sequence[int],
        *,
        target_status: str,
    ) -> list[DeviceMutationTarget]:
        unique_ids = sorted({int(did) for did in device_ids})
        if not unique_ids:
            raise NetBoxClientError("Provide at least one explicit NetBox device_id.")
        if len(unique_ids) > 100:
            raise NetBoxClientError("Guarded device mutation supports at most 100 explicit device IDs.")
        if target_status not in VALID_DEVICE_STATUSES:
            raise NetBoxClientError(
                f"Invalid NetBox device status {target_status!r}. Expected one of {VALID_DEVICE_STATUSES}."
            )
        targets: list[DeviceMutationTarget] = []
        for did in unique_ids:
            raw = await self._get(f"dcim/devices/{did}")
            targets.append(
                DeviceMutationTarget(
                    device_id=int(raw["id"]),
                    name=str(raw.get("name") or f"device-{did}"),
                    site_slug=_nested_str(raw.get("site"), "slug"),
                    current_status=_choice_value(raw.get("status")),
                    target_status=target_status,
                    last_updated=str(raw.get("last_updated") or ""),
                )
            )
        return targets

    async def preview_device_status_change(
        self,
        device_ids: Sequence[int],
        *,
        target_status: str,
        comment: str = "",
    ) -> DeviceMutationPlan:
        """Read-only dry-run preview returning explicit targets and a deterministic `plan_digest`."""
        targets = await self._resolve_device_targets(device_ids, target_status=target_status)
        digest = compute_device_plan_digest(targets, target_status=target_status, comment=comment)
        changed = sum(1 for d in targets if d.current_status != target_status)
        names = ", ".join(d.name for d in targets[:6])
        if len(targets) > 6:
            names += f" (+{len(targets) - 6} more)"
        return DeviceMutationPlan(
            plan_digest=digest,
            device_ids=[d.device_id for d in targets],
            target_status=target_status,
            comment=comment.strip(),
            devices=targets,
            changed_count=changed,
            summary=f"Set status={target_status!r} on {len(targets)} device(s) ({changed} changing): {names}",
        )

    async def apply_device_status_change(
        self,
        device_ids: Sequence[int],
        *,
        target_status: str,
        plan_digest: str,
        comment: str = "",
        idempotency_key: str | None = None,
    ) -> DeviceMutationResult:
        """Guarded write: recompute live `plan_digest` and fail closed on any upstream drift."""
        clean_key = idempotency_key.strip() if isinstance(idempotency_key, str) and idempotency_key.strip() else None
        if clean_key is not None and clean_key in self._idempotency_receipts:
            cached = self._idempotency_receipts[clean_key]
            return cached.model_copy(update={"deduplicated": True})

        live_plan = await self.preview_device_status_change(
            device_ids, target_status=target_status, comment=comment,
        )
        if live_plan.plan_digest != plan_digest.strip():
            raise NetBoxClientError(
                "plan_digest_mismatch: upstream NetBox device state or selection changed since preview. "
                f"Expected {plan_digest!r}, live state is {live_plan.plan_digest!r}. Re-preview before applying.",
                status_code=409,
            )

        updated_ids: list[int] = []
        unchanged_ids: list[int] = []
        final_targets: list[DeviceMutationTarget] = []
        clean_comment = comment.strip()
        for dev in live_plan.devices:
            if dev.current_status == target_status:
                unchanged_ids.append(dev.device_id)
                final_targets.append(dev)
                continue
            patch_body: dict[str, Any] = {"status": target_status}
            if clean_comment:
                patch_body["comments"] = clean_comment
            patched = await self._patch(f"dcim/devices/{dev.device_id}", patch_body)
            updated_ids.append(dev.device_id)
            final_targets.append(
                dev.model_copy(
                    update={
                        "current_status": _choice_value(patched.get("status")) or target_status,
                        "last_updated": str(patched.get("last_updated") or dev.last_updated),
                    }
                )
            )

        result = DeviceMutationResult(
            ok=True,
            plan_digest=live_plan.plan_digest,
            target_status=target_status,
            updated_ids=updated_ids,
            unchanged_ids=unchanged_ids,
            devices=final_targets,
            deduplicated=False,
            summary=f"Updated {len(updated_ids)} device(s) to status={target_status!r} ({len(unchanged_ids)} already matched).",
        )
        if clean_key is not None:
            self._idempotency_receipts[clean_key] = result
            while len(self._idempotency_receipts) > 128:
                self._idempotency_receipts.popitem(last=False)
        return result

    async def summary(self) -> NetBoxSummaryResource:
        sites = await self._get("dcim/sites", {"limit": 1})
        prefixes = await self._get("ipam/prefixes", {"limit": 1})
        devices = await self._get("dcim/devices", {"limit": 1})
        contacts = await self._get("tenancy/contacts", {"limit": 1})
        return NetBoxSummaryResource(
            url=self._base_url,
            site_count=int(sites.get("count") or 0),
            prefix_count=int(prefixes.get("count") or 0),
            device_count=int(devices.get("count") or 0),
            contact_count=int(contacts.get("count") or 0),
        )
