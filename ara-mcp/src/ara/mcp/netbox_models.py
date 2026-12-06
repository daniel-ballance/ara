"""Typed NetBox v4 return models and pure non-double-counted IP utilization rollups.

Pure standalone module using stdlib `ipaddress` + `pydantic` (zero `ara-core` imports).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

MAX_PAGE_SIZE = 200
VALID_DEVICE_STATUSES = ("offline", "active", "planned", "staged", "failed", "inventory", "decommissioning")
DeviceStatusValue = Literal["offline", "active", "planned", "staged", "failed", "inventory", "decommissioning"]


class ContactSummary(BaseModel):
    contact_id: int
    name: str
    email: str = ""
    phone: str = ""
    title: str = ""
    role: str | None = None
    priority: str | None = None
    assigned_object_type: str | None = None
    assigned_object_id: int | None = None


class ContactList(BaseModel):
    items: list[ContactSummary]
    total: int
    limit: int
    offset: int
    next_offset: int | None = None


class PrefixUtilization(BaseModel):
    allocated_ips: int
    usable_ips: int
    utilization_pct: float
    top_level_prefix_count: int
    nested_prefix_count: int


class SiteSummary(BaseModel):
    site_id: int
    name: str
    slug: str
    status: str
    region: str | None = None
    tenant_id: int | None = None
    tenant_name: str | None = None
    description: str = ""
    owner_contact: ContactSummary | None = None
    ipv4_utilization_pct: float | None = None
    ipv4_allocated_ips: int = 0
    ipv4_usable_ips: int = 0
    top_level_prefix_count: int = 0


class SiteList(BaseModel):
    items: list[SiteSummary]
    total: int
    limit: int
    offset: int
    next_offset: int | None = None


class PrefixSummary(BaseModel):
    prefix_id: int
    prefix: str
    family: int
    status: str
    site_id: int | None = None
    site_slug: str | None = None
    tenant_id: int | None = None
    tenant_name: str | None = None
    description: str = ""
    is_pool: bool = False
    is_nested: bool = False
    allocated_ips: int = 0
    usable_ips: int = 0
    utilization_pct: float = 0.0


class PrefixList(BaseModel):
    items: list[PrefixSummary]
    total: int
    limit: int
    offset: int
    next_offset: int | None = None


class DeviceSummary(BaseModel):
    device_id: int
    name: str
    status: str
    site_id: int | None = None
    site_slug: str | None = None
    role: str | None = None
    device_type: str | None = None
    tenant_id: int | None = None
    tenant_name: str | None = None
    primary_ip4: str | None = None


class DeviceList(BaseModel):
    items: list[DeviceSummary]
    total: int
    limit: int
    offset: int
    next_offset: int | None = None


class InterfaceSummary(BaseModel):
    interface_id: int
    name: str
    kind: str
    enabled: bool = True
    description: str = ""


class JournalEntrySummary(BaseModel):
    entry_id: int
    kind: str
    comments: str
    created: str = ""


class DeviceDetail(BaseModel):
    device_id: int
    name: str
    status: str
    site_id: int | None = None
    site_name: str | None = None
    site_slug: str | None = None
    role: str | None = None
    device_type: str | None = None
    tenant_id: int | None = None
    tenant_name: str | None = None
    primary_ip4: str | None = None
    description: str = ""
    interfaces: list[InterfaceSummary] = Field(default_factory=list)
    journal_entries: list[JournalEntrySummary] = Field(default_factory=list)


class ChangeLogEntry(BaseModel):
    changelog_id: int
    time: str
    action: str
    changed_object_type: str
    changed_object_id: int | None = None
    object_repr: str = ""
    user_name: str = ""


class ChangeLogList(BaseModel):
    items: list[ChangeLogEntry]
    total: int
    limit: int
    last_id: int | None = None


class NetBoxSummaryResource(BaseModel):
    url: str
    site_count: int
    prefix_count: int
    device_count: int
    contact_count: int


class DeviceMutationTarget(BaseModel):
    device_id: int
    name: str
    site_slug: str | None = None
    current_status: str
    target_status: str
    last_updated: str = ""


class DeviceMutationPlan(BaseModel):
    plan_digest: str
    device_ids: list[int]
    target_status: str
    comment: str = ""
    devices: list[DeviceMutationTarget]
    changed_count: int
    summary: str


class DeviceMutationResult(BaseModel):
    ok: bool = True
    plan_digest: str
    target_status: str
    updated_ids: list[int]
    unchanged_ids: list[int] = Field(default_factory=list)
    devices: list[DeviceMutationTarget]
    deduplicated: bool = False
    summary: str


def compute_device_plan_digest(
    devices: Sequence[DeviceMutationTarget],
    *,
    target_status: str,
    comment: str = "",
) -> str:
    """Compute a deterministic SHA-256 digest over exact device IDs, pre-state, and target status."""
    canonical = {
        "target_status": target_status,
        "comment": comment.strip(),
        "devices": [
            {
                "device_id": d.device_id,
                "current_status": d.current_status,
                "last_updated": d.last_updated,
            }
            for d in sorted(devices, key=lambda item: item.device_id)
        ],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _usable_host_capacity(
    net: ipaddress.IPv4Network | ipaddress.IPv6Network,
    *,
    is_pool: bool = False,
) -> int:
    if is_pool or net.version == 6 or net.prefixlen >= 31:
        return int(net.num_addresses)
    return max(int(net.num_addresses) - 2, 1)


def _extract_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_interface(raw).ip
    except ValueError:
        return None


def compute_non_overlapping_utilization(
    prefixes: Sequence[tuple[str, bool]],
    ip_addresses: Sequence[str],
    *,
    family: int = 4,
) -> PrefixUtilization:
    """Compute site IP utilization from top-level prefixes without nested double-counting.

    Each entry in `prefixes` is `(cidr_str, is_pool)`. Any prefix strictly contained
    within another prefix of the same family is excluded from the denominator so nested
    allocations never inflate capacity. Allocated IPs are deduplicated by host address.
    """
    parsed: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, bool]] = []
    seen_cidrs: set[str] = set()
    for cidr, is_pool in prefixes:
        try:
            net = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            continue
        if net.version != family:
            continue
        key = str(net)
        if key not in seen_cidrs:
            seen_cidrs.add(key)
            parsed.append((net, is_pool))

    top_level: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, bool]] = []
    nested_count = 0
    for net, is_pool in parsed:
        is_sub = any(
            net != other and net.version == other.version and net.subnet_of(other)
            for other, _ in parsed
        )
        if is_sub:
            nested_count += 1
        else:
            top_level.append((net, is_pool))

    usable = sum(_usable_host_capacity(net, is_pool=is_pool) for net, is_pool in top_level)
    unique_ips: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for raw in ip_addresses:
        ip_obj = _extract_ip(raw)
        if ip_obj is None or ip_obj.version != family:
            continue
        if any(ip_obj in net for net, _ in top_level):
            unique_ips.add(ip_obj)

    allocated = len(unique_ips)
    pct = round((allocated / usable) * 100.0, 1) if usable > 0 else 0.0
    return PrefixUtilization(
        allocated_ips=allocated,
        usable_ips=usable,
        utilization_pct=min(pct, 100.0),
        top_level_prefix_count=len(top_level),
        nested_prefix_count=nested_count,
    )
