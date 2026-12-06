"""Extension, plugin, MCP server, and workspace trust routes (`/extensions`, `/plugins`, `/mcp`, `/trust`, `/reload`)."""

from __future__ import annotations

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
from ara.core.http.models import ToggleMcpServerRequest, TogglePluginRequest, TrustWorkspaceRequest
from ara.git_utils import resolve_git_metadata

if TYPE_CHECKING:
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
    import importlib.metadata

    from ara.core.mcp_plugin import (
        _MCPState,
        _sanitize_mcp_target,
        has_untrusted_project_mcp,
        list_mcp_server_entries,
    )
    from ara.packages import list_installed_packages
    from ara.plugin_config import _read_plugins_table, is_plugin_enabled, read_plugin_configs
    from ara.trust import (
        discover_untrusted_project_items,
        is_project_mcp_trusted,
        is_workspace_trusted,
    )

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
    proj_plugins = _read_plugins_table(workspace_dir / ".ara.toml") if trusted else {}

    def _workspace_override(name: str) -> bool | None:
        entry = proj_plugins.get(name)
        if isinstance(entry, dict) and "enabled" in entry:
            return entry["enabled"] is True
        return None

    gen = registry.current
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
                "workspaceOverride": _workspace_override(summary.name),
                "commands": list(summary.commands),
                "actions": list(summary.actions),
                "capabilityCount": summary.capability_count,
                "hasStatusChips": summary.has_status_chips,
            }
        )

    # Also surface disabled plugins without importing their code so Settings can re-enable them.
    if allow_extensions:
        for builtin in registry.builtins:
            bname = builtin.name or "builtin"
            if bname == "ara" or bname in seen_names:
                continue
            if not is_plugin_enabled(bname, configs):
                seen_names.add(bname)
                plugins_list.append(
                    {
                        "name": bname,
                        "description": builtin.description,
                        "source": "builtin",
                        "sourceLabel": f"builtin:{bname}",
                        "enabled": False,
                        "configurable": True,
                        "workspaceOverride": _workspace_override(bname),
                        "commands": [],
                        "actions": [],
                        "capabilityCount": 0,
                        "hasStatusChips": False,
                    }
                )

        scan_dirs: list[tuple[Path, str]] = []
        explicit_dirs = registry.explicit_plugin_dirs
        if explicit_dirs:
            scan_dirs.extend(explicit_dirs)
        else:
            if trusted:
                scan_dirs.append((workspace_dir / ".ara" / "plugins", "workspace"))
            scan_dirs.append((Path.home() / ".ara" / "plugins", "user"))

        for directory, src in scan_dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.py")):
                if path.name.startswith("_"):
                    continue
                stem = path.stem
                if stem == "ara" or stem in seen_names:
                    continue
                if not is_plugin_enabled(stem, configs):
                    seen_names.add(stem)
                    plugins_list.append(
                        {
                            "name": stem,
                            "description": "",
                            "source": src,
                            "sourceLabel": str(path),
                            "enabled": False,
                            "configurable": True,
                            "workspaceOverride": _workspace_override(stem),
                            "commands": [],
                            "actions": [],
                            "capabilityCount": 0,
                            "hasStatusChips": False,
                        }
                    )

        if registry.load_entry_points:
            for ep in importlib.metadata.entry_points(group="ara.plugins"):
                ep_name = ep.name
                if ep_name == "ara" or ep_name in seen_names:
                    continue
                if not is_plugin_enabled(ep_name, configs):
                    seen_names.add(ep_name)
                    plugins_list.append(
                        {
                            "name": ep_name,
                            "description": "",
                            "source": "package",
                            "sourceLabel": f"entrypoint:{ep_name}",
                            "enabled": False,
                            "configurable": True,
                            "workspaceOverride": _workspace_override(ep_name),
                            "commands": [],
                            "actions": [],
                            "capabilityCount": 0,
                            "hasStatusChips": False,
                        }
                    )

    prompts_list = [
        {
            "name": tpl.name,
            "description": tpl.description,
            "source": tpl.source,
        }
        for tpl in sorted(gen.prompts.values(), key=lambda t: t.name.lower())
    ]

    packages_list: list[dict[str, Any]] = []
    if allow_extensions and registry.load_entry_points:
        try:
            packages_list = [
                pkg.to_dict() for pkg in list_installed_packages(workspace_dir)
            ]
        except Exception:
            packages_list = []

    # MCP servers: merge configured entries (including disabled) with live runtime connections.
    mcp_plugin_enabled = is_plugin_enabled("mcp", configs)
    mcp_entries: dict[str, dict[str, Any]] = {}
    if allow_extensions:
        for entry in list_mcp_server_entries(workspace_dir, trust_project=mcp_trusted):
            mcp_entries[entry["name"]] = {
                **entry,
                "state": "disabled" if not entry["enabled"] else "lazy",
                "lastError": None,
                "pendingTasks": 0,
            }

    mcp_ext = gen.get("mcp")
    mcp_state: _MCPState | None = None
    if mcp_ext is not None and mcp_ext.host is not None and isinstance(mcp_ext.host.state, _MCPState):
        mcp_state = mcp_ext.host.state

    recent_events: list[dict[str, Any]] = []
    if mcp_state is not None:
        for name, conn in mcp_state.connections.items():
            conn_state = (
                "connected"
                if conn.connected
                else ("error" if conn.last_error else "lazy")
            )
            if name in mcp_entries:
                mcp_entries[name]["state"] = conn_state
                mcp_entries[name]["lastError"] = conn.last_error
                mcp_entries[name]["pendingTasks"] = conn.pending_count
            else:
                transport, target = _sanitize_mcp_target(
                    url=conn.config.url,
                    command=conn.config.command,
                    args=conn.config.args,
                    in_process=conn.config.server is not None,
                )
                mcp_entries[name] = {
                    "name": name,
                    "scope": "runtime",
                    "transport": transport,
                    "target": target,
                    "enabled": True,
                    "events": list(conn.config.events),
                    "taskMode": conn.config.task_mode,
                    "canToggle": False,
                    "state": conn_state,
                    "lastError": conn.last_error,
                    "pendingTasks": conn.pending_count,
                }
        recent_events = [
            {
                "server": ev.server,
                "eventName": ev.event_name,
                "eventId": ev.event_id,
            }
            for ev in list(mcp_state.recent_events)[-5:]
        ]

    untrusted_mcp = (
        mcp_state.untrusted_project_file
        if mcp_state is not None
        else (allow_extensions and has_untrusted_project_mcp(workspace_dir))
    )

    return {
        "workspaceName": workspace_name,
        "workspaceDir": str(workspace_dir),
        "trusted": trusted,
        "mcpTrusted": mcp_trusted,
        "untrustedItems": untrusted_items,
        "plugins": plugins_list,
        "pluginErrors": [e.model_dump(mode="json") for e in gen.errors],
        "prompts": prompts_list,
        "packages": packages_list,
        "mcp": {
            "pluginEnabled": mcp_plugin_enabled,
            "untrustedProjectFile": untrusted_mcp,
            "servers": [mcp_entries[k] for k in sorted(mcp_entries.keys(), key=str.lower)],
            "recentEvents": recent_events,
        },
    }


def _extension_name_param(request: Request) -> str:
    with map_errors((ValueError, 400)):
        return _validate_extension_name(request.path_params["name"])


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

    async def _mcp_connection_action(name: str | None, *, reconnect: bool) -> JSONResponse:
        from ara.core.mcp_plugin import _MCPState

        await runtime.start()
        active_gen = runtime.plugins.current
        active_gen.acquire()
        try:
            mcp_ext = active_gen.get("mcp")
            mcp_state = (
                mcp_ext.host.state
                if (mcp_ext is not None and mcp_ext.host is not None and isinstance(mcp_ext.host.state, _MCPState))
                else None
            )
            if mcp_state is None:
                return JSONResponse({"detail": "MCP extension is not active."}, status_code=404)
            if name is not None:
                conn = mcp_state.connections.get(name)
                if conn is None:
                    return JSONResponse({"detail": f"MCP server {name!r} is not active."}, status_code=404)
                ok = await (conn.reconnect() if reconnect else conn.ensure_connected())
                if mcp_ext is not None and mcp_ext.host is not None:
                    await mcp_ext.host.refresh_status()
                return JSONResponse(
                    {
                        "ok": ok,
                        "error": conn.last_error,
                        "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                        "extensions": _describe_extensions_snapshot(runtime),
                    },
                    headers=NO_STORE,
                )
            results: dict[str, bool] = {}
            for srv_name, conn in mcp_state.connections.items():
                results[srv_name] = await conn.reconnect()
            if mcp_ext is not None and mcp_ext.host is not None:
                await mcp_ext.host.refresh_status()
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

    async def reconnect_all_mcp_endpoint(_request: Request) -> JSONResponse:
        return await _mcp_connection_action(None, reconnect=True)

    @api_endpoint
    async def connect_mcp_server_endpoint(request: Request) -> JSONResponse:
        return await _mcp_connection_action(_extension_name_param(request), reconnect=False)

    @api_endpoint
    async def reconnect_mcp_server_endpoint(request: Request) -> JSONResponse:
        return await _mcp_connection_action(_extension_name_param(request), reconnect=True)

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
        Route("/mcp/{name}/connect", connect_mcp_server_endpoint, methods=["POST"]),
        Route("/mcp/{name}/reconnect", reconnect_mcp_server_endpoint, methods=["POST"]),
        Route("/trust", get_trust_endpoint, methods=["GET"]),
        Route("/trust", post_trust_endpoint, methods=["POST"]),
        Route("/trust", delete_trust_endpoint, methods=["DELETE"]),
    ]
