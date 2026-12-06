"""MCP 2.0 server configuration discovery, trust checks, sanitization, and toggling.

Zero eager `fastmcp` imports.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import from_json, to_json

from ara.fs_utils import atomic_write_text
from ara.settings import user_config_dir
from ara.trust import is_project_mcp_trusted


class MCPServerConfig(BaseModel):
    """Configuration for one MCP 2.0 server (`.mcp.json` or programmatic)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    # Stdio transport
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] | None = None
    cwd: str | None = None
    # Streamable HTTP transport
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    # In-memory FastMCP server instance (for tests / embedded servers)
    server: Any | None = None
    # MCP 2.0 extensions
    events: list[str] = Field(default_factory=list)
    task_tools: list[str] = Field(default_factory=list)
    task_mode: Literal["wait", "fire_and_wake"] = "fire_and_wake"
    auto_wake: bool = True
    enable_skills: bool = True
    enable_resources_prompts: bool = True
    enable_elicitation: bool = True
    legacy_mode: bool = False

    def config_fingerprint(self) -> str:
        """Stable fingerprint over all config fields (headers, env, cwd, flags, in-memory server id)."""
        payload = self.model_dump(mode="json", exclude={"server"})
        if self.server is not None:
            payload["_server_id"] = id(self.server)
        return hashlib.sha256(to_json(payload)).hexdigest()[:16]


def has_untrusted_project_mcp(workspace_dir: Path) -> bool:
    """Return True if `<workspace>/.mcp.json` exists with enabled servers and is not yet trusted."""
    proj_file = workspace_dir.resolve() / ".mcp.json"
    if not proj_file.is_file() or is_project_mcp_trusted(workspace_dir):
        return False
    try:
        raw = from_json(proj_file.read_bytes())
    except Exception:
        return False
    servers = raw.get("mcpServers") if isinstance(raw, dict) else None
    return isinstance(servers, dict) and any(
        isinstance(v, dict) and not v.get("disabled") for v in servers.values()
    )


def load_mcp_server_configs(
    workspace_dir: Path,
    *,
    trust_project: bool | None = None,
) -> list[MCPServerConfig]:
    """Load merged MCP server configs from `~/.config/ara/mcp.json` and trusted `<workspace>/.mcp.json`."""
    allow_project = (
        trust_project if trust_project is not None else is_project_mcp_trusted(workspace_dir)
    )
    candidates: list[Path] = [user_config_dir() / "mcp.json"]
    if allow_project:
        candidates.append(workspace_dir.resolve() / ".mcp.json")

    merged: dict[str, MCPServerConfig] = {}
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = from_json(path.read_bytes())
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        servers_map = raw.get("mcpServers")
        if not isinstance(servers_map, dict):
            continue
        for name, entry in servers_map.items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                continue
            if entry.get("disabled") is True:
                merged.pop(name, None)
                continue
            payload = {"name": name, **entry}
            try:
                merged[name] = MCPServerConfig.model_validate(payload)
            except Exception:
                continue
    return list(merged.values())


def _sanitize_mcp_target(
    *,
    url: str | None = None,
    command: str | None = None,
    args: Sequence[str] = (),
    in_process: bool = False,
) -> tuple[Literal["stdio", "http", "in_process", "unknown"], str]:
    """Return `(transport, safe_display_target)` without leaking query params, userinfo, env, or headers."""
    if in_process:
        return "in_process", "in-process"
    if url:
        try:
            parts = urlsplit(str(url))
            host = parts.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            netloc = f"{host}:{parts.port}" if parts.port else host
            safe_url = urlunsplit((parts.scheme, netloc, parts.path, "", "")) if netloc else str(url)
        except Exception:
            safe_url = str(url).split("?", 1)[0]
        return "http", safe_url
    if command:
        pieces = [str(command), *(str(a) for a in args)]
        rendered = " ".join(pieces)
        if len(rendered) > 120:
            rendered = rendered[:117] + "..."
        return "stdio", rendered
    return "unknown", ""


def list_mcp_server_entries(
    workspace_dir: Path,
    *,
    trust_project: bool | None = None,
) -> list[dict[str, Any]]:
    """Return configured MCP server entries (including `disabled: true`) from user and trusted workspace JSON."""
    allow_project = (
        trust_project if trust_project is not None else is_project_mcp_trusted(workspace_dir)
    )
    sources: list[tuple[Path, Literal["user", "workspace"]]] = [
        (user_config_dir() / "mcp.json", "user")
    ]
    if allow_project:
        sources.append((workspace_dir.resolve() / ".mcp.json", "workspace"))

    merged: dict[str, dict[str, Any]] = {}
    for path, scope in sources:
        if not path.is_file():
            continue
        try:
            raw = from_json(path.read_bytes())
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        servers_map = raw.get("mcpServers")
        if not isinstance(servers_map, dict):
            continue
        for name, entry in servers_map.items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                continue
            disabled = entry.get("disabled") is True
            raw_args = entry.get("args")
            args_list = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
            transport, target = _sanitize_mcp_target(
                url=entry.get("url") if isinstance(entry.get("url"), str) else None,
                command=entry.get("command") if isinstance(entry.get("command"), str) else None,
                args=args_list,
            )
            raw_events = entry.get("events")
            events_list = [str(e) for e in raw_events] if isinstance(raw_events, list) else []
            task_mode = entry.get("task_mode")
            merged[name] = {
                "name": name,
                "scope": scope,
                "transport": transport,
                "target": target,
                "enabled": not disabled,
                "events": events_list,
                "taskMode": task_mode if task_mode in ("wait", "fire_and_wake") else "fire_and_wake",
                "canToggle": True,
            }
    return list(merged.values())


def set_mcp_server_enabled(
    name: str,
    enabled: bool,
    *,
    workspace_dir: Path,
    scope: Literal["user", "workspace"] | None = None,
) -> Path:
    """Persist `disabled` state for one configured MCP server in user `mcp.json` or trusted `.mcp.json`."""
    user_path = user_config_dir() / "mcp.json"
    proj_path = workspace_dir.resolve() / ".mcp.json"
    allow_project = is_project_mcp_trusted(workspace_dir)

    def _read_doc(path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            data = from_json(path.read_bytes())
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    target_path: Path | None = None
    doc: dict[str, Any] | None = None
    if scope == "workspace":
        if not allow_project:
            raise PermissionError("Workspace `.mcp.json` is not trusted yet.")
        doc = _read_doc(proj_path)
        target_path = proj_path
    elif scope == "user":
        doc = _read_doc(user_path)
        target_path = user_path
    else:
        if allow_project:
            proj_doc = _read_doc(proj_path)
            proj_servers = proj_doc.get("mcpServers") if isinstance(proj_doc, dict) else None
            if isinstance(proj_servers, dict) and name in proj_servers:
                doc = proj_doc
                target_path = proj_path
        if doc is None:
            user_doc = _read_doc(user_path)
            user_servers = user_doc.get("mcpServers") if isinstance(user_doc, dict) else None
            if isinstance(user_servers, dict) and name in user_servers:
                doc = user_doc
                target_path = user_path

    if doc is None or target_path is None:
        raise KeyError(f"MCP server {name!r} is not configured in an editable mcp.json file.")
    servers_map = doc.get("mcpServers")
    if not isinstance(servers_map, dict) or name not in servers_map or not isinstance(servers_map[name], dict):
        raise KeyError(f"MCP server {name!r} not found in {target_path}.")

    entry = dict(servers_map[name])
    if enabled:
        entry.pop("disabled", None)
    else:
        entry["disabled"] = True
    updated_servers = dict(servers_map)
    updated_servers[name] = entry
    updated_doc = dict(doc)
    updated_doc["mcpServers"] = updated_servers

    rendered = to_json(updated_doc, indent=2).decode("utf-8") + "\n"
    existing_mode = (target_path.stat().st_mode & 0o777) if target_path.exists() else 0o600
    atomic_write_text(
        target_path,
        rendered,
        mode=existing_mode if target_path == proj_path else 0o600,
        fsync=True,
    )
    return target_path


def servers_fingerprint(
    servers: Sequence[MCPServerConfig], *, untrusted_project_file: bool
) -> str:
    """Compute a full config fingerprint across all configured MCP servers + trust flag."""
    parts = [f"untrusted={int(untrusted_project_file)}"]
    for cfg in sorted(servers, key=lambda c: c.name):
        parts.append(f"{cfg.name}:{cfg.config_fingerprint()}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
