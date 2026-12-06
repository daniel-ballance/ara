"""Typed Pydantic models for the pure FastMCP 4 Fleet (`osquery`) BFF server."""

from __future__ import annotations

import hashlib
from typing import Any

from pydantic import BaseModel, Field
from pydantic_core import to_json

MAX_PAGE_SIZE = 200


def compute_fleet_plan_digest(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 `plan_digest` over resolved live-query targets and SQL."""
    raw = to_json(payload)
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


class HostSummary(BaseModel):
    host_id: int
    hostname: str
    platform: str
    os_version: str
    status: str
    primary_ip: str | None = None
    osquery_version: str = ""
    site_slug: str | None = None
    failing_policies_count: int = 0


class HostList(BaseModel):
    items: list[HostSummary] = Field(default_factory=list)
    total: int = 0
    next_offset: int | None = None


class HostPolicyState(BaseModel):
    policy_id: int
    name: str
    response: str


class HostDetail(BaseModel):
    host_id: int
    hostname: str
    platform: str
    os_version: str
    status: str
    primary_ip: str | None = None
    osquery_version: str = ""
    site_slug: str | None = None
    memory_gb: float = 0.0
    cpu_cores: int = 0
    uptime_hours: int = 0
    policies: list[HostPolicyState] = Field(default_factory=list)


class PolicySummary(BaseModel):
    policy_id: int
    name: str
    description: str = ""
    query: str
    passing_host_count: int = 0
    failing_host_count: int = 0


class PolicyList(BaseModel):
    items: list[PolicySummary] = Field(default_factory=list)
    total: int = 0


class LiveQueryTarget(BaseModel):
    host_id: int
    hostname: str
    status: str


class LiveQueryPlan(BaseModel):
    ok: bool = True
    query_sql: str
    targets: list[LiveQueryTarget] = Field(default_factory=list)
    affected_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    plan_digest: str
    summary: str


class LiveQueryRow(BaseModel):
    host_id: int
    hostname: str
    rows: list[dict[str, Any]] = Field(default_factory=list)


class LiveQueryResult(BaseModel):
    ok: bool = True
    campaign_id: int
    query_sql: str
    plan_digest: str
    responded_hosts: int = 0
    results: list[LiveQueryRow] = Field(default_factory=list)
    summary: str
