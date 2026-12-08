"""Canvas MCP lookup and invocation against a captured connection and tool definition."""

from collections.abc import Callable
from hashlib import sha256
from typing import Any

from ara.core.canvas.binding_spec import tool_name_matches
from ara.core.codrive.policy import ResolvedMCPToolInfo, canonical_args_json
from ara.core.mcp_toolset import DIRECT_CANVAS_MCP_CALL, PersistentMCPToolset, make_direct_run_ctx
from ara.telemetry import reset_thread_id_context, set_thread_id_context


def _pinned_info(
    state: Any, connection: Any, toolset: Any, exposed_name: str, tool: Any,
) -> ResolvedMCPToolInfo:
    definition = tool.tool_def
    metadata = definition.metadata or {}
    annotations = metadata.get("annotations")
    annotations = dict(annotations) if isinstance(annotations, dict) else {}
    read_only = annotations.get("readOnlyHint") is True or metadata.get("ara_read_only") is True
    destructive_hint = annotations.get("destructiveHint")
    return_schema = getattr(definition, "return_schema", None)
    schema_digest = "sha256:" + sha256(canonical_args_json({
        "parameters": definition.parameters_json_schema,
        "returnSchema": return_schema,
    }).encode()).hexdigest()
    fingerprint = sha256(canonical_args_json({
        "description": definition.description,
        "parameters": definition.parameters_json_schema,
        "returnSchema": return_schema,
        "annotations": annotations,
    }).encode()).hexdigest()

    def is_current() -> bool:
        return connection.connected and connection.toolset is toolset

    async def invoke(args: dict[str, Any], thread_id: str) -> Any:
        if not is_current():
            raise LookupError("The pinned MCP connection has closed.")
        thread_token = set_thread_id_context(thread_id)
        direct_token = DIRECT_CANVAS_MCP_CALL.set(True)
        try:
            return await PersistentMCPToolset(connection, state).call_pinned_tool(
                toolset, exposed_name, args, make_direct_run_ctx(), tool,
            )
        finally:
            DIRECT_CANVAS_MCP_CALL.reset(direct_token)
            reset_thread_id_context(thread_token)

    return ResolvedMCPToolInfo(
        server_name=connection.config.name,
        raw_tool_name=connection.raw_tool_name(exposed_name),
        exposed_name=exposed_name,
        title=str(annotations["title"]) if annotations.get("title") else None,
        read_only=read_only,
        destructive=destructive_hint is True or (destructive_hint is None and not read_only),
        annotations=annotations,
        schema_digest=schema_digest,
        handle=invoke,
        generation=(0, connection.tool_generation, fingerprint),
        is_current=is_current,
    )


async def _server_matches(
    state: Any, connection: Any, matches_name: Callable[..., bool], ctx: Any,
) -> list[tuple[Any, str, Any, ResolvedMCPToolInfo]]:
    if not await connection.ensure_connected() or connection.toolset is None:
        return []
    toolset = connection.toolset
    try:
        tools = await toolset.get_tools(ctx)
    except Exception:
        return []
    if toolset is not connection.toolset:
        return []
    return [
        (connection, name, tool, _pinned_info(state, connection, toolset, name, tool))
        for name, tool in tools.items()
        if matches_name(
            server_name=connection.config.name,
            raw_tool_name=connection.raw_tool_name(name),
            exposed_name=name,
        )
    ]


async def resolve_direct_tool(
    state: Any, tool_spec: str,
) -> tuple[Any, str, Any, ResolvedMCPToolInfo] | None:
    """Pin the handle, rejecting an ambiguous unqualified mutating target."""
    from functools import partial

    ctx = make_direct_run_ctx()
    server_filter, separator, _ = tool_spec.partition(":")
    matches = []
    for server_name, connection in state.connections.items():
        if not separator or server_filter == server_name:
            matches.extend(await _server_matches(state, connection, partial(tool_name_matches, tool_spec), ctx))
    if len(matches) > 1 and any(not info.read_only or info.destructive for *_, info in matches):
        raise ValueError(f"Ambiguous MCP tool {tool_spec!r}. Choose a qualified 'server:tool' name.")
    return matches[0] if matches else None
