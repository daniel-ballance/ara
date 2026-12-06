"""Pure FastMCP 4 (MCP 2.0) read-only Dual-Consumer BFF for Kestra OSS.

Zero `ara-core` imports and zero Ara shims. All Phase 0 tools are read-only
(`readOnlyHint=True`), return typed Pydantic schemas (`outputSchema`), cap
pagination at `limit <= 200`, normalize flow revision input schemas, and extract
immutable NetBox `site_id` labels/inputs on executions.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import typer
from pydantic import Field

from ara.mcp.kestra_client import (
    MAX_PAGE_SIZE,
    ExecutionDetail,
    ExecutionList,
    ExecutionLogPage,
    ExecutionPlan,
    ExecutionResumeResult,
    ExecutionTriggerResult,
    FlowList,
    FlowRevisionSchema,
    KestraClient,
    KestraClientError,
    KestraSettings,
)

try:
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.skills import Skill
    from fastmcp.skills.provider import SkillCatalogProvider
except ImportError as exc:  # pragma: no cover - guarded optional extra
    raise ImportError(
        "The Ara Kestra MCP server requires `fastmcp>=4.0.0`. Install with:\n"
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

_RESUME_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": False,
    "idempotentHint": True,
    "destructiveHint": False,
    "openWorldHint": False,
}

_KESTRA_SKILL = Skill(
    name="kestra-ops",
    description="Operational best practices for querying Kestra flows, revision input schemas, executions, and logs.",
    instructions=(
        "# Kestra Operations\n\n"
        "1. Use `list_executions(site_id=..., state='FAILED', since=...)` to correlate failing workflow runs "
        "against immutable integer NetBox `site_id`s.\n"
        "2. Use `get_flow_revision_schema(namespace, flow_id, revision?)` to obtain pinned-revision JSON Schema "
        "for typed flow inputs.\n"
        "3. Use `get_execution_detail` and cursor-paginated `get_execution_logs` for root-cause inspection; "
        "secret-like inputs are redacted automatically.\n"
    ),
)

_SERVER_INSTRUCTIONS = (
    "Read-only Kestra workflow orchestration BFF. Every tool is side-effect-free "
    "(`readOnlyHint=True`), returns typed Pydantic schemas, caps pagination at 200, "
    "and surfaces immutable `site_id` correlation fields on executions."
)


def _register_kestra_tools(mcp: FastMCP, client: KestraClient, cfg: KestraSettings) -> None:
    @mcp.tool(annotations={"title": "List Kestra Flows", **_READ_ONLY_ANNOTATIONS})
    async def list_flows(
        namespace: Annotated[str | None, Field(description="Optional Kestra namespace filter (e.g. ops).")] = None,
        query: Annotated[str | None, Field(description="Optional search query.")] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE, description="Page size (max 200).")] = None,
        offset: Annotated[int, Field(ge=0, description="Pagination offset.")] = 0,
    ) -> FlowList:
        """List Kestra flows with pinned revision numbers and input/trigger counts."""
        try:
            return await client.list_flows(
                namespace=namespace,
                query=query,
                limit=limit or cfg.default_page_size,
                offset=offset,
            )
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Get Kestra Flow Revision Schema", **_READ_ONLY_ANNOTATIONS})
    async def get_flow_revision_schema(
        namespace: Annotated[str, Field(min_length=1, description="Kestra flow namespace.")],
        flow_id: Annotated[str, Field(min_length=1, description="Kestra flow ID.")],
        revision: Annotated[int | None, Field(ge=1, description="Optional specific flow revision.")] = None,
    ) -> FlowRevisionSchema:
        """Return pinned revision metadata and normalized JSON Schema for a Kestra flow's typed inputs."""
        try:
            return await client.get_flow_revision_schema(namespace, flow_id, revision=revision)
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "List Kestra Executions", **_READ_ONLY_ANNOTATIONS})
    async def list_executions(
        namespace: Annotated[str | None, Field(description="Optional Kestra namespace.")] = None,
        flow_id: Annotated[str | None, Field(description="Optional flow ID filter.")] = None,
        site_id: Annotated[int | None, Field(ge=1, description="Filter by immutable NetBox site ID.")] = None,
        state: Annotated[str | None, Field(description="Optional state (e.g. FAILED, SUCCESS, PAUSED, RUNNING).")] = None,
        since: Annotated[str | None, Field(description="Optional ISO-8601 startDate lower bound.")] = None,
        limit: Annotated[int | None, Field(ge=1, le=MAX_PAGE_SIZE, description="Page size (max 200).")] = None,
        offset: Annotated[int, Field(ge=0, description="Pagination offset.")] = 0,
    ) -> ExecutionList:
        """List Kestra executions with extracted `site_id`, state, and duration metadata."""
        try:
            return await client.list_executions(
                namespace=namespace,
                flow_id=flow_id,
                site_id=site_id,
                state=state,
                since=since,
                limit=limit or cfg.default_page_size,
                offset=offset,
            )
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Get Kestra Execution Detail", **_READ_ONLY_ANNOTATIONS})
    async def get_execution_detail(
        execution_id: Annotated[str, Field(min_length=1, description="Kestra execution ID.")],
    ) -> ExecutionDetail:
        """Fetch one Kestra execution with redacted inputs and task-run statuses."""
        try:
            return await client.get_execution_detail(execution_id)
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Get Kestra Execution Logs", **_READ_ONLY_ANNOTATIONS})
    async def get_execution_logs(
        execution_id: Annotated[str, Field(min_length=1, description="Kestra execution ID.")],
        task_id: Annotated[str | None, Field(description="Optional task ID filter.")] = None,
        level: Annotated[str | None, Field(description="Optional minimum log level (INFO, WARN, ERROR).")] = None,
        cursor: Annotated[int, Field(ge=0, description="Log sequence cursor offset.")] = 0,
        limit: Annotated[int, Field(ge=1, le=MAX_PAGE_SIZE, description="Max log entries per page (max 200).")] = 100,
    ) -> ExecutionLogPage:
        """Fetch bounded, cursor-paginated log entries for a Kestra execution."""
        try:
            return await client.get_execution_logs(
                execution_id,
                task_id=task_id,
                level=level,
                cursor=cursor,
                limit=limit,
            )
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None


def _register_kestra_write_tools(mcp: FastMCP, client: KestraClient) -> None:
    @mcp.tool(annotations={"title": "Preview Kestra Flow Execution", **_READ_ONLY_ANNOTATIONS})
    async def preview_flow_execution(
        namespace: Annotated[str, Field(min_length=1, description="Kestra flow namespace.")],
        flow_id: Annotated[str, Field(min_length=1, description="Kestra flow ID.")],
        inputs: Annotated[dict[str, Any] | None, Field(description="Typed flow inputs.")] = None,
        revision: Annotated[int | None, Field(ge=1, description="Optional pinned flow revision.")] = None,
    ) -> ExecutionPlan:
        """Read-only dry-run preview returning a pinned flow revision and SHA-256 `plan_digest`."""
        try:
            return await client.preview_flow_execution(
                namespace, flow_id, inputs=inputs, revision=revision,
            )
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Trigger Kestra Flow Execution", **_GUARDED_WRITE_ANNOTATIONS})
    async def trigger_flow_execution(
        namespace: Annotated[str, Field(min_length=1, description="Kestra flow namespace.")],
        flow_id: Annotated[str, Field(min_length=1, description="Kestra flow ID.")],
        plan_digest: Annotated[str, Field(min_length=8, description="Pinned SHA-256 `plan_digest` from preview.")],
        inputs: Annotated[dict[str, Any] | None, Field(description="Typed flow inputs.")] = None,
        revision: Annotated[int | None, Field(ge=1, description="Optional pinned flow revision.")] = None,
        idempotency_key: Annotated[str | None, Field(description="Optional deduplication key.")] = None,
    ) -> ExecutionTriggerResult:
        """Guarded write: verifies live `plan_digest` against pinned flow revision before triggering."""
        try:
            return await client.trigger_flow_execution(
                namespace,
                flow_id,
                inputs=inputs,
                plan_digest=plan_digest,
                revision=revision,
                idempotency_key=idempotency_key,
            )
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None

    @mcp.tool(annotations={"title": "Resume Paused Kestra Execution", **_RESUME_ANNOTATIONS})
    async def resume_paused_execution(
        execution_id: Annotated[str, Field(min_length=1, description="Paused Kestra execution ID.")],
        on_resume: Annotated[dict[str, Any] | None, Field(description="Optional onResume input values.")] = None,
        idempotency_key: Annotated[str | None, Field(description="Optional deduplication key.")] = None,
    ) -> ExecutionResumeResult:
        """Approve and resume a `PAUSED` Kestra execution (fails closed if not paused)."""
        try:
            return await client.resume_paused_execution(
                execution_id, on_resume=on_resume, idempotency_key=idempotency_key,
            )
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None


def build_kestra_server(
    settings: KestraSettings | None = None,
    *,
    client: KestraClient | None = None,
    name: str = "ara-kestra",
) -> FastMCP:
    """Construct a self-contained read-only Kestra FastMCP 4 server."""
    cfg = settings or KestraSettings()
    k_client = client or KestraClient(cfg)
    owns_client = client is None

    @asynccontextmanager
    async def _lifespan(_server: FastMCP) -> AsyncIterator[dict[str, Any]]:
        if owns_client:
            await k_client.open()
        try:
            yield {"client": k_client, "settings": cfg}
        finally:
            if owns_client:
                await k_client.close()

    mcp = FastMCP(
        name=name,
        instructions=_SERVER_INSTRUCTIONS,
        lifespan=_lifespan,
        mask_error_details=cfg.mask_error_details,
    )
    mcp.add_provider(SkillCatalogProvider([_KESTRA_SKILL]))
    _register_kestra_tools(mcp, k_client, cfg)
    _register_kestra_write_tools(mcp, k_client)

    @mcp.resource(
        "kestra://summary",
        name="kestra_summary",
        description="High-level counts of Kestra flows and executions.",
        mime_type="application/json",
    )
    async def kestra_summary_resource() -> str:
        try:
            return (await k_client.summary()).model_dump_json(indent=2)
        except KestraClientError as exc:
            raise ToolError(str(exc)) from None

    return mcp


cli = typer.Typer(
    help="Run the Ara Kestra read-only FastMCP 4 (MCP 2.0) server over stdio or Streamable HTTP.",
    add_completion=False,
)


@cli.command()
def serve(
    transport: Annotated[
        Literal["stdio", "http"],
        typer.Option("--transport", "-t", help="MCP transport: 'stdio' (default) or 'http'."),
    ] = "stdio",
    host: Annotated[str, typer.Option("--host", help="Bind host for --transport http.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", "-p", help="Bind port for --transport http.")] = 8767,
    url: Annotated[str | None, typer.Option("--url", help="Kestra base URL override.")] = None,
    username: Annotated[str | None, typer.Option("--username", help="Kestra basic auth username.")] = None,
    password: Annotated[str | None, typer.Option("--password", help="Kestra basic auth password.")] = None,
) -> None:
    """Start the Ara Kestra FastMCP 4 server."""
    cfg = KestraSettings()
    updates: dict[str, Any] = {}
    if url is not None:
        updates["url"] = url
    if username is not None:
        updates["username"] = username
    if password is not None:
        updates["password"] = password
    if updates:
        cfg = cfg.model_copy(update=updates)
    server = build_kestra_server(cfg)
    if transport == "http":
        server.run(transport="http", host=host, port=port, show_banner=False)
    else:
        server.run(transport="stdio", show_banner=False)


def main() -> None:
    cli()


if __name__ == "__main__":  # pragma: no cover
    main()
