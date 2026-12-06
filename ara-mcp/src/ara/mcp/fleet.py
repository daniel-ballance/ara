"""Pure FastMCP 4 (MCP 2.0) Fleet (`osquery`) BFF server (3rd-service operational proof).

Zero `ara-core` dependencies and zero Ara shims.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import typer
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillCatalogProvider
from pydantic import Field

from ara.mcp.fleet_client import FleetClient, FleetClientError, FleetSettings
from ara.mcp.fleet_models import (
    MAX_PAGE_SIZE,
    HostDetail,
    HostList,
    LiveQueryPlan,
    LiveQueryResult,
    PolicyList,
)

_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_GUARDED_EXEC_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}

_FLEET_SKILL = Skill(
    name="fleet-osquery-bff",
    description="Query Fleet osquery hosts, compliance policies, and preview/run guarded live queries.",
    instructions=(
        "Use `list_hosts`, `get_host_detail`, and `list_policies` for read-only Fleet inspection. "
        "Always call `preview_live_query` before `run_live_query` and pass its `plan_digest`."
    ),
)


def build_fleet_server(
    settings: FleetSettings | None = None,
    *,
    client: FleetClient | None = None,
    name: str = "ara-fleet",
) -> FastMCP:
    """Create a pure FastMCP 4 Fleet (`osquery`) server."""
    cfg = settings or FleetSettings()
    owns_client = client is None
    fleet_client = client or FleetClient(cfg)

    @asynccontextmanager
    async def _lifespan(_server: FastMCP) -> AsyncIterator[dict[str, object]]:
        try:
            yield {}
        finally:
            if owns_client:
                await fleet_client.aclose()

    mcp = FastMCP(
        name=name,
        instructions="Dual-consumer FastMCP 4 BFF for open-source Fleet (osquery).",
        lifespan=_lifespan,
    )
    mcp.add_provider(SkillCatalogProvider([_FLEET_SKILL]))

    @mcp.tool(annotations={"title": "List Fleet Hosts", **_READ_ONLY_ANNOTATIONS})
    async def list_hosts(
        status: Annotated[str | None, Field(description="Optional host status (online/offline).")] = None,
        platform: Annotated[str | None, Field(description="Optional OS platform (ubuntu/fedora/darwin).")] = None,
        site_slug: Annotated[str | None, Field(description="Optional NetBox site slug label.")] = None,
        query: Annotated[str | None, Field(description="Optional hostname/OS substring filter.")] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE)] = None,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> HostList:
        """List Fleet osquery hosts with bounded pagination."""
        try:
            return await fleet_client.list_hosts(
                status=status,
                platform=platform,
                site_slug=site_slug,
                query=query,
                limit=limit or cfg.default_page_size,
                offset=offset,
            )
        except FleetClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Get Fleet Host Detail", **_READ_ONLY_ANNOTATIONS})
    async def get_host_detail(
        host_id: Annotated[int, Field(ge=1, description="Fleet host ID.")],
    ) -> HostDetail:
        """Fetch hydrated Fleet host hardware specs and policy compliance state."""
        try:
            return await fleet_client.get_host_detail(host_id)
        except FleetClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "List Fleet Policies", **_READ_ONLY_ANNOTATIONS})
    async def list_policies() -> PolicyList:
        """List global Fleet osquery compliance policies and pass/fail counts."""
        try:
            return await fleet_client.list_policies()
        except FleetClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Preview Fleet Live Query", **_READ_ONLY_ANNOTATIONS})
    async def preview_live_query(
        host_ids: Annotated[list[int], Field(min_length=1, description="Explicit target Fleet host IDs.")],
        query_sql: Annotated[str, Field(min_length=8, description="Read-only osquery SELECT SQL.")],
    ) -> LiveQueryPlan:
        """Dry-run preview resolving exact target hosts and returning a SHA-256 `plan_digest`."""
        try:
            return await fleet_client.preview_live_query(host_ids, query_sql)
        except FleetClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Run Fleet Live Query", **_GUARDED_EXEC_ANNOTATIONS})
    async def run_live_query(
        host_ids: Annotated[list[int], Field(min_length=1, description="Explicit target Fleet host IDs.")],
        query_sql: Annotated[str, Field(min_length=8, description="Read-only osquery SELECT SQL.")],
        plan_digest: Annotated[str, Field(min_length=8, description="Pinned SHA-256 `plan_digest` from preview.")],
    ) -> LiveQueryResult:
        """Guarded dispatch: verifies `plan_digest` against live host status before running osquery."""
        try:
            return await fleet_client.run_live_query(host_ids, query_sql, plan_digest=plan_digest)
        except FleetClientError as exc:
            raise ToolError(str(exc)) from None

    return mcp


cli = typer.Typer(add_completion=False, help="Run the pure FastMCP 4 Fleet (osquery) BFF server.")


@cli.command()
def serve(
    transport: Annotated[Literal["stdio", "http"], typer.Option(help="MCP transport mode.")] = "stdio",
    host: Annotated[str, typer.Option(help="Bind host for HTTP transport.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Bind port for HTTP transport.")] = 8767,
    demo: Annotated[bool, typer.Option(help="Serve deterministic in-memory osquery dataset.")] = False,
) -> None:
    cfg = FleetSettings(demo=True) if demo else FleetSettings()
    server = build_fleet_server(cfg)
    if transport == "http":
        server.run(transport="streamable-http", host=host, port=port)
    else:
        server.run(transport="stdio")


def main() -> None:
    cli()
