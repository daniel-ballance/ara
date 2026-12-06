"""Pure FastMCP 4 (MCP 2.0) read-only Dual-Consumer BFF for NetBox v4.

Zero `ara-core` imports and zero Ara shims. All Phase 0 tools are read-only
(`readOnlyHint=True`), return typed Pydantic schemas (`outputSchema`), cap
pagination at `limit <= 200`, and compute non-double-counted site IPv4
utilization server-side.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import typer
from pydantic import Field

from ara.mcp.netbox_client import (
    MAX_PAGE_SIZE,
    ChangeLogList,
    ContactList,
    DeviceDetail,
    DeviceList,
    DeviceMutationPlan,
    DeviceMutationResult,
    DeviceStatusValue,
    NetBoxClient,
    NetBoxClientError,
    NetBoxSettings,
    PrefixList,
    SiteList,
)

try:
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.skills import Skill
    from fastmcp.skills.provider import SkillCatalogProvider
except ImportError as exc:  # pragma: no cover - guarded optional extra
    raise ImportError(
        "The Ara NetBox MCP server requires `fastmcp>=4.0.0`. Install with:\n"
        "  uv sync --extra mcp"
    ) from exc

_READ_ONLY_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": True,
    "idempotentHint": True,
    "destructiveHint": False,
    "openWorldHint": False,
}

_GUARDED_WRITE_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": False,
    "idempotentHint": False,
    "destructiveHint": True,
    "openWorldHint": False,
}

_NETBOX_SKILL = Skill(
    name="netbox-ops",
    description="Operational best practices for querying NetBox sites, IP prefixes, contacts, devices, and change logs.",
    instructions=(
        "# NetBox Operations\n\n"
        "1. Always correlate cross-service records by immutable integer `site_id` (not mutable display names).\n"
        "2. `list_sites` computes non-double-counted IPv4 utilization across top-level prefixes only; "
        "`list_prefixes` marks `is_nested=true` on child subnets.\n"
        "3. Use `list_contacts(site_id=...)` or `list_contacts(tenant_id=...)` to identify tenant/site owners.\n"
        "4. Paginate with `next_offset` (`limit <= 200`) and use `list_changelog(after_id=...)` for ordered change cursors.\n"
    ),
)

_SERVER_INSTRUCTIONS = (
    "Read-only NetBox v4 infrastructure source-of-truth BFF. Every tool is side-effect-free "
    "(`readOnlyHint=True`), returns typed Pydantic schemas, and caps page size at 200."
)


def _register_netbox_tools(mcp: FastMCP, client: NetBoxClient, cfg: NetBoxSettings) -> None:
    @mcp.tool(annotations={"title": "List NetBox Sites", **_READ_ONLY_ANNOTATIONS})
    async def list_sites(
        region: Annotated[str | None, Field(description="Optional region slug filter.")] = None,
        status: Annotated[str | None, Field(description="Optional site status (e.g. active, planned).")] = None,
        query: Annotated[str | None, Field(description="Optional search substring.")] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE, description="Page size (max 200).")] = None,
        offset: Annotated[int, Field(ge=0, description="Pagination offset.")] = 0,
    ) -> SiteList:
        """List NetBox sites with canonical `site_id`, owner contact, and non-double-counted IPv4 utilization."""
        try:
            return await client.list_sites(
                region=region,
                status=status,
                query=query,
                limit=limit or cfg.default_page_size,
                offset=offset,
            )
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "List NetBox IP Prefixes", **_READ_ONLY_ANNOTATIONS})
    async def list_prefixes(
        site_id: Annotated[int | None, Field(ge=1, description="Optional immutable NetBox site ID.")] = None,
        status: Annotated[str | None, Field(description="Optional prefix status (e.g. active, reserved).")] = None,
        min_utilization_pct: Annotated[
            float | None, Field(ge=0.0, le=100.0, description="Filter prefixes at or above this utilization %.")
        ] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE, description="Page size (max 200).")] = None,
        offset: Annotated[int, Field(ge=0, description="Pagination offset.")] = 0,
    ) -> PrefixList:
        """List NetBox IP prefixes with server-computed utilization and `is_nested` flags."""
        try:
            return await client.list_prefixes(
                site_id=site_id,
                status=status,
                min_utilization_pct=min_utilization_pct,
                limit=limit or cfg.default_page_size,
                offset=offset,
            )
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "List NetBox Contacts", **_READ_ONLY_ANNOTATIONS})
    async def list_contacts(
        tenant_id: Annotated[int | None, Field(ge=1, description="Optional NetBox tenant ID.")] = None,
        site_id: Annotated[int | None, Field(ge=1, description="Optional NetBox site ID.")] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE, description="Page size (max 200).")] = None,
        offset: Annotated[int, Field(ge=0, description="Pagination offset.")] = 0,
    ) -> ContactList:
        """List NetBox contact assignments hydrated with email, phone, and role."""
        try:
            return await client.list_contacts(
                tenant_id=tenant_id,
                site_id=site_id,
                limit=limit or cfg.default_page_size,
                offset=offset,
            )
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "List NetBox Devices", **_READ_ONLY_ANNOTATIONS})
    async def list_devices(
        site_id: Annotated[int | None, Field(ge=1, description="Optional NetBox site ID.")] = None,
        role: Annotated[str | None, Field(description="Optional device role slug.")] = None,
        status: Annotated[str | None, Field(description="Optional device status.")] = None,
        tenant_id: Annotated[int | None, Field(ge=1, description="Optional NetBox tenant ID.")] = None,
        query: Annotated[str | None, Field(description="Optional search substring.")] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE, description="Page size (max 200).")] = None,
        offset: Annotated[int, Field(ge=0, description="Pagination offset.")] = 0,
    ) -> DeviceList:
        """List NetBox devices with bounded server-side pagination."""
        try:
            return await client.list_devices(
                site_id=site_id,
                role=role,
                status=status,
                tenant_id=tenant_id,
                query=query,
                limit=limit or cfg.default_page_size,
                offset=offset,
            )
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Get NetBox Device Detail", **_READ_ONLY_ANNOTATIONS})
    async def get_device_detail(
        device_id: Annotated[int, Field(ge=1, description="NetBox device ID to hydrate.")],
    ) -> DeviceDetail:
        """Fetch a single NetBox device hydrated with interfaces and journal entries."""
        try:
            return await client.get_device_detail(device_id)
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "List NetBox Change Log", **_READ_ONLY_ANNOTATIONS})
    async def list_changelog(
        after_id: Annotated[int | None, Field(ge=0, description="Return entries strictly after this changelog ID.")] = None,
        object_type: Annotated[str | None, Field(description="Optional NetBox object type (e.g. dcim.device).")] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE, description="Page size (max 200).")] = None,
    ) -> ChangeLogList:
        """Read the ordered NetBox change log cursor feed."""
        try:
            return await client.list_changelog(
                after_id=after_id,
                object_type=object_type,
                limit=limit or cfg.default_page_size,
            )
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None


def _register_netbox_write_tools(mcp: FastMCP, client: NetBoxClient) -> None:
    @mcp.tool(annotations={"title": "Preview NetBox Device Status Change", **_READ_ONLY_ANNOTATIONS})
    async def preview_device_status_change(
        device_ids: Annotated[list[int], Field(min_length=1, max_length=100, description="Explicit NetBox device IDs.")],
        target_status: Annotated[DeviceStatusValue, Field(description="Target NetBox device status.")],
        comment: Annotated[str, Field(description="Optional maintenance comment.")] = "",
    ) -> DeviceMutationPlan:
        """Dry-run preview returning explicit device targets and a SHA-256 `plan_digest` (read-only)."""
        try:
            return await client.preview_device_status_change(
                device_ids,
                target_status=target_status,
                comment=comment,
            )
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Apply NetBox Device Status Change", **_GUARDED_WRITE_ANNOTATIONS})
    async def apply_device_status_change(
        device_ids: Annotated[list[int], Field(min_length=1, max_length=100, description="Explicit NetBox device IDs.")],
        target_status: Annotated[DeviceStatusValue, Field(description="Target NetBox device status.")],
        plan_digest: Annotated[str, Field(min_length=8, description="Pinned SHA-256 `plan_digest` from preview.")],
        comment: Annotated[str, Field(description="Optional maintenance comment.")] = "",
        idempotency_key: Annotated[str | None, Field(description="Optional deduplication key.")] = None,
    ) -> DeviceMutationResult:
        """Guarded write: recomputes `plan_digest` against live NetBox state and fails closed on drift."""
        try:
            return await client.apply_device_status_change(
                device_ids,
                target_status=target_status,
                plan_digest=plan_digest,
                comment=comment,
                idempotency_key=idempotency_key,
            )
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None


def build_netbox_server(
    settings: NetBoxSettings | None = None,
    *,
    client: NetBoxClient | None = None,
    name: str = "ara-netbox",
) -> FastMCP:
    """Construct a self-contained read-only NetBox FastMCP 4 server."""
    cfg = settings or NetBoxSettings()
    nb_client = client or NetBoxClient(cfg)
    owns_client = client is None

    @asynccontextmanager
    async def _lifespan(_server: FastMCP) -> AsyncIterator[dict[str, Any]]:
        if owns_client:
            await nb_client.open()
        try:
            yield {"client": nb_client, "settings": cfg}
        finally:
            if owns_client:
                await nb_client.close()

    mcp = FastMCP(
        name=name,
        instructions=_SERVER_INSTRUCTIONS,
        lifespan=_lifespan,
        mask_error_details=cfg.mask_error_details,
    )
    mcp.add_provider(SkillCatalogProvider([_NETBOX_SKILL]))
    _register_netbox_tools(mcp, nb_client, cfg)
    _register_netbox_write_tools(mcp, nb_client)

    @mcp.resource(
        "netbox://summary",
        name="netbox_summary",
        description="High-level counts of NetBox sites, prefixes, devices, and contacts.",
        mime_type="application/json",
    )
    async def netbox_summary_resource() -> str:
        try:
            return (await nb_client.summary()).model_dump_json(indent=2)
        except NetBoxClientError as exc:
            raise ToolError(str(exc)) from None

    return mcp


cli = typer.Typer(
    help="Run the Ara NetBox read-only FastMCP 4 (MCP 2.0) server over stdio or Streamable HTTP.",
    add_completion=False,
)


@cli.command()
def serve(
    transport: Annotated[
        Literal["stdio", "http"],
        typer.Option("--transport", "-t", help="MCP transport: 'stdio' (default) or 'http'."),
    ] = "stdio",
    host: Annotated[str, typer.Option("--host", help="Bind host for --transport http.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", "-p", help="Bind port for --transport http.")] = 8766,
    url: Annotated[str | None, typer.Option("--url", help="NetBox base URL override.")] = None,
    token: Annotated[str | None, typer.Option("--token", help="NetBox API token override.")] = None,
) -> None:
    """Start the Ara NetBox FastMCP 4 server."""
    cfg = NetBoxSettings()
    updates: dict[str, Any] = {}
    if url is not None:
        updates["url"] = url
    if token is not None:
        updates["token"] = token
    if updates:
        cfg = cfg.model_copy(update=updates)
    server = build_netbox_server(cfg)
    if transport == "http":
        server.run(transport="http", host=host, port=port, show_banner=False)
    else:
        server.run(transport="stdio", show_banner=False)


def main() -> None:
    cli()


if __name__ == "__main__":  # pragma: no cover
    main()
