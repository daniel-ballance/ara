"""Extension, plugin, MCP server, and workspace trust routes (`/extensions`, `/plugins`, `/mcp`, `/trust`, `/reload`)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.http.common import (
    NO_STORE,
    ApiError,
    ServerContext,
    api_endpoint,
    ensure_json_content_type,
    map_errors,
    parse_json_body,
    reload_payload,
)
from ara.core.http.mcp_admin import build_mcp_admin_routes
from ara.core.http.models import ToggleMcpServerRequest, TogglePluginRequest, TrustWorkspaceRequest
from ara.git_utils import resolve_git_metadata

if TYPE_CHECKING:
    from ara.core.mcp_credentials import McpCredentialOverlayStore
    from ara.core.plugins import PluginGeneration, PluginRegistry
    from ara.core.session import AraRuntime


def _validate_extension_name(raw: str) -> str:
    """Validate a plugin or MCP server name passed in a URL path segment."""
    name = raw.strip()
    if (
        not name
        or name != raw
        or len(name) > 128
        or "/" in name
        or "\\" in name
        or ".." in name
        or any(ord(ch) < 32 or ch.isspace() for ch in name)
    ):
        raise ValueError(f"Invalid extension or server name: {raw!r}")
    return name


def _describe_extensions_snapshot(runtime: AraRuntime) -> dict[str, Any]:
    """Build a complete, read-only Settings snapshot for plugins, trust, prompts, packages, and MCP."""
    from ara.plugin_config import is_plugin_enabled, read_plugin_configs
    from ara.trust import discover_untrusted_project_items, is_project_mcp_trusted, is_workspace_trusted

    workspace_dir = runtime.workspace_dir.resolve()
    workspace_name, _git_branch = resolve_git_metadata(workspace_dir)
    allow_extensions = runtime.allow_extensions
    registry = runtime.plugins
    trust_override = registry.trust_override
    trusted = (
        bool(trust_override)
        if trust_override is not None
        else (allow_extensions and is_workspace_trusted(workspace_dir))
    )
    mcp_trusted = (
        bool(trust_override)
        if trust_override is not None
        else (allow_extensions and is_project_mcp_trusted(workspace_dir))
    )
    untrusted_items = (
        discover_untrusted_project_items(workspace_dir)
        if (allow_extensions and not trusted)
        else []
    )

    configs = read_plugin_configs(workspace_dir, trusted=trusted)
    gen = registry.current
    prompts_list = [
        {
            "name": tpl.name,
            "description": tpl.description,
            "source": tpl.source,
        }
        for tpl in sorted(gen.prompts.values(), key=lambda t: t.name.lower())
    ]

    return {
        "workspaceName": workspace_name,
        "workspaceDir": str(workspace_dir),
        "trusted": trusted,
        "mcpTrusted": mcp_trusted,
        "untrustedItems": untrusted_items,
        "plugins": _describe_plugins(
            registry, gen, workspace_dir, configs, trusted=trusted, allow_extensions=allow_extensions
        ),
        "pluginErrors": [e.model_dump(mode="json") for e in gen.errors],
        "prompts": prompts_list,
        "packages": _describe_packages(workspace_dir, enabled=allow_extensions and registry.load_entry_points),
        "mcp": _describe_mcp(
            gen,
            workspace_dir,
            allow_extensions=allow_extensions,
            trusted=mcp_trusted,
            plugin_enabled=is_plugin_enabled("mcp", configs),
            credentials=runtime.mcp_credentials,
        ),
    }


def _describe_packages(workspace_dir: Path, *, enabled: bool) -> list[dict[str, Any]]:
    if not enabled:
        return []
    from ara.packages import list_installed_packages

    try:
        return [pkg.to_dict() for pkg in list_installed_packages(workspace_dir)]
    except Exception:
        return []


def _describe_plugins(
    registry: PluginRegistry,
    gen: PluginGeneration,
    workspace_dir: Path,
    configs: dict[str, Any],
    *,
    trusted: bool,
    allow_extensions: bool,
) -> list[dict[str, Any]]:
    from ara.plugin_config import is_plugin_enabled, read_plugins_table

    proj_plugins = read_plugins_table(workspace_dir / ".ara.toml") if trusted else {}

    def workspace_override(name: str) -> bool | None:
        entry = proj_plugins.get(name)
        if isinstance(entry, dict) and "enabled" in entry:
            return entry["enabled"] is True
        return None

    plugins_list: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for ext in gen.extensions:
        summary = ext.summary()
        seen_names.add(summary.name)
        plugins_list.append(
            {
                "name": summary.name,
                "description": summary.description,
                "source": ext.source,
                "sourceLabel": ext.source_label,
                "enabled": True,
                "configurable": summary.name != "ara",
                "workspaceOverride": workspace_override(summary.name),
                "commands": list(summary.commands),
                "actions": list(summary.actions),
                "capabilityCount": summary.capability_count,
                "hasStatusChips": summary.has_status_chips,
            }
        )

    # Surface disabled plugins without importing their code so Settings can re-enable them.
    if allow_extensions:
        candidates = _discover_plugin_candidates(registry, workspace_dir, trusted=trusted)
        for name, description, source, source_label in candidates:
            if name == "ara" or name in seen_names or is_plugin_enabled(name, configs):
                continue
            seen_names.add(name)
            plugins_list.append(
                {
                    "name": name,
                    "description": description,
                    "source": source,
                    "sourceLabel": source_label,
                    "enabled": False,
                    "configurable": True,
                    "workspaceOverride": workspace_override(name),
                    "commands": [],
                    "actions": [],
                    "capabilityCount": 0,
                    "hasStatusChips": False,
                }
            )
    return plugins_list


def _discover_plugin_candidates(
    registry: PluginRegistry, workspace_dir: Path, *, trusted: bool
) -> Iterator[tuple[str, str, str, str]]:
    for builtin in registry.builtins:
        name = builtin.name or "builtin"
        yield name, builtin.description, "builtin", f"builtin:{name}"

    scan_dirs = list(registry.explicit_plugin_dirs)
    if not scan_dirs:
        if trusted:
            scan_dirs.append((workspace_dir / ".ara" / "plugins", "workspace"))
        scan_dirs.append((Path.home() / ".ara" / "plugins", "user"))
    for directory, source in scan_dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.py")):
            if not path.name.startswith("_"):
                yield path.stem, "", source, str(path)

    if registry.load_entry_points:
        import importlib.metadata

        for entry in importlib.metadata.entry_points(group="ara.plugins"):
            yield entry.name, "", "package", f"entrypoint:{entry.name}"


def _describe_mcp(
    gen: PluginGeneration,
    workspace_dir: Path,
    *,
    allow_extensions: bool,
    trusted: bool,
    plugin_enabled: bool,
    credentials: McpCredentialOverlayStore,
) -> dict[str, Any]:
    from ara.core.mcp_config import mcp_credential_metadata
    from ara.core.mcp_plugin import get_mcp_runtime, has_untrusted_project_mcp, list_mcp_server_entries

    mcp_entries: dict[str, dict[str, Any]] = {}
    if allow_extensions:
        for entry in list_mcp_server_entries(workspace_dir, trust_project=trusted, credentials=credentials):
            mcp_entries[entry["name"]] = {
                **entry,
                "state": "disabled" if not entry["enabled"] else "lazy",
                "lastError": None,
                "errorCode": None,
                "toolCount": None,
                "pendingTasks": 0,
            }

    ext = gen.get("mcp")
    state = get_mcp_runtime(ext.host if ext is not None else None)
    if state is not None:
        state.describe_connections(mcp_entries)
        for name, connection in state.connections.items():
            if "targetDigest" not in mcp_entries[name]:
                mcp_entries[name].update(mcp_credential_metadata(connection.config, credentials))
    return {
        "pluginEnabled": plugin_enabled,
        "untrustedProjectFile": (
            state.untrusted_project_file
            if state is not None
            else (allow_extensions and has_untrusted_project_mcp(workspace_dir))
        ),
        "servers": [mcp_entries[name] for name in sorted(mcp_entries, key=str.lower)],
        "recentEvents": state.describe_recent_events() if state is not None else [],
    }


def _extension_name_param(request: Request) -> str:
    with map_errors((ValueError, 400)):
        return _validate_extension_name(request.path_params["name"])


async def _mcp_connection_action(runtime: AraRuntime, name: str | None, *, reconnect: bool) -> JSONResponse:
    from ara.core.mcp_plugin import get_mcp_runtime

    await runtime.start()
    active_gen = runtime.plugins.current
    active_gen.acquire()
    try:
        mcp_ext = active_gen.get("mcp")
        host = mcp_ext.host if mcp_ext is not None else None
        mcp_state = get_mcp_runtime(host)
        if mcp_state is None:
            return JSONResponse({"detail": "MCP extension is not active."}, status_code=404)
        if name is not None:
            conn = mcp_state.connections.get(name)
            if conn is None:
                return JSONResponse({"detail": f"MCP server {name!r} is not active."}, status_code=404)
            ok = await (conn.reconnect() if reconnect else conn.ensure_connected())
            if host is not None:
                await host.refresh_status()
            return JSONResponse(
                {
                    "ok": ok,
                    "error": conn.last_error,
                    "errorCode": conn.error_code,
                    "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                    "extensions": _describe_extensions_snapshot(runtime),
                },
                headers=NO_STORE,
            )
        results: dict[str, bool] = {}
        for srv_name, conn in mcp_state.connections.items():
            results[srv_name] = await conn.reconnect()
        if host is not None:
            await host.refresh_status()
        return JSONResponse(
            {
                "ok": all(results.values()) if results else True,
                "results": results,
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                "extensions": _describe_extensions_snapshot(runtime),
            },
            headers=NO_STORE,
        )
    finally:
        active_gen.release()


def build_extension_routes(ctx: ServerContext) -> list[Route]:
    """Return `/reload`, `/extensions`, `/plugins/{name}`, `/mcp/*`, and `/trust` routes."""
    runtime = ctx.runtime

    async def reload_plugins(_request: Request) -> JSONResponse:
        result = await runtime.request_reload()
        return reload_payload(runtime, _describe_extensions_snapshot, **result.model_dump(mode="json"))

    async def get_extensions_endpoint(_request: Request) -> JSONResponse:
        return JSONResponse(_describe_extensions_snapshot(runtime), headers=NO_STORE)

    @api_endpoint
    async def patch_plugin_endpoint(request: Request) -> JSONResponse:
        ensure_json_content_type(request)
        name = _extension_name_param(request)
        if name == "ara":
            raise ApiError.detail(400, "The core 'ara' extension cannot be disabled.")
        req = await parse_json_body(request, TogglePluginRequest)

        from ara.plugin_config import set_plugin_enabled
        from ara.trust import is_workspace_trusted

        if req.scope == "workspace" and not is_workspace_trusted(runtime.workspace_dir):
            raise ApiError.detail(
                400,
                "Workspace is not trusted yet; trust the workspace before writing "
                "project-scoped plugin settings in `.ara.toml`, or use global scope.",
            )
        with map_errors(((OSError, ValueError), 400)):
            _path, warning = set_plugin_enabled(
                name,
                req.enabled,
                project_dir=runtime.workspace_dir,
                workspace_scope=(req.scope == "workspace"),
            )
        result = await runtime.request_reload()
        return reload_payload(
            runtime, _describe_extensions_snapshot,
            ok=True, warning=warning, reload=result.model_dump(mode="json"),
        )

    @api_endpoint
    async def patch_mcp_server_endpoint(request: Request) -> JSONResponse:
        ensure_json_content_type(request)
        name = _extension_name_param(request)
        req = await parse_json_body(request, ToggleMcpServerRequest)

        from ara.core.mcp_plugin import set_mcp_server_enabled

        with map_errors((PermissionError, 403), (KeyError, 404), ((OSError, ValueError), 400)):
            set_mcp_server_enabled(name, req.enabled, workspace_dir=runtime.workspace_dir, scope=req.scope)
        result = await runtime.request_reload()
        return reload_payload(
            runtime, _describe_extensions_snapshot, ok=True, reload=result.model_dump(mode="json")
        )

    async def reconnect_all_mcp_endpoint(_request: Request) -> JSONResponse:
        return await _mcp_connection_action(runtime, None, reconnect=True)

    @api_endpoint
    async def connect_mcp_server_endpoint(request: Request) -> JSONResponse:
        return await _mcp_connection_action(runtime, _extension_name_param(request), reconnect=False)

    @api_endpoint
    async def reconnect_mcp_server_endpoint(request: Request) -> JSONResponse:
        return await _mcp_connection_action(runtime, _extension_name_param(request), reconnect=True)

    async def get_trust_endpoint(_request: Request) -> JSONResponse:
        snap = _describe_extensions_snapshot(runtime)
        keys = ("workspaceName", "workspaceDir", "trusted", "mcpTrusted", "untrustedItems")
        return JSONResponse({k: snap[k] for k in keys}, headers=NO_STORE)

    @api_endpoint
    async def post_trust_endpoint(request: Request) -> JSONResponse:
        scope: Literal["workspace", "mcp"] = "workspace"
        if (await request.body()).strip():
            ensure_json_content_type(request)
            req = await parse_json_body(request, TrustWorkspaceRequest)
            scope = req.scope

        from ara.trust import trust_project_mcp, trust_workspace

        if scope == "mcp":
            trust_project_mcp(runtime.workspace_dir)
        else:
            trust_workspace(runtime.workspace_dir)
        result = await runtime.request_reload()
        return reload_payload(
            runtime, _describe_extensions_snapshot,
            ok=True, scope=scope, reload=result.model_dump(mode="json"),
        )

    async def delete_trust_endpoint(_request: Request) -> JSONResponse:
        from ara.trust import revoke_workspace_trust

        revoked = revoke_workspace_trust(runtime.workspace_dir)
        result = await runtime.request_reload()
        return reload_payload(
            runtime, _describe_extensions_snapshot,
            ok=True, revoked=revoked, reload=result.model_dump(mode="json"),
        )

    return [
        Route("/reload", reload_plugins, methods=["POST"]),
        Route("/extensions", get_extensions_endpoint, methods=["GET"]),
        Route("/plugins/{name}", patch_plugin_endpoint, methods=["PATCH"]),
        Route("/mcp/reconnect", reconnect_all_mcp_endpoint, methods=["POST"]),
        Route("/mcp/{name}", patch_mcp_server_endpoint, methods=["PATCH"]),
        *build_mcp_admin_routes(
            runtime, _describe_extensions_snapshot, _extension_name_param, has_server_token=ctx.has_server_token,
        ),
        Route("/mcp/{name}/connect", connect_mcp_server_endpoint, methods=["POST"]),
        Route("/mcp/{name}/reconnect", reconnect_mcp_server_endpoint, methods=["POST"]),
        Route("/trust", get_trust_endpoint, methods=["GET"]),
        Route("/trust", post_trust_endpoint, methods=["POST"]),
        Route("/trust", delete_trust_endpoint, methods=["DELETE"]),
    ]
