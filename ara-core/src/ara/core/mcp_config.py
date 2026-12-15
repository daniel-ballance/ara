"""MCP 2.0 server configuration discovery, trust checks, sanitization, and toggling.

Zero eager `fastmcp` imports.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic.alias_generators import to_camel
from pydantic_core import from_json, to_json

from ara.core.mcp_credentials import (
    McpCredentialOverlayStore,
    McpCredentialOverride,
    McpCredentialsRequired,
    compute_mcp_target_digest,
)
from ara.fs_utils import atomic_write_text, file_lock
from ara.settings import user_config_dir
from ara.trust import is_project_mcp_trusted


class _McpPublicSettings(BaseModel):
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    url: str | None = None
    public_env: dict[str, str] = Field(default_factory=dict)
    managed_secrets: bool = False
    header_names: list[str] = Field(default_factory=list)
    env_names: list[str] = Field(default_factory=list)
    events: list[str] = Field(default_factory=list)
    task_tools: list[str] = Field(default_factory=list)
    no_speculate_tools: list[str] = Field(default_factory=list)
    task_mode: Literal["wait", "fire_and_wake"] = "fire_and_wake"
    auto_wake: bool = True
    enable_skills: bool = True
    enable_resources_prompts: bool = True
    enable_elicitation: bool = True
    legacy_mode: bool = False


class MCPServerConfig(_McpPublicSettings):
    """Configuration for one MCP 2.0 server (`.mcp.json` or programmatic)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    env: dict[str, str] | None = Field(default=None, repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    server: Any | None = None
    credential_override: McpCredentialOverride | None = Field(default=None, exclude=True, repr=False)

    def connection_credentials(self) -> tuple[dict[str, str] | None, dict[str, str]]:
        if not self.managed_secrets:
            env = (self.env or {}) | self.public_env
            return env or None, self.headers
        if not (self.env_names or self.header_names):
            return self.public_env or None, {}
        override = self.credential_override
        if override is None or not override.satisfies(self):
            raise McpCredentialsRequired()
        env = self.public_env | override.env_secrets
        return env or None, dict(override.header_secrets)

    def config_fingerprint(self) -> str:
        """Stable fingerprint over all config fields (headers, env, cwd, flags, in-memory server id)."""
        payload = self.model_dump(mode="json", exclude={"server"})
        if self.server is not None:
            payload["_server_id"] = id(self.server)
        return hashlib.sha256(to_json(payload)).hexdigest()[:16]


class McpServerUpsert(_McpPublicSettings):
    """Editable public configuration. Legacy literal credentials remain a file-only option."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", strict=True)

    transport: Literal["http", "stdio"] | None = None
    enabled: bool = True

    @model_validator(mode="after")
    def validate_target(self) -> McpServerUpsert:
        if bool(self.url) == bool(self.command):
            raise ValueError("Specify exactly one MCP URL or command.")
        if self.transport and self.transport != ("http" if self.url else "stdio"):
            raise ValueError("MCP transport does not match the target.")
        if self.url:
            parts = urlsplit(self.url)
            if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or parts.port == 0
                or any(ch.isspace() or ord(ch) < 32 for ch in self.url)):
                raise ValueError("Use an HTTP(S) MCP URL without user information, query parameters, or a fragment.")
            if self.args or self.cwd or self.public_env or self.env_names:
                raise ValueError("HTTP MCP servers cannot use stdio settings.")
        elif not self.command or not self.command.strip() or self.header_names:
            raise ValueError("Stdio MCP servers require a command and cannot use headers.")
        if (self.env_names or self.header_names) and not self.managed_secrets:
            raise ValueError("Declaring credential names requires managed secrets.")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in (*self.public_env, *self.env_names)):
            raise ValueError("Invalid MCP environment variable name.")
        if any(not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name) for name in self.header_names):
            raise ValueError("Invalid MCP header name.")
        if set(self.env_names).intersection(self.public_env):
            raise ValueError("A managed variable cannot also be configured as public environment.")
        return self


def _config_from_entry(name: str, entry: dict[str, Any]) -> MCPServerConfig | None:
    payload = {**entry, "name": name, "server": None, "credential_override": None}
    try:
        return MCPServerConfig.model_validate(payload)
    except ValidationError:
        return None


def mcp_credential_metadata(
    cfg: MCPServerConfig, credentials: McpCredentialOverlayStore | None = None,
) -> dict[str, Any]:
    return {
        "headerNames": sorted(set(cfg.header_names), key=str.lower),
        "envNames": sorted(set(cfg.env_names)),
        "managedSecrets": cfg.managed_secrets,
        "targetDigest": compute_mcp_target_digest(cfg),
        "hasLiteralCredentials": bool(cfg.env or cfg.headers),
        "hasCredentials": (
            credentials is not None and credentials.matching(cfg) is not None
            if cfg.managed_secrets else bool(cfg.env or cfg.headers)
        ),
    }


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
    include_disabled: bool = False,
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
            if entry.get("disabled") is True and not include_disabled:
                merged.pop(name, None)
                continue
            cfg = _config_from_entry(name, entry)
            if cfg is not None:
                merged[name] = cfg
    return list(merged.values())


def sanitize_mcp_target(
    *,
    url: str | None = None,
    command: str | None = None,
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
            safe_url = urlunsplit((parts.scheme, netloc, parts.path, "", "")) if netloc else "Invalid URL"
        except Exception:
            safe_url = "Invalid URL"
        return "http", safe_url
    if command:
        return "stdio", command if len(command) <= 120 else command[:117] + "..."
    return "unknown", ""


def _public_stdio_settings(cfg: MCPServerConfig, literal_values: list[str]) -> dict[str, Any]:
    if not cfg.command or cfg.url:
        return {}
    fields = {
        "command": cfg.command, "args": cfg.args, "cwd": cfg.cwd, "publicEnv": cfg.public_env,
    }
    values = [cfg.command, *cfg.args, cfg.cwd or "", *cfg.public_env, *cfg.public_env.values()]
    if any(any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
           or any(secret in value for secret in literal_values) for value in values):
        return {}
    return fields


def list_mcp_server_entries(
    workspace_dir: Path,
    *,
    trust_project: bool | None = None,
    credentials: McpCredentialOverlayStore | None = None,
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
            transport, target = sanitize_mcp_target(
                url=entry.get("url") if isinstance(entry.get("url"), str) else None,
                command=entry.get("command") if isinstance(entry.get("command"), str) else None,
            )
            raw_events = entry.get("events")
            events_list = [str(e) for e in raw_events] if isinstance(raw_events, list) else []
            task_mode = entry.get("task_mode")
            cfg = _config_from_entry(name, entry)
            literal_values = [
                value for key in ("env", "headers") if isinstance(entry.get(key), dict)
                for value in entry[key].values() if isinstance(value, str) and value
            ]
            merged[name] = {
                **(mcp_credential_metadata(cfg, credentials) if cfg is not None else {
                    "headerNames": [], "envNames": [], "managedSecrets": False,
                    "targetDigest": None, "hasCredentials": False,
                    "hasLiteralCredentials": bool(literal_values),
                }),
                **(_public_stdio_settings(cfg, literal_values) if cfg is not None and scope == "user" else {}),
                "name": name,
                "scope": scope,
                "transport": transport,
                "target": "Redacted target" if any(
                    secret in target or (cfg and cfg.command and secret in cfg.command) for secret in literal_values
                ) else target,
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
    with file_lock(_config_lock_path(target_path)):
        doc = _read_doc(target_path)
        servers_map = doc.get("mcpServers") if doc is not None else None
        if doc is None or not isinstance(servers_map, dict) or not isinstance(servers_map.get(name), dict):
            raise KeyError(f"MCP server {name!r} not found in {target_path}.")
        entry = dict(servers_map[name])
        if enabled:
            entry.pop("disabled", None)
        else:
            entry["disabled"] = True
        servers_map[name] = entry
        existing_mode = (target_path.stat().st_mode & 0o777) if target_path == proj_path else 0o600
        _write_mcp_doc(target_path, doc, mode=existing_mode)
    return target_path


def _config_lock_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.lock")


def _write_mcp_doc(path: Path, doc: dict[str, Any], *, mode: int = 0o600) -> None:
    atomic_write_text(path, to_json(doc, indent=2).decode("utf-8") + "\n", mode=mode, fsync=True)


def _read_user_mcp_doc(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        doc = from_json(path.read_bytes())
    except FileNotFoundError:
        doc = {}
    except ValueError:
        raise ValueError("User MCP config is invalid JSON.") from None
    if not isinstance(doc, dict):
        raise ValueError("User MCP config must be a JSON object.")
    servers = doc.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("User MCP config must contain a server mapping.")
    return doc, servers


def _same_legacy_target(existing: Mapping[str, Any], settings: McpServerUpsert) -> bool:
    """Return True only when an edit preserves the exact transport and public target."""
    if settings.url is not None:
        return (
            existing.get("url") == settings.url
            and not existing.get("command")
            and not existing.get("args")
            and existing.get("cwd") is None
            and not existing.get("public_env")
        )
    existing_args = existing.get("args") if isinstance(existing.get("args"), list) else []
    existing_pub_env = existing.get("public_env") if isinstance(existing.get("public_env"), dict) else {}
    return (
        existing.get("url") is None
        and existing.get("command") == settings.command
        and existing_args == list(settings.args)
        and existing.get("cwd") == settings.cwd
        and existing_pub_env == dict(settings.public_env)
    )


def upsert_mcp_server_config(name: str, settings: McpServerUpsert, *, workspace_dir: Path) -> Path:
    """Update one user-scope server, keeping settings outside the editor intact."""
    path = user_config_dir() / "mcp.json"
    with file_lock(_config_lock_path(path)):
        doc, servers = _read_user_mcp_doc(path)
        existing = servers.get(name)
        entry = dict(existing) if isinstance(existing, dict) else {}
        same_target = isinstance(existing, dict) and _same_legacy_target(existing, settings)
        public_fields = {"command", "args", "cwd", "url", "public_env", "managed_secrets", "header_names", "env_names"}
        changed_fields = public_fields | (settings.model_fields_set - {"enabled", "transport"})
        for field in changed_fields | {"disabled"}:
            entry.pop(field, None)
        if settings.managed_secrets or not same_target:
            entry.pop("env", None)
            entry.pop("headers", None)
        entry.update(settings.model_dump(mode="json", include=changed_fields, exclude_defaults=True))
        if not settings.enabled:
            entry["disabled"] = True
        servers[name] = entry
        _write_mcp_doc(path, doc)
    return path


def delete_mcp_server_config(name: str, *, workspace_dir: Path) -> Path:
    """Remove one user-scope server, leaving any workspace definition intact."""
    path = user_config_dir() / "mcp.json"
    with file_lock(_config_lock_path(path)):
        doc, servers = _read_user_mcp_doc(path)
        if name not in servers:
            raise KeyError(f"MCP server {name!r} is not configured in user mcp.json.")
        del servers[name]
        _write_mcp_doc(path, doc)
    return path


def servers_fingerprint(
    servers: Sequence[MCPServerConfig], *, untrusted_project_file: bool, credential_revision: int = 0
) -> str:
    """Compute a full config fingerprint across all configured MCP servers + trust flag."""
    parts = [f"untrusted={int(untrusted_project_file)}", f"credentials={credential_revision}"]
    for cfg in sorted(servers, key=lambda c: c.name):
        parts.append(f"{cfg.name}:{cfg.config_fingerprint()}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
