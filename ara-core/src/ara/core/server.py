"""Minimal Starlette AG-UI 1.0 HTTP SSE server exposing `AraRuntime` (`ara serve`).

Any AG-UI 1.0 client — including `ara tui --url http://127.0.0.1:8000/ag-ui` or
a future React/T3-style web UI — can connect over HTTP SSE, execute core plugin
commands, hot-reload plugins, and render A2UI surfaces and status chips.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from ag_ui.core import BaseEvent, CustomEvent, InputContent, ResumeEntry, RunAgentInput
from ag_ui.encoder import EventEncoder
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, field_validator
from pydantic_core import to_json
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp

from ara.client_perf import ClientPerfBatch, canonical_run_id
from ara.core.session import (
    JOURNAL_GAP_EVENT_NAME,
    NOTICE_EVENT_NAME,
    WAKEUP_EVENT_NAME,
    AraRuntime,
    JournalRecord,
)
from ara.core.canvas_routes import build_canvas_co_drive_routes
from ara.core.sessions import _validate_session_id
from ara.perf import read_process_memory
from ara.perf_summary import PerfQuery, PerfReport, ProcessMemory, from_sample, summarize
from ara.telemetry import (
    OTelASGIMiddleware,
    client_perf_enabled,
    configure_telemetry,
    emit_client_turn_span,
    flush_telemetry,
    log_event,
    otel_active,
    reset_thread_id_context,
    set_thread_id_context,
    shutdown_telemetry,
    telemetry_status,
)


logger = logging.getLogger(__name__)
_CLIENT_PERF_MAX_BYTES = 16_384


class CommandRequest(BaseModel):
    command: str
    thread_id: str | None = Field(default=None, alias="threadId")

    model_config = {"populate_by_name": True}


class A2UIActionRequest(BaseModel):
    """Canonical A2UI v1.0 renderer-to-agent `action` envelope for direct plugin dispatch."""

    version: Literal["1.0"] = "1.0"
    action: dict[str, Any]
    thread_id: str | None = Field(default=None, alias="threadId")

    model_config = {"populate_by_name": True}


class ModelSwitchRequest(BaseModel):
    model: str


class ReasoningEffortRequest(BaseModel):
    effort: str | None = None


class PermissionModeRequest(BaseModel):
    mode: Literal["auto", "full", "read-only"]


class AskUserAnswerRequest(BaseModel):
    answers: dict[str, list[str]] = Field(default_factory=dict)
    custom_answers: dict[str, str] = Field(default_factory=dict)
    cancelled: bool = False


class CreateSessionRequest(BaseModel):
    agent: str | None = None
    session_id: str | None = Field(default=None, alias="sessionId")
    title: str | None = None

    model_config = {"populate_by_name": True}


class ForkSessionRequest(BaseModel):
    session_id: str | None = None
    title: str | None = None
    turn_index: int | None = None


class SessionMetaPatchRequest(BaseModel):
    title: str | None = None
    pinned: bool | None = None
    archived: bool | None = None
    # Thread lifecycle. `snoozed_until: null` (sent explicitly) wakes a snoozed thread.
    settled: bool | None = None
    snoozed_until: AwareDatetime | None = None
    visited: bool = False
    unread: bool = False


class StartThreadRunRequest(BaseModel):
    agent: str | None = None
    run_id: str | None = Field(default=None, alias="runId")
    prompt: str | None = None
    content: list[InputContent] | None = None
    message_id: str | None = Field(default=None, alias="messageId")
    model: str | None = None
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")
    permission_mode: Literal["auto", "full", "read-only"] | None = Field(
        default=None, alias="permissionMode"
    )
    queue_mode: Literal["steer", "followUp"] | None = Field(default=None, alias="queueMode")
    resume: list[ResumeEntry] | None = None
    a2ui_action: dict[str, Any] | None = Field(default=None, alias="a2uiAction")

    model_config = {"populate_by_name": True}

    @field_validator("run_id")
    @classmethod
    def validate_run_id(cls, value: str | None) -> str | None:
        return canonical_run_id(value) if value is not None else None


class QueueCreateRequest(BaseModel):
    text: str = ""
    kind: Literal["steer", "followUp"] = "followUp"
    attachments: list[str] = Field(default_factory=list)
    content: list[InputContent] | None = None


class QueuePatchRequest(BaseModel):
    text: str | None = None
    kind: Literal["steer", "followUp"] | None = None


class CompactThreadRequest(BaseModel):
    focus: str | None = None


class CreateWorktreeRequest(BaseModel):
    branch: str | None = None


class AddProjectRequest(BaseModel):
    path: str | None = None
    name: str | None = None
    mode: Literal["code", "chat"] = "code"
    agent: str = "ara"
    create_dir: bool = False
    git_init: bool = False


class PatchProjectRequest(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = None
    agent: str | None = None
    color: str | None = None


class TogglePluginRequest(BaseModel):
    enabled: bool
    scope: Literal["user", "workspace"] = "user"


class ToggleMcpServerRequest(BaseModel):
    enabled: bool
    scope: Literal["user", "workspace"] | None = None


class TrustWorkspaceRequest(BaseModel):
    scope: Literal["workspace", "mcp"] = "workspace"


class SurfacePromoteRequest(BaseModel):
    expected_layout_rev: int | None = Field(default=None, alias="expectedLayoutRev")
    size: Literal["compact", "normal", "wide"] | None = None
    page_id: str | None = Field(default=None, alias="pageId")
    page_title: str | None = Field(default=None, alias="pageTitle")

    model_config = {"populate_by_name": True}


class SurfaceArrangeRequest(BaseModel):
    expected_layout_rev: int | None = Field(default=None, alias="expectedLayoutRev")
    order: list[str] | None = None
    sizes: dict[str, Literal["compact", "normal", "wide"]] | None = None
    page_id: str | None = Field(default=None, alias="pageId")
    move_tiles: dict[str, str] | None = Field(default=None, alias="moveTiles")

    model_config = {"populate_by_name": True}


class SurfaceRestoreRequest(BaseModel):
    undo_token: str = Field(alias="undoToken")

    model_config = {"populate_by_name": True}


class CreateCanvasPageRequest(BaseModel):
    title: str
    page_id: str | None = Field(default=None, alias="pageId")
    after_page_id: str | None = Field(default=None, alias="afterPageId")

    model_config = {"populate_by_name": True}


class RenameCanvasPageRequest(BaseModel):
    title: str

    model_config = {"populate_by_name": True}


class ReorderCanvasPagesRequest(BaseModel):
    page_order: list[str] = Field(alias="pageOrder")
    expected_layout_rev: int | None = Field(default=None, alias="expectedLayoutRev")

    model_config = {"populate_by_name": True}


class MoveTileToPageRequest(BaseModel):
    target_page_id: str = Field(alias="targetPageId")
    target_page_title: str | None = Field(default=None, alias="targetPageTitle")

    model_config = {"populate_by_name": True}


class ApplyCanvasTemplateRequest(BaseModel):
    name: str
    data: dict[str, Any] | None = None
    mode: Literal["replace", "append", "new_page"] | None = None
    tile_ids: list[str] | None = Field(default=None, alias="tileIds")
    page_id: str | None = Field(default=None, alias="pageId")
    page_title: str | None = Field(default=None, alias="pageTitle")

    model_config = {"populate_by_name": True}


class SaveCanvasTemplateRequest(BaseModel):
    name: str
    title: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    scope: Literal["workspace", "user"] = "workspace"
    tile_ids: list[str] | None = Field(default=None, alias="tileIds")
    page_id: str | None = Field(default=None, alias="pageId")
    include_data: bool = Field(default=True, alias="includeData")
    default_mode: Literal["replace", "append", "new_page"] = Field(default="replace", alias="defaultMode")
    prompt_hint: str | None = Field(default=None, alias="promptHint")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")
    overwrite: bool = False

    model_config = {"populate_by_name": True}


class SurfaceActionRequest(BaseModel):
    instance_id: str | None = Field(default=None, alias="instanceId")
    surface_id: str | None = Field(default=None, alias="surfaceId")
    action_id: str | None = Field(default=None, alias="actionId")
    source_component_id: str | None = Field(default=None, alias="sourceComponentId")
    label: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    data_model: dict[str, Any] | None = Field(default=None, alias="dataModel")
    action: dict[str, Any] | None = None
    confirmed: bool = False
    start_run: bool = Field(default=True, alias="startRun")
    model: str | None = None
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")
    permission_mode: Literal["auto", "full", "read-only"] | None = Field(default=None, alias="permissionMode")

    model_config = {"populate_by_name": True}


def _require_json_content_type(request: Request) -> JSONResponse | None:
    ct = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ct != "application/json":
        return JSONResponse(
            {"detail": "Content-Type must be application/json."},
            status_code=415,
        )
    return None


def _validate_thread_id_param(request: Request) -> tuple[str | None, JSONResponse | None]:
    raw_id = request.path_params.get("thread_id", "")
    try:
        return _validate_session_id(raw_id), None
    except ValueError as exc:
        return None, JSONResponse({"detail": str(exc)}, status_code=400)


def _is_loopback_host(host: str) -> bool:
    cleaned = host.strip().rstrip(".").lower()
    if cleaned in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _resolve_git_metadata(workspace_dir: Path) -> tuple[str, str | None]:
    """Resolve `(workspace_name, git_branch)` without spawning a subprocess.

    Inside a linked Git worktree (e.g. `.git` pointing at `.../<repo>/.git/worktrees/<id>`),
    uses the underlying repository directory name rather than an opaque worktree hash.
    """
    current = workspace_dir.resolve()
    workspace_name = current.name or "ara"
    for candidate in (current, *current.parents):
        dot_git = candidate / ".git"
        git_dir: Path | None = None
        if dot_git.is_dir():
            git_dir = dot_git
            workspace_name = candidate.name or workspace_name
        elif dot_git.is_file():
            try:
                raw_ptr = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return workspace_name, None
            if raw_ptr.lower().startswith("gitdir:"):
                target = raw_ptr.split(":", 1)[1].strip()
                resolved = Path(target)
                git_dir = resolved if resolved.is_absolute() else (candidate / resolved).resolve()
                # Linked worktrees live at `<repo>/.git/worktrees/<name>` -> recover `<repo>`.
                commondir_file = git_dir / "commondir"
                if commondir_file.is_file():
                    try:
                        rel_common = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                        common_git = (git_dir / rel_common).resolve()
                        if common_git.name == ".git" and common_git.parent.name:
                            workspace_name = common_git.parent.name
                    except OSError:
                        pass
                elif git_dir.parent.name == "worktrees" and git_dir.parent.parent.name == ".git":
                    workspace_name = git_dir.parent.parent.parent.name or workspace_name
        if git_dir is None:
            continue
        head_file = git_dir / "HEAD"
        if not head_file.is_file():
            return workspace_name, None
        try:
            head_text = head_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return workspace_name, None
        if head_text.startswith("ref:"):
            ref = head_text.split(":", 1)[1].strip()
            return workspace_name, ref.removeprefix("refs/heads/") or ref
        return workspace_name, (head_text[:7] if head_text else None)
    return workspace_name, None


def _resolve_web_dir(explicit: Path | None = None) -> Path | None:
    """Locate a built `ara-web` static bundle (`index.html`), if present."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit.expanduser().resolve())
    else:
        resolved = Path(__file__).resolve()
        if len(resolved.parents) > 4:
            candidates.append(resolved.parents[4] / "ara-web" / "dist")
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


class _ImmutableStaticFiles(StaticFiles):
    """StaticFiles mount setting immutable caching on Vite content-hashed `/assets/*`."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _is_public_web_shell_path(path: str) -> bool:
    """Static UI shell paths served before the browser submits a Bearer token."""
    return (
        path
        in (
            "/",
            "/index.html",
            "/favicon.ico",
            "/favicon.svg",
            "/apple-touch-icon.png",
            "/manifest.webmanifest",
            "/sw.js",
        )
        or path.startswith("/assets/")
        or path.startswith("/icons/")
    )


class _BearerAuthMiddleware:
    """Pure ASGI Bearer token guard (SSE-safe, byte-level constant-time comparison, RFC 7235)."""

    def __init__(
        self,
        app: Any,
        *,
        token: str,
        allow_cors_preflight: bool = False,
        allow_public_web_shell: bool = False,
    ) -> None:
        self._app = app
        self._expected_bytes = token.encode("utf-8")
        self._allow_preflight = allow_cors_preflight
        self._allow_public_web_shell = allow_public_web_shell

    def _is_authorized(self, raw_header: bytes) -> bool:
        parts = raw_header.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != b"bearer":
            return False
        return secrets.compare_digest(parts[1].strip(), self._expected_bytes)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            method = str(scope.get("method") or "").upper()
            path = str(scope.get("path") or "")
            is_public_static = (
                self._allow_public_web_shell
                and method in ("GET", "HEAD")
                and _is_public_web_shell_path(path)
            )
            if not is_public_static and not (self._allow_preflight and method == "OPTIONS"):
                raw_auth = b""
                for key, value in scope.get("headers") or ():
                    if isinstance(key, bytes) and key.lower() == b"authorization":
                        raw_auth = value if isinstance(value, bytes) else b""
                        break
                if not self._is_authorized(raw_auth):
                    resp = JSONResponse(
                        {"detail": "Unauthorized"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                    await resp(scope, receive, send)
                    return
        await self._app(scope, receive, send)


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
    workspace_name, _git_branch = _resolve_git_metadata(workspace_dir)
    allow_extensions = getattr(runtime, "_allow_extensions", True)
    registry = runtime.plugins
    trust_override = getattr(registry, "_trust_override", None)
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
        for builtin in getattr(registry, "_builtins", ()):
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
        explicit_dirs = getattr(registry, "_explicit_plugin_dirs", ())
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

        if getattr(registry, "_load_entry_points", True):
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
    if allow_extensions and getattr(registry, "_load_entry_points", True):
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


def _agent_choices(workspace: Path | None) -> JSONResponse:
    import yaml
    from pydantic_ai.exceptions import UserError

    from ara._shims.main._spec import _spec_is_hard_read_only, load_agent_spec
    from ara.packages import discover_agent_specs

    choices = []
    for entry in discover_agent_specs(workspace).values():
        try:
            spec = load_agent_spec(entry.path)
        except (ValueError, OSError, yaml.YAMLError, UserError):
            continue
        choices.append({
            "name": entry.name, "description": spec.description or "",
            "source": entry.source, "readOnly": _spec_is_hard_read_only(spec),
        })
    return JSONResponse({"agents": choices})


def create_agui_app(
    runtime: AraRuntime,
    *,
    auth_token: str | None = None,
    cors_origins: Sequence[str] | None = None,
    events_keepalive_seconds: float = 15.0,
    web_dir: Path | None = None,
    serve_web: bool = True,
    hub: Any | None = None,
    child_worker: bool = False,
) -> Any:
    """Create a Starlette ASGI app serving `runtime` with optional Bearer auth, CORS, Hub, and OTel."""
    from ara.core.assets import WebAssetIndex
    from ara.core.context_store import context_response, resolve_context_location
    from ara.core.sessions import SessionStore
    from ara.packages import discover_agent_specs

    shutdown_event = asyncio.Event()
    asset_index = WebAssetIndex(
        runtime.workspace_dir,
        allow_extensions=getattr(runtime, "_allow_extensions", True),
        load_packages=getattr(runtime.plugins, "_load_entry_points", True),
    )

    def _refresh_assets(_result: Any = None) -> None:
        asset_index.refresh()

    runtime.add_reload_listener(_refresh_assets)

    async def health(_request: Request) -> JSONResponse:
        workspace_name, git_branch = (
            _resolve_git_metadata(runtime.workspace_dir) if runtime.project_mode == "code"
            else ("Chats" if runtime.is_chats_worker else runtime.workspace_dir.name, None)
        )
        untrusted_ws, untrusted_items = runtime.untrusted_workspace_items()
        from ara.settings import get_settings

        web_cfg = get_settings().web
        payload: dict[str, Any] = {
            "status": "ok",
            "runtimeId": runtime._runtime_id,
            "projectMode": runtime.project_mode,
            "isScratch": runtime.is_chats_worker,
            "workerStatus": "in-process" if hub else "running",
            "threadId": runtime.thread_id,
            "model": runtime.model_label,
            "modelDisplayName": runtime.model_display_name,
            "reasoningEffort": runtime.reasoning_effort,
            "contextWindow": runtime.context_window,
            "permissionMode": runtime.permission_mode,
            "activeThreads": runtime.active_thread_ids,
            "threadStatuses": runtime.thread_statuses(),
            "threadRunStartedAt": runtime.thread_run_started_at(),
            "lastSeq": runtime.last_seq,
            "workspaceName": workspace_name,
            "workspaceDir": str(runtime.workspace_dir),
            "agentName": runtime.agent_name,
            "gitBranch": git_branch,
            "plugins": [p.model_dump(mode="json") for p in runtime.describe_plugins()],
            "pluginErrors": [e.model_dump(mode="json") for e in runtime.describe_plugin_errors()],
            "untrustedWorkspace": untrusted_ws,
            "untrustedItems": untrusted_items,
            "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
            "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            "hubEnabled": hub is not None,
            "multimodalInput": True,
            "webLayout": web_cfg.layout,
            "defaultCanvas": web_cfg.default_canvas,
            "followAgent": web_cfg.follow_agent,
            "copilotDock": web_cfg.copilot_dock,
        }
        if client_perf_enabled():
            payload["clientPerfVersion"] = 1
            if otel_active():
                payload["turnTraceContext"] = True
        if hub is not None:
            payload["primaryProjectId"] = hub.primary_id
            payload["projects"] = hub.list_projects()
        return JSONResponse(payload)

    async def agents_endpoint(request: Request) -> JSONResponse:
        path = request.query_params.get("path")
        workspace = None if runtime.is_chats_worker else runtime.workspace_dir
        if path and hub is not None:
            candidate = Path(path).expanduser().resolve()
            workspace = candidate if candidate.is_dir() else None
        return await asyncio.to_thread(_agent_choices, workspace)

    async def context_endpoint(request: Request) -> Response:
        return await context_response(
            request, request.path_params.get("context_path", ""), runtime.context_location,
        )

    active_requests = 0

    async def drain_endpoint(_request: Request) -> JSONResponse:
        reasons = runtime.quiescence_reasons()
        if active_requests:
            reasons.append("HTTP requests")
        if reasons:
            return JSONResponse({"drained": False, "reasons": reasons}, status_code=409)
        runtime._draining = True
        shutdown_event.set()
        return JSONResponse({"drained": True, "runtimeId": runtime._runtime_id})

    async def reconcile(thread_id: str) -> JSONResponse | None:
        try:
            await runtime.ensure_thread_reconciled(thread_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return None

    async def client_perf(request: Request) -> Response:
        if not client_perf_enabled():
            return Response(status_code=404)
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if "content-encoding" in request.headers or media_type != "application/json":
            return Response(status_code=415)
        try:
            content_length = int(request.headers.get("content-length", "0"))
        except ValueError:
            return Response(status_code=400)
        if content_length > _CLIENT_PERF_MAX_BYTES:
            return Response(status_code=413)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > _CLIENT_PERF_MAX_BYTES:
                return Response(status_code=413)
            raw.extend(chunk)
        try:
            batch = ClientPerfBatch.model_validate_json(raw)
        except ValidationError:
            return JSONResponse({"error": "invalid_client_perf"}, status_code=422)
        for sample in batch.samples:
            if runtime.verify_and_consume_client_run(sample.run_id, sample.thread_id, sample.trace_id):
                token = set_thread_id_context(sample.thread_id)
                try:
                    log_event(
                        logger, logging.INFO, "Browser turn finished",
                        event="client.perf", interface="web", run_id=sample.run_id,
                        browser_span_id=sample.browser_span_id, perf_schema_version=1,
                        **sample.numeric_fields(),
                    )
                    emit_client_turn_span(sample)
                finally:
                    reset_thread_id_context(token)
        return Response(status_code=204)

    async def debug_perf(request: Request) -> JSONResponse:
        try:
            query = PerfQuery.model_validate(dict(request.query_params)).for_runtime()
        except ValidationError:
            return JSONResponse({"detail": "Invalid performance query"}, status_code=422)

        snapshot = runtime.perf.snapshot()
        recent = runtime.perf.recent(256)
        rss, peak = read_process_memory()
        memory = ProcessMemory(
            rss_mb=rss / (1024 ** 2) if rss is not None else None,
            peak_rss_mb=peak / (1024 ** 2) if peak is not None else None,
        )
        status = telemetry_status()
        summary = summarize(
            (from_sample(sample, service=status["service_name"]) for sample in recent),
            hub.recent_spawns() if hub is not None else (),
            query=query, viewer_url=status["viewer_url"],
        )
        workers = None if hub is None else await hub.worker_perf(
            query, primary_turns=summary.turns, primary_active_turns=snapshot.active_turns,
        )
        report = PerfReport(
            source="runtime", generated_at=datetime.now(UTC), query=query, summary=summary,
            snapshot=snapshot, memory=memory, workers=workers,
        )
        return JSONResponse(report.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    async def list_sessions_endpoint(request: Request) -> JSONResponse:
        all_ws = request.query_params.get("all", "").lower() in ("1", "true", "yes")
        query = request.query_params.get("query") or None
        raw_arch = request.query_params.get("include_archived", "true").lower()
        include_archived = raw_arch not in ("0", "false", "no")
        raw_limit = request.query_params.get("limit")
        try:
            limit = max(1, min(int(raw_limit), 200)) if raw_limit else 50
        except ValueError:
            limit = 50
        sessions = runtime.list_sessions(
            all_workspaces=all_ws,
            query=query,
            include_archived=include_archived,
            limit=limit,
        )
        return JSONResponse(
            {"sessions": [s.model_dump(mode="json") for s in sessions]}
        )

    async def create_session_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        session_id: str | None = None
        title: str | None = None
        agent: str | None = None
        if raw.strip():
            try:
                req = CreateSessionRequest.model_validate_json(raw)
                session_id = req.session_id
                title = req.title
                agent = req.agent
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            summary = await runtime.create_session_async(session_id, title=title, agent=agent)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse({"summary": summary.model_dump(mode="json")}, status_code=201)

    async def get_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        if error := await reconcile(session_id):
            return error
        try:
            summary, snapshot = runtime.get_session(session_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "summary": summary.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
                "surfaces": runtime.get_surface_state(summary.session_id).to_client_projection(),
                "status": runtime.thread_status(summary.session_id),
                "queue": [q.model_dump(mode="json") for q in runtime.list_queue(summary.session_id)],
                "model": summary.model or runtime.model_label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": (
                    summary.reasoning_effort
                    if summary.reasoning_effort is not None
                    else runtime.reasoning_effort
                ),
                "contextWindow": runtime.context_window,
            }
        )

    async def patch_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        raw = await request.body()
        try:
            req = SessionMetaPatchRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            runtime.owned_session(session_id)
            summary = runtime.update_session(
                session_id,
                title=req.title,
                pinned=req.pinned,
                archived=req.archived,
                settled=req.settled,
                snoozed_until=req.snoozed_until,
                clear_snooze="snoozed_until" in req.model_fields_set and req.snoozed_until is None,
                visited=req.visited,
                unread=req.unread,
                exact=True,
            )
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse({"summary": summary.model_dump(mode="json")})

    async def fork_session_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        source_session_id: str | None = None
        title: str | None = None
        turn_index: int | None = None
        if raw.strip():
            try:
                req = ForkSessionRequest.model_validate_json(raw)
                source_session_id = req.session_id
                title = req.title
                turn_index = req.turn_index
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            if error := await reconcile(source_session_id or runtime.thread_id):
                return error
            # Stateless HTTP forks NEVER mutate server-wide `_thread_id` / `message_history`.
            summary, snapshot = runtime.fork_session(
                source_session_id=source_session_id,
                title=title,
                turn_index=turn_index,
                mutate_runtime=False,
            )
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except RuntimeError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except ValueError as exc:
            status = 409 if "ambiguous" in str(exc).lower() else 400
            return JSONResponse({"detail": str(exc)}, status_code=status)
        return JSONResponse(
            {
                "summary": summary.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
                "surfaces": runtime.get_surface_state(summary.session_id).to_client_projection(),
                "model": runtime.model_label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
            }
        )

    async def delete_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        try:
            deleted = await runtime.delete_session_async(session_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        if not deleted:
            return JSONResponse({"detail": f"Session not found: {session_id}"}, status_code=404)
        return JSONResponse({"deleted": True, "sessionId": session_id})

    async def resume_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        if error := await reconcile(session_id):
            return error
        try:
            summary, snapshot = runtime.resume_session(session_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "summary": summary.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
                "surfaces": runtime.get_surface_state(summary.session_id).to_client_projection(),
                "model": runtime.model_label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
            }
        )

    async def answer_ask_user_endpoint(request: Request) -> JSONResponse:
        request_id = request.path_params["request_id"]
        raw = await request.body()
        try:
            req = AskUserAnswerRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        resolved = runtime.answer_ask_user(
            request_id,
            req.answers,
            req.custom_answers,
            cancelled=req.cancelled,
        )
        if not resolved:
            return JSONResponse(
                {"detail": f"No pending question for request_id: {request_id}"},
                status_code=404,
            )
        return JSONResponse({"ok": True, "requestId": request_id})

    async def background_events_endpoint(request: Request) -> Response:
        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)
        want_thread = (request.query_params.get("thread_id") or "").strip() or None
        queue: asyncio.Queue[BaseEvent] = asyncio.Queue(maxsize=256)

        def _enqueue(ev: BaseEvent) -> None:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(ev)
            except asyncio.QueueFull:
                pass

        def _push_event(ev: BaseEvent) -> None:
            if want_thread and isinstance(ev, CustomEvent) and isinstance(ev.value, dict):
                ev_tid = ev.value.get("threadId") or ev.value.get("thread_id")
                if isinstance(ev_tid, str) and ev_tid and ev_tid != want_thread:
                    return
            _enqueue(ev)

        def _push_wakeup(prompt: str, target_thread_id: str | None = None) -> bool:
            # Scope wakeups to the subscribed conversation thread when specified.
            if want_thread and target_thread_id and target_thread_id != want_thread:
                return False
            _enqueue(
                CustomEvent(
                    name=WAKEUP_EVENT_NAME,
                    value={"prompt": prompt, "thread_id": target_thread_id},
                )
            )
            return True

        async def _sse() -> AsyncIterator[str]:
            runtime.add_event_listener(_push_event)
            runtime.add_wakeup_listener(_push_wakeup)
            try:
                yield ": connected\n\n"
                while not shutdown_event.is_set():
                    if await request.is_disconnected():
                        break
                    get_task = asyncio.create_task(queue.get())
                    stop_task = asyncio.create_task(shutdown_event.wait())
                    try:
                        done, pending = await asyncio.wait(
                            {get_task, stop_task},
                            timeout=events_keepalive_seconds,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for p in pending:
                            p.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                    except asyncio.CancelledError:
                        get_task.cancel()
                        stop_task.cancel()
                        await asyncio.gather(get_task, stop_task, return_exceptions=True)
                        raise

                    if stop_task in done or shutdown_event.is_set():
                        break
                    if get_task in done:
                        yield encoder.encode(get_task.result())
                    else:
                        yield ": keepalive\n\n"
            finally:
                runtime.remove_event_listener(_push_event)
                runtime.remove_wakeup_listener(_push_wakeup)

        return StreamingResponse(
            _sse(),
            media_type=encoder.get_content_type(),
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def list_models_endpoint(_request: Request) -> JSONResponse:
        models = await runtime.discover_models()
        return JSONResponse(
            {
                "active": runtime.model_label,
                "activeDisplayName": runtime.model_display_name,
                "models": [m.model_dump(mode="json") for m in models],
            }
        )

    async def switch_model_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        try:
            req = ModelSwitchRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            label = runtime.set_model(req.model)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "model": label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
            }
        )

    async def set_reasoning_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        try:
            req = ReasoningEffortRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            effort = runtime.set_reasoning_effort(req.effort)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse({"reasoningEffort": effort})

    async def set_permission_mode_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        try:
            req = PermissionModeRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        runtime.set_permission_mode(req.mode)
        return JSONResponse({"permissionMode": runtime.permission_mode})

    async def list_files_endpoint(request: Request) -> JSONResponse:
        query = request.query_params.get("q") or request.query_params.get("query") or None
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 200
        except ValueError:
            limit = 200
        thread_id = request.query_params.get("threadId")
        try:
            if thread_id is not None:
                runtime.owned_session(thread_id)
            files = runtime.list_workspace_files(query=query, limit=limit, thread_id=thread_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse({"files": files})

    async def agui_run(request: Request) -> Response:
        raw = await request.body()
        try:
            run_input = RunAgentInput.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        try:
            runtime.owned_session(run_input.thread_id)
            ara_props = run_input.forwarded_props.get("ara") if isinstance(run_input.forwarded_props, dict) else None
            if isinstance(ara_props, dict) and "agent" in ara_props:
                agent = ara_props["agent"]
                if not isinstance(agent, str):
                    raise ValueError("Agent must be a name.")
                runtime._resolve_thread_profile(run_input.thread_id, requested_agent=agent)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)

        async def _sse() -> AsyncIterator[str]:
            stream = runtime.stream_run(run_input=run_input)
            try:
                async for ev in stream:
                    yield encoder.encode(ev)
            finally:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()

        return StreamingResponse(_sse(), media_type=encoder.get_content_type())

    async def run_command(request: Request) -> Response:
        raw = await request.body()
        try:
            cmd_req = CommandRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)

        async def _sse() -> AsyncIterator[str]:
            stream = runtime.execute_command(cmd_req.command, thread_id=cmd_req.thread_id)
            try:
                async for ev in stream:
                    yield encoder.encode(ev)
            finally:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()

        cmd_name, _ = runtime.resolve_command(cmd_req.command)
        if not cmd_name:
            return JSONResponse({"detail": "Empty command"}, status_code=400)
        if cmd_name not in runtime.commands():
            return JSONResponse({"detail": f"Unknown command: {cmd_name}"}, status_code=404)

        return StreamingResponse(_sse(), media_type=encoder.get_content_type())

    async def a2ui_action_endpoint(request: Request) -> Response:
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return JSONResponse({"detail": "Content-Type must be application/json"}, status_code=415)
        raw = await request.body()
        from a2ui.core.schema.v1_0 import A2uiRendererAction

        try:
            action_req = A2UIActionRequest.model_validate_json(raw)
            renderer_action = A2uiRendererAction.model_validate(action_req.action)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        surface_id = renderer_action.surface_id
        action_name = renderer_action.name

        if ":" not in surface_id:
            return JSONResponse(
                {"detail": "Only plugin-owned '<plugin>:<local>' surfaces support direct actions."},
                status_code=400,
            )

        await runtime.start()
        try:
            runtime.verify_action(
                surface_id,
                action_name,
                source_component_id=renderer_action.source_component_id,
                thread_id=action_req.thread_id,
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)

        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)

        async def _sse() -> AsyncIterator[str]:
            stream = runtime.dispatch_action(
                surface_id,
                action_name,
                source_component_id=renderer_action.source_component_id,
                timestamp=renderer_action.timestamp,
                context=dict(renderer_action.context or {}),
                user_message=renderer_action.user_message,
                thread_id=action_req.thread_id,
            )
            try:
                async for ev in stream:
                    yield encoder.encode(ev)
            finally:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()

        return StreamingResponse(_sse(), media_type=encoder.get_content_type())

    async def customizations_endpoint(_request: Request) -> JSONResponse:
        return JSONResponse(
            asset_index.manifest(),
            headers={"Cache-Control": "no-store"},
        )

    async def ext_asset_endpoint(request: Request) -> Response:
        asset_id = request.path_params["asset_id"]
        asset = asset_index.get_asset(asset_id)
        if asset is None:
            return JSONResponse({"detail": f"Asset not found: {asset_id}"}, status_code=404)
        return Response(
            content=asset.content,
            media_type=asset.media_type,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def reload_plugins(_request: Request) -> JSONResponse:
        result = await runtime.request_reload()
        return JSONResponse(
            {
                **result.model_dump(mode="json"),
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                "extensions": _describe_extensions_snapshot(runtime),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def get_extensions_endpoint(_request: Request) -> JSONResponse:
        return JSONResponse(
            _describe_extensions_snapshot(runtime),
            headers={"Cache-Control": "no-store"},
        )

    async def patch_plugin_endpoint(request: Request) -> JSONResponse:
        if (err_resp := _require_json_content_type(request)) is not None:
            return err_resp
        try:
            name = _validate_extension_name(request.path_params["name"])
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        if name == "ara":
            return JSONResponse(
                {"detail": "The core 'ara' extension cannot be disabled."}, status_code=400
            )
        raw = await request.body()
        try:
            req = TogglePluginRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        from ara.plugin_config import set_plugin_enabled
        from ara.trust import is_workspace_trusted

        if req.scope == "workspace" and not is_workspace_trusted(runtime.workspace_dir):
            return JSONResponse(
                {
                    "detail": (
                        "Workspace is not trusted yet; trust the workspace before writing "
                        "project-scoped plugin settings in `.ara.toml`, or use global scope."
                    )
                },
                status_code=400,
            )
        try:
            _path, warning = set_plugin_enabled(
                name,
                req.enabled,
                project_dir=runtime.workspace_dir,
                workspace_scope=(req.scope == "workspace"),
            )
        except (OSError, ValueError) as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        result = await runtime.request_reload()
        return JSONResponse(
            {
                "ok": True,
                "warning": warning,
                "reload": result.model_dump(mode="json"),
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                "extensions": _describe_extensions_snapshot(runtime),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def patch_mcp_server_endpoint(request: Request) -> JSONResponse:
        if (err_resp := _require_json_content_type(request)) is not None:
            return err_resp
        try:
            name = _validate_extension_name(request.path_params["name"])
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        raw = await request.body()
        try:
            req = ToggleMcpServerRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        from ara.core.mcp_plugin import set_mcp_server_enabled

        try:
            set_mcp_server_enabled(
                name,
                req.enabled,
                workspace_dir=runtime.workspace_dir,
                scope=req.scope,
            )
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except (OSError, ValueError) as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        result = await runtime.request_reload()
        return JSONResponse(
            {
                "ok": True,
                "reload": result.model_dump(mode="json"),
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                "extensions": _describe_extensions_snapshot(runtime),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def _mcp_connection_action(
        name: str | None, *, reconnect: bool
    ) -> JSONResponse:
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
                return JSONResponse(
                    {"detail": "MCP extension is not active."}, status_code=404
                )
            if name is not None:
                conn = mcp_state.connections.get(name)
                if conn is None:
                    return JSONResponse(
                        {"detail": f"MCP server {name!r} is not active."}, status_code=404
                    )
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
                    headers={"Cache-Control": "no-store"},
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
                headers={"Cache-Control": "no-store"},
            )
        finally:
            active_gen.release()

    async def reconnect_all_mcp_endpoint(_request: Request) -> JSONResponse:
        return await _mcp_connection_action(None, reconnect=True)

    async def connect_mcp_server_endpoint(request: Request) -> JSONResponse:
        try:
            name = _validate_extension_name(request.path_params["name"])
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return await _mcp_connection_action(name, reconnect=False)

    async def reconnect_mcp_server_endpoint(request: Request) -> JSONResponse:
        try:
            name = _validate_extension_name(request.path_params["name"])
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return await _mcp_connection_action(name, reconnect=True)

    async def get_trust_endpoint(_request: Request) -> JSONResponse:
        snap = _describe_extensions_snapshot(runtime)
        return JSONResponse(
            {
                "workspaceName": snap["workspaceName"],
                "workspaceDir": snap["workspaceDir"],
                "trusted": snap["trusted"],
                "mcpTrusted": snap["mcpTrusted"],
                "untrustedItems": snap["untrustedItems"],
            },
            headers={"Cache-Control": "no-store"},
        )

    async def post_trust_endpoint(request: Request) -> JSONResponse:
        scope: Literal["workspace", "mcp"] = "workspace"
        raw = await request.body()
        if raw.strip():
            if (err_resp := _require_json_content_type(request)) is not None:
                return err_resp
            try:
                req = TrustWorkspaceRequest.model_validate_json(raw)
                scope = req.scope
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)

        from ara.trust import trust_project_mcp, trust_workspace

        if scope == "mcp":
            trust_project_mcp(runtime.workspace_dir)
        else:
            trust_workspace(runtime.workspace_dir)

        result = await runtime.request_reload()
        return JSONResponse(
            {
                "ok": True,
                "scope": scope,
                "reload": result.model_dump(mode="json"),
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                "extensions": _describe_extensions_snapshot(runtime),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def delete_trust_endpoint(_request: Request) -> JSONResponse:
        from ara.trust import revoke_workspace_trust

        revoked = revoke_workspace_trust(runtime.workspace_dir)
        result = await runtime.request_reload()
        return JSONResponse(
            {
                "ok": True,
                "revoked": revoked,
                "reload": result.model_dump(mode="json"),
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
                "extensions": _describe_extensions_snapshot(runtime),
            },
            headers={"Cache-Control": "no-store"},
        )

    # ── Server-owned thread runs, ordered journal replay, queue, compact & export ──

    def _encode_journal_sse(rec: JournalRecord) -> str:
        raw_json = to_json(rec.event).decode("utf-8")
        return f"id: {rec.seq}\ndata: {raw_json}\n\n"

    async def _stream_journal(request: Request, *, thread_id: str | None) -> Response:
        raw_after = request.query_params.get("after") or request.headers.get("last-event-id") or "0"
        try:
            after_seq = max(0, int(raw_after))
        except ValueError:
            after_seq = 0

        async def _sse() -> AsyncIterator[str]:
            sub = runtime.add_journal_subscriber(thread_id)
            _, sub_q = sub
            try:
                yield ": connected\n\n"
                # A cursor ahead of this process's journal means the server restarted.
                requested_runtime = request.query_params.get("runtimeId")
                restarted = after_seq > runtime.last_seq or bool(
                    requested_runtime and requested_runtime != runtime._runtime_id
                )
                missed, has_gap = runtime.journal_since(after_seq=0 if restarted else after_seq, thread_id=thread_id)
                if has_gap or restarted:
                    gap_payload = to_json(
                        {
                            "type": "CUSTOM",
                            "name": JOURNAL_GAP_EVENT_NAME,
                            "value": {
                                "requestedAfter": after_seq,
                                "lastSeq": runtime.last_seq,
                                "threadId": thread_id,
                                "restarted": restarted,
                                "runtimeId": runtime._runtime_id,
                            },
                        }
                    ).decode("utf-8")
                    yield f"data: {gap_payload}\n\n"
                last_sent = 0 if restarted else after_seq
                for rec in missed:
                    if rec.seq > last_sent:
                        yield _encode_journal_sse(rec)
                        last_sent = rec.seq

                while not shutdown_event.is_set():
                    if await request.is_disconnected():
                        break
                    get_task = asyncio.create_task(sub_q.get())
                    stop_task = asyncio.create_task(shutdown_event.wait())
                    try:
                        done, pending = await asyncio.wait(
                            {get_task, stop_task},
                            timeout=events_keepalive_seconds,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for p in pending:
                            p.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                    except asyncio.CancelledError:
                        get_task.cancel()
                        stop_task.cancel()
                        await asyncio.gather(get_task, stop_task, return_exceptions=True)
                        raise

                    if stop_task in done or shutdown_event.is_set():
                        break
                    if get_task in done:
                        rec = get_task.result()
                        if rec.seq > last_sent:
                            yield _encode_journal_sse(rec)
                            last_sent = rec.seq
                    else:
                        yield ": keepalive\n\n"
            finally:
                runtime.remove_journal_subscriber(sub)

        return StreamingResponse(
            _sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def all_thread_events_endpoint(request: Request) -> Response:
        return await _stream_journal(request, thread_id=None)

    async def single_thread_events_endpoint(request: Request) -> Response:
        return await _stream_journal(request, thread_id=request.path_params["thread_id"])

    async def thread_snapshot_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        if error := await reconcile(thread_id):
            return error
        return JSONResponse(runtime.get_thread_snapshot(thread_id))

    async def start_thread_run_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        raw = await request.body()
        try:
            req = StartThreadRunRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors(include_context=False)}, status_code=422)
        if req.prompt is None and not req.content and not req.resume and not req.a2ui_action:
            return JSONResponse(
                {"detail": "Either `prompt`, `content`, `resume`, or `a2uiAction` is required."}, status_code=400
            )
        try:
            if req.agent is not None:
                runtime._resolve_thread_profile(thread_id, requested_agent=req.agent)
            info = runtime.start_thread_run(
                thread_id,
                prompt=req.prompt,
                content=req.content,
                run_id=req.run_id,
                message_id=req.message_id,
                resume=req.resume,
                a2ui_action=req.a2ui_action,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
                permission_mode=req.permission_mode,
                queue_mode=req.queue_mode,
                agent=req.agent,
            )
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except RuntimeError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(info, status_code=202)

    async def cancel_thread_run_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        run_id = request.query_params.get("runId")
        if run_id is not None and not runtime.is_active_run(thread_id, run_id):
            return JSONResponse({"cancelled": False, "threadId": thread_id})
        runtime.cancel(thread_id=thread_id)
        return JSONResponse({"cancelled": True, "threadId": thread_id})

    async def list_thread_queue_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        return JSONResponse(
            {"threadId": thread_id, "queue": [q.model_dump(mode="json") for q in runtime.list_queue(thread_id)]}
        )

    async def enqueue_thread_prompt_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        raw = await request.body()
        try:
            req = QueueCreateRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            entry = runtime.enqueue_prompt(
                thread_id,
                req.text,
                kind=req.kind,
                attachments=req.attachments,
                content=req.content,
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse({"entry": entry.model_dump(mode="json", by_alias=True)}, status_code=201)

    async def patch_thread_queue_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        entry_id = request.path_params["entry_id"]
        raw = await request.body()
        try:
            req = QueuePatchRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            updated = runtime.update_queued_prompt(
                thread_id, entry_id, text=req.text, kind=req.kind
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        if updated is None:
            return JSONResponse({"detail": f"Queue item not found: {entry_id}"}, status_code=404)
        return JSONResponse({"entry": updated.model_dump(mode="json")})

    async def delete_thread_queue_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        entry_id = request.path_params["entry_id"]
        deleted = runtime.delete_queued_prompt(thread_id, entry_id)
        if not deleted:
            return JSONResponse({"detail": f"Queue item not found: {entry_id}"}, status_code=404)
        return JSONResponse({"deleted": True, "entryId": entry_id})

    async def list_thread_turns_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        if error := await reconcile(thread_id):
            return error
        turns = runtime.list_turns(thread_id)
        return JSONResponse({"threadId": thread_id, "turns": [t.model_dump(mode="json") for t in turns]})

    async def compact_thread_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        if error := await reconcile(thread_id):
            return error
        raw = await request.body()
        focus: str | None = None
        if raw.strip():
            try:
                req = CompactThreadRequest.model_validate_json(raw)
                focus = req.focus
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            result, snapshot = await runtime.compact_thread(thread_id, focus=focus)
        except RuntimeError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "result": result.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
            }
        )

    async def export_thread_endpoint(request: Request) -> Response:
        thread_id = request.path_params["thread_id"]
        if error := await reconcile(thread_id):
            return error
        raw_fmt = (request.query_params.get("format") or "html").strip().lower()
        if raw_fmt not in ("html", "jsonl"):
            return JSONResponse({"detail": f"Unsupported export format: {raw_fmt}"}, status_code=400)
        try:
            content, media_type, filename = runtime.export_thread(
                thread_id, fmt=cast(Literal["html", "jsonl"], raw_fmt)
            )
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def create_thread_worktree_endpoint(request: Request) -> JSONResponse:
        if runtime.project_mode != "code" or runtime.is_chats_worker:
            return JSONResponse({"detail": "Git worktrees are only supported in code projects."}, status_code=400)
        thread_id = request.path_params["thread_id"]
        raw = await request.body()
        branch: str | None = None
        if raw.strip():
            try:
                req = CreateWorktreeRequest.model_validate_json(raw)
                branch = req.branch
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            info = await runtime.create_thread_worktree(thread_id, branch=branch)
        except RuntimeError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        return JSONResponse(info.model_dump(mode="json"), status_code=201)

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        await runtime.start()
        if hub is not None:
            hub.start()
        try:
            yield
        finally:
            shutdown_event.set()
            runtime.remove_reload_listener(_refresh_assets)
            if hub is not None:
                await hub.aclose()
            await runtime.aclose()
            flush_telemetry()

    async def get_thread_surfaces_endpoint(request: Request) -> JSONResponse:
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        return JSONResponse(
            runtime.get_surface_state(thread_id, create_cache=False).to_client_projection()
        )

    async def promote_thread_surface_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        instance_id = request.path_params["instance_id"]
        raw = await request.body()
        req = SurfacePromoteRequest()
        if raw.strip():
            try:
                req = SurfacePromoteRequest.model_validate_json(raw)
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit, rec = await runtime.user_promote_surface(
                thread_id,
                instance_id,
                expected_layout_rev=req.expected_layout_rev,
                size=req.size,
                page_id=req.page_id,
                page_title=req.page_title,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "instanceId": rec.instance_id,
                "commit": commit.to_wire_value() if commit is not None else None,
            }
        )

    async def arrange_thread_surfaces_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        raw = await request.body()
        try:
            req = SurfaceArrangeRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit = await runtime.user_arrange_canvas(
                thread_id,
                expected_layout_rev=req.expected_layout_rev,
                order=req.order,
                sizes=req.sizes,
                page_id=req.page_id,
                move_tiles=req.move_tiles,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse({"ok": True, "commit": commit.to_wire_value() if commit is not None else None})

    async def reset_thread_surfaces_layout_endpoint(request: Request) -> JSONResponse:
        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        from ara.core.canvas import CanvasError

        try:
            commit = await runtime.user_reset_layout(thread_id)
        except CanvasError as exc:
            return JSONResponse(exc.to_dict(), status_code=404)
        return JSONResponse({"ok": True, "commit": commit.to_wire_value()})

    async def dismiss_thread_surface_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        instance_id = request.path_params["instance_id"]
        try:
            commit, undo_token = await runtime.user_dismiss_surface(thread_id, instance_id)
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "undoToken": undo_token,
                "commit": commit.to_wire_value() if commit is not None else None,
            }
        )

    async def restore_thread_surface_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        instance_id = request.path_params["instance_id"]
        raw = await request.body()
        try:
            req = SurfaceRestoreRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit, rec = await runtime.user_restore_surface(
                thread_id,
                instance_id,
                req.undo_token,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "instanceId": rec.instance_id,
                "commit": commit.to_wire_value(),
            }
        )

    async def list_canvas_templates_endpoint(request: Request) -> JSONResponse:
        query = request.query_params.get("query") or ""
        tag = request.query_params.get("tag") or None
        summaries, errors = runtime.list_canvas_templates(query=query, tag=tag)
        return JSONResponse(
            {
                "templates": [s.model_dump(mode="json", by_alias=True) for s in summaries],
                "errors": [e.model_dump(mode="json") for e in errors],
            }
        )

    async def get_canvas_template_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        name = request.path_params["name"]
        try:
            loaded = runtime.get_canvas_template(name)
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 400
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse({"template": loaded.to_detail_dict()})

    async def delete_canvas_template_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        name = request.path_params["name"]
        raw_scope = (request.query_params.get("scope") or "workspace").strip().lower()
        if raw_scope not in ("workspace", "user"):
            return JSONResponse({"detail": "scope must be 'workspace' or 'user'."}, status_code=400)
        scope: Literal["workspace", "user"] = raw_scope  # type: ignore[assignment]
        try:
            deleted_path = runtime.delete_canvas_template(name=name, scope=scope)
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 400
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse({"ok": True, "deleted": True, "name": name, "scope": scope, "path": str(deleted_path)})

    async def apply_thread_canvas_template_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        raw = await request.body()
        try:
            req = ApplyCanvasTemplateRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit, created, loaded = await runtime.apply_canvas_template(
                thread_id,
                name=req.name,
                actor="user",
                data=req.data,
                mode=req.mode,
                tile_ids=req.tile_ids,
                page_id=req.page_id,
                page_title=req.page_title,
                reveal_hint="user",
            )
        except CanvasError as exc:
            if exc.code == "not_found":
                status = 404
            elif exc.code in ("invalid_inputs", "invalid_template_name", "invalid_tile_selection"):
                status = 400
            else:
                status = 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "templateName": loaded.spec.name,
                "tileCount": len(created),
                "commit": commit.to_wire_value(),
            }
        )

    async def save_thread_canvas_template_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        raw = await request.body()
        try:
            req = SaveCanvasTemplateRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            saved = runtime.save_canvas_template(
                thread_id,
                name=req.name,
                title=req.title,
                description=req.description,
                tags=req.tags,
                scope=req.scope,
                tile_ids=req.tile_ids,
                page_id=req.page_id,
                include_data=req.include_data,
                default_mode=req.default_mode,
                prompt_hint=req.prompt_hint,
                inputs_schema=req.inputs_schema,
                overwrite=req.overwrite,
            )
        except CanvasError as exc:
            if exc.code == "not_found":
                status = 404
            elif exc.code == "already_exists":
                status = 409
            else:
                status = 400
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(saved, status_code=201)

    async def create_thread_canvas_page_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        raw = await request.body()
        try:
            req = CreateCanvasPageRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit, page = await runtime.user_create_canvas_page(
                thread_id,
                title=req.title,
                page_id=req.page_id,
                after_page_id=req.after_page_id,
            )
        except CanvasError as exc:
            status = 409 if exc.code in ("already_exists", "page_limit_reached") else 400
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "page": {"id": page.id, "title": page.title, "order": list(page.order)},
                "commit": commit.to_wire_value(),
            },
            status_code=201,
        )

    async def rename_thread_canvas_page_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        page_id = request.path_params["page_id"]
        raw = await request.body()
        try:
            req = RenameCanvasPageRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit, page = await runtime.user_rename_canvas_page(
                thread_id,
                page_id=page_id,
                title=req.title,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 400
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "page": {"id": page.id, "title": page.title, "order": list(page.order)},
                "commit": commit.to_wire_value() if commit is not None else None,
            }
        )

    async def reorder_thread_canvas_pages_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        raw = await request.body()
        try:
            req = ReorderCanvasPagesRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit = await runtime.user_reorder_canvas_pages(
                thread_id,
                page_order=req.page_order,
                expected_layout_rev=req.expected_layout_rev,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "commit": commit.to_wire_value() if commit is not None else None,
            }
        )

    async def remove_thread_canvas_page_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        page_id = request.path_params["page_id"]
        move_tiles_to = request.query_params.get("moveTilesTo") or None
        try:
            commit = await runtime.user_remove_canvas_page(
                thread_id,
                page_id=page_id,
                move_tiles_to=move_tiles_to,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse({"ok": True, "commit": commit.to_wire_value()})

    async def move_thread_surface_page_endpoint(request: Request) -> JSONResponse:
        from ara.core.canvas import CanvasError

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        instance_id = request.path_params["instance_id"]
        raw = await request.body()
        try:
            req = MoveTileToPageRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            commit, rec = await runtime.user_move_tile_to_page(
                thread_id,
                surface_ref=instance_id,
                target_page_id=req.target_page_id,
                target_page_title=req.target_page_title,
            )
        except CanvasError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse(exc.to_dict(), status_code=status)
        return JSONResponse(
            {
                "ok": True,
                "instanceId": rec.instance_id,
                "pageId": rec.page_id,
                "commit": commit.to_wire_value() if commit is not None else None,
            }
        )

    async def thread_surface_action_endpoint(request: Request) -> JSONResponse:
        from a2ui.core.schema.v1_0 import A2uiRendererAction

        ct_err = _require_json_content_type(request)
        if ct_err is not None:
            return ct_err
        thread_id, err = _validate_thread_id_param(request)
        if err is not None:
            return err
        assert thread_id is not None
        raw = await request.body()
        try:
            req = SurfaceActionRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        source_component_id = req.source_component_id or "root"
        timestamp: str | None = None
        user_message: str | None = req.label or None
        context: dict[str, Any] = dict(req.payload)
        action_name = req.action_id or ""
        req_surface_id = req.surface_id or ""

        if req.action is not None:
            try:
                validated_act = A2uiRendererAction.model_validate(req.action)
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
            if req.surface_id is not None and req.surface_id != validated_act.surface_id:
                return JSONResponse({"detail": "Conflicting surface IDs."}, status_code=400)
            action_name = validated_act.name
            req_surface_id = req_surface_id or validated_act.surface_id
            source_component_id = validated_act.source_component_id
            timestamp = validated_act.timestamp
            context = dict(validated_act.context or {})
            user_message = validated_act.user_message or req.label or None

        surface_ref = req.instance_id or req_surface_id
        if not surface_ref or not action_name:
            return JSONResponse(
                {"detail": "instanceId/surfaceId and actionId (or canonical A2UI v1.0 action) are required."},
                status_code=422,
            )

        state = runtime.get_surface_state(thread_id, create_cache=False)
        rec = state.get_active(surface_ref)
        if rec is None:
            return JSONResponse(
                {"ok": False, "code": "not_found", "detail": f"Surface {surface_ref!r} is no longer active."},
                status_code=404,
            )
        if (req.surface_id is not None or req.action is not None) and req_surface_id != rec.surface_id:
            return JSONResponse({"detail": "Surface ID does not match the active surface."}, status_code=400)
        if rec.owner_kind == "extension":
            await runtime.start()
            try:
                runtime.verify_action(
                    rec.instance_id,
                    action_name,
                    source_component_id=source_component_id,
                    thread_id=thread_id,
                )
            except ValueError as exc:
                return JSONResponse({"ok": False, "detail": str(exc)}, status_code=400)
            except LookupError as exc:
                return JSONResponse({"ok": False, "code": "stale", "detail": str(exc)}, status_code=409)
            handler_error: str | None = None
            async for ev in runtime.dispatch_action(
                rec.instance_id,
                action_name,
                source_component_id=source_component_id,
                timestamp=timestamp,
                context=context,
                user_message=user_message,
                thread_id=thread_id,
            ):
                if (
                    isinstance(ev, CustomEvent)
                    and ev.name == NOTICE_EVENT_NAME
                    and isinstance(ev.value, dict)
                    and ev.value.get("level") == "error"
                ):
                    handler_error = str(ev.value.get("text") or "Extension action failed.")
            if handler_error is not None:
                return JSONResponse(
                    {"ok": False, "mode": "extension", "instanceId": rec.instance_id, "detail": handler_error},
                    status_code=500,
                )
            return JSONResponse({"ok": True, "mode": "extension", "instanceId": rec.instance_id})

        try:
            result = await runtime.dispatch_model_surface_action(
                thread_id,
                rec.instance_id,
                action_name,
                label=user_message or action_name,
                payload=context,
                data_model=req.data_model,
                start_run=req.start_run,
                source_component_id=source_component_id,
                timestamp=timestamp,
                confirmed=req.confirmed,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
                permission_mode=req.permission_mode,
            )
        except LookupError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=404)
        except RuntimeError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=409)
        except ValueError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=400)
        return JSONResponse(result)

    routes: list[Any] = [
        Route("/health", health, methods=["GET"]),
        Route("/agents", agents_endpoint, methods=["GET"]),
        Route("/context", context_endpoint, methods=["GET"]),
        Route("/context/{context_path:path}", context_endpoint, methods=["GET", "POST", "PATCH", "DELETE"]),
        Route("/customizations", customizations_endpoint, methods=["GET"]),
        Route("/ext/{asset_id}", ext_asset_endpoint, methods=["GET"]),
        Route("/telemetry/client", client_perf, methods=["POST"]),
        Route("/debug/perf", debug_perf, methods=["GET"]),
        Route("/events", background_events_endpoint, methods=["GET"]),
        Route("/ag-ui", agui_run, methods=["POST"]),
        Route("/a2ui/action", a2ui_action_endpoint, methods=["POST"]),
        Route("/ask-user/{request_id}", answer_ask_user_endpoint, methods=["POST"]),
        Route("/commands", run_command, methods=["POST"]),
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
        Route("/sessions", list_sessions_endpoint, methods=["GET"]),
        Route("/sessions", create_session_endpoint, methods=["POST"]),
        Route("/sessions/fork", fork_session_endpoint, methods=["POST"]),
        Route("/sessions/{session_id}", get_session_endpoint, methods=["GET"]),
        Route("/sessions/{session_id}", patch_session_endpoint, methods=["PATCH"]),
        Route("/sessions/{session_id}", delete_session_endpoint, methods=["DELETE"]),
        Route("/sessions/{session_id}/resume", resume_session_endpoint, methods=["POST"]),
        Route("/threads/events", all_thread_events_endpoint, methods=["GET"]),
        Route("/threads/{thread_id}/events", single_thread_events_endpoint, methods=["GET"]),
        Route("/threads/{thread_id}/snapshot", thread_snapshot_endpoint, methods=["GET"]),
        Route("/canvases/templates", list_canvas_templates_endpoint, methods=["GET"]),
        Route("/canvases/templates/{name}", get_canvas_template_endpoint, methods=["GET"]),
        Route("/canvases/templates/{name}", delete_canvas_template_endpoint, methods=["DELETE"]),
        Route("/threads/{thread_id}/surfaces", get_thread_surfaces_endpoint, methods=["GET"]),
        Route("/threads/{thread_id}/surfaces/arrange", arrange_thread_surfaces_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/reset-layout", reset_thread_surfaces_layout_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/apply-template", apply_thread_canvas_template_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/save-template", save_thread_canvas_template_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/pages", create_thread_canvas_page_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/pages/reorder", reorder_thread_canvas_pages_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/pages/{page_id}", rename_thread_canvas_page_endpoint, methods=["PATCH"]),
        Route("/threads/{thread_id}/surfaces/pages/{page_id}", remove_thread_canvas_page_endpoint, methods=["DELETE"]),
        Route("/threads/{thread_id}/surfaces/{instance_id}/promote", promote_thread_surface_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/{instance_id}/move-page", move_thread_surface_page_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/{instance_id}/restore", restore_thread_surface_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/surfaces/{instance_id}", dismiss_thread_surface_endpoint, methods=["DELETE"]),
        Route("/threads/{thread_id}/surface-action", thread_surface_action_endpoint, methods=["POST"]),
        *build_canvas_co_drive_routes(
            runtime,
            require_json_content_type=_require_json_content_type,
            validate_thread_id_param=_validate_thread_id_param,
        ),
        Route("/threads/{thread_id}/runs", start_thread_run_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/cancel", cancel_thread_run_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/queue", list_thread_queue_endpoint, methods=["GET"]),
        Route("/threads/{thread_id}/queue", enqueue_thread_prompt_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/queue/{entry_id}", patch_thread_queue_endpoint, methods=["PATCH"]),
        Route("/threads/{thread_id}/queue/{entry_id}", delete_thread_queue_endpoint, methods=["DELETE"]),
        Route("/threads/{thread_id}/turns", list_thread_turns_endpoint, methods=["GET"]),
        Route("/threads/{thread_id}/compact", compact_thread_endpoint, methods=["POST"]),
        Route("/threads/{thread_id}/export", export_thread_endpoint, methods=["GET"]),
        Route("/threads/{thread_id}/worktree", create_thread_worktree_endpoint, methods=["POST"]),
        Route("/models", list_models_endpoint, methods=["GET"]),
        Route("/model", switch_model_endpoint, methods=["POST"]),
        Route("/reasoning", set_reasoning_endpoint, methods=["POST"]),
        Route("/permission-mode", set_permission_mode_endpoint, methods=["POST"]),
        Route("/files", list_files_endpoint, methods=["GET"]),
    ]

    if child_worker and auth_token and hub is None:
        routes.append(Route("/_internal/drain", drain_endpoint, methods=["POST"]))

    if hub is not None:
        from ara.core.projects import ProjectModeConflict, browse_directories, create_project

        async def list_projects_endpoint(_request: Request) -> JSONResponse:
            return JSONResponse(
                {
                    "primaryProjectId": hub.primary_id,
                    "projects": hub.list_projects(),
                }
            )

        async def add_project_endpoint(request: Request) -> JSONResponse:
            raw = await request.body()
            try:
                req = AddProjectRequest.model_validate_json(raw)
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
            try:
                proj = await create_project(hub.registry, **req.model_dump())
            except ProjectModeConflict as exc:
                return JSONResponse({"detail": str(exc)}, status_code=409)
            except (ValueError, OSError, TimeoutError) as exc:
                return JSONResponse({"detail": str(exc)}, status_code=400)
            return JSONResponse(
                {
                    "project": {
                        **proj.model_dump(mode="json"),
                        "baseUrl": f"/p/{proj.id}",
                        "workerStatus": "in-process" if proj.id == hub.primary_id else "stopped",
                    },
                    "projects": hub.list_projects(),
                },
                status_code=201,
            )

        async def patch_project_endpoint(request: Request) -> JSONResponse:
            project_id = request.path_params["project_id"]
            raw = await request.body()
            try:
                req = PatchProjectRequest.model_validate_json(raw)
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
            previous = hub.registry.get(project_id)
            if previous is None:
                return JSONResponse({"detail": "Project not found."}, status_code=404)
            if req.agent is not None and req.agent not in discover_agent_specs(Path(previous.path)):
                return JSONResponse({"detail": f"Unknown or untrusted agent: {req.agent}"}, status_code=400)
            try:
                proj = hub.registry.update(
                    project_id, name=req.name, agent=req.agent, color=req.color
                )
            except FileNotFoundError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=404)
            except ValueError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=400)
            pending = (
                previous.agent != proj.agent and project_id != hub.primary_id
                and not await hub.drain_worker(project_id)
            )
            return JSONResponse({
                "project": proj.model_dump(mode="json"), "projects": hub.list_projects(),
                **({"workerRestartPending": True} if pending else {}),
            })

        async def delete_project_endpoint(request: Request) -> JSONResponse:
            project_id = request.path_params["project_id"]
            try:
                removed = hub.registry.remove(project_id, primary_id=hub.primary_id)
            except ValueError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=409)
            if not removed:
                return JSONResponse({"detail": f"Project not found: {project_id}"}, status_code=404)
            await hub.stop_worker(project_id)
            return JSONResponse(
                {"deleted": True, "projectId": project_id, "projects": hub.list_projects()}
            )

        async def wake_project_endpoint(request: Request) -> ASGIApp:
            project_id = request.path_params["project_id"]
            if project_id == hub.primary_id:
                return JSONResponse({"projectId": project_id, "workerStatus": "in-process"})
            try:
                worker = await hub.ensure_worker(project_id, lease=True)
            except FileNotFoundError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=404)
            except Exception as exc:
                return JSONResponse({"detail": str(exc)}, status_code=502)
            async def respond(scope, receive, send):
                try:
                    await JSONResponse({"projectId": project_id, "workerStatus": "running"})(scope, receive, send)
                finally:
                    hub.release_worker_lease(worker)

            return respond

        async def browse_dirs_endpoint(request: Request) -> JSONResponse:
            raw_path = request.query_params.get("path") or None
            try:
                listing = browse_directories(raw_path)
            except FileNotFoundError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=404)
            except PermissionError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=403)
            return JSONResponse(listing)

        async def hub_proxy_endpoint(request: Request) -> ASGIApp:
            project_id = request.path_params["project_id"]
            subpath = request.path_params.get("subpath") or ""
            if subpath == "agents" or subpath == "context" or subpath.startswith("context/"):
                project = hub.registry.get(project_id)
                if project is None:
                    return JSONResponse({"detail": "Project not found."}, status_code=404)
                workspace = Path(project.path)
                if subpath == "agents":
                    return await asyncio.to_thread(_agent_choices, None if project.is_scratch else workspace)
                return await context_response(
                    request, subpath.removeprefix("context").lstrip("/"),
                    lambda thread_id, create: resolve_context_location(
                        workspace, store=SessionStore(), mode=project.mode, scratch=project.is_scratch,
                        thread_id=thread_id, create=create,
                    ),
                )
            return await hub.proxy_request(request, project_id=project_id, subpath=subpath)

        routes.extend(
            [
                Route("/projects", list_projects_endpoint, methods=["GET"]),
                Route("/projects", add_project_endpoint, methods=["POST"]),
                Route("/projects/{project_id}", patch_project_endpoint, methods=["PATCH"]),
                Route("/projects/{project_id}", delete_project_endpoint, methods=["DELETE"]),
                Route("/projects/{project_id}/wake", wake_project_endpoint, methods=["POST"]),
                Route("/fs/dirs", browse_dirs_endpoint, methods=["GET"]),
                Route(
                    "/p/{project_id}/{subpath:path}",
                    hub_proxy_endpoint,
                    methods=["GET", "POST", "PATCH", "DELETE", "HEAD"],
                ),
            ]
        )

    resolved_web_dir = _resolve_web_dir(web_dir) if serve_web else None
    if resolved_web_dir is not None:
        index_html = resolved_web_dir / "index.html"

        async def web_index(_request: Request) -> FileResponse:
            return FileResponse(
                index_html,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )

        routes.append(Route("/", web_index, methods=["GET", "HEAD"]))
        routes.append(Route("/index.html", web_index, methods=["GET", "HEAD"]))
        manifest_file = resolved_web_dir / "manifest.webmanifest"
        if manifest_file.is_file():
            async def web_manifest(_request: Request) -> FileResponse:
                return FileResponse(
                    manifest_file,
                    media_type="application/manifest+json; charset=utf-8",
                    headers={"Cache-Control": "no-cache"},
                )

            routes.append(Route("/manifest.webmanifest", web_manifest, methods=["GET", "HEAD"]))
        sw_file = resolved_web_dir / "sw.js"
        if sw_file.is_file():
            async def web_sw(_request: Request) -> FileResponse:
                return FileResponse(
                    sw_file,
                    media_type="application/javascript; charset=utf-8",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
                )

            routes.append(Route("/sw.js", web_sw, methods=["GET", "HEAD"]))
        icons_dir = resolved_web_dir / "icons"
        if icons_dir.is_dir():
            routes.append(
                Mount("/icons", app=StaticFiles(directory=str(icons_dir)), name="web-icons")
            )
            favicon_svg = icons_dir / "favicon.svg"
            if favicon_svg.is_file():
                async def web_favicon(_request: Request) -> FileResponse:
                    return FileResponse(favicon_svg, media_type="image/svg+xml")

                routes.append(Route("/favicon.svg", web_favicon, methods=["GET", "HEAD"]))
            apple_icon = icons_dir / "apple-touch-icon.png"
            if apple_icon.is_file():
                async def web_apple_icon(_request: Request) -> FileResponse:
                    return FileResponse(apple_icon, media_type="image/png")

                routes.append(
                    Route("/apple-touch-icon.png", web_apple_icon, methods=["GET", "HEAD"])
                )
        assets_dir = resolved_web_dir / "assets"
        if assets_dir.is_dir():
            routes.append(
                Mount("/assets", app=_ImmutableStaticFiles(directory=str(assets_dir)), name="web-assets")
            )

    starlette_app = Starlette(
        lifespan=_lifespan,
        routes=routes,
    )
    async def owned_threads(scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if path.startswith("/threads/") and path != "/threads/events":
                thread_id = path[len("/threads/"):].split("/", 1)[0]
                try:
                    runtime.owned_session(thread_id)
                except FileNotFoundError as exc:
                    await JSONResponse({"detail": str(exc)}, status_code=404)(scope, receive, send)
                    return
                except ValueError as exc:
                    await JSONResponse({"detail": str(exc)}, status_code=400)(scope, receive, send)
                    return
        await starlette_app(scope, receive, send)

    app: Any = owned_threads
    if hub is not None:
        primary_prefix = f"/p/{hub.primary_id}"

        class _PrimaryProjectPrefixStripper:
            """Route `/p/{primary_id}/*` directly into the in-process primary runtime."""

            def __init__(self, inner: Any) -> None:
                self._inner = inner

            async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
                if scope.get("type") == "http":
                    path = str(scope.get("path") or "")
                    if path == primary_prefix or path.startswith(primary_prefix + "/"):
                        new_path = path[len(primary_prefix) :] or "/"
                        scope = {**scope, "path": new_path}
                await self._inner(scope, receive, send)

        app = _PrimaryProjectPrefixStripper(app)
    if child_worker:
        inner = app

        async def admission(scope, receive, send):
            nonlocal active_requests
            from ara.core.hub import is_passive_worker_route

            path = scope.get("path", "")
            method = scope.get("method", "")
            active = (
                scope["type"] == "http" and not path.startswith("/_internal/")
                and not is_passive_worker_route(method, path)
            )
            if active and runtime._draining:
                await JSONResponse({"detail": "Worker is draining."}, status_code=503)(scope, receive, send)
                return
            if active:
                active_requests += 1
            try:
                await inner(scope, receive, send)
            finally:
                if active:
                    active_requests -= 1

        app = admission
    resolved_origins = [o.strip() for o in (cors_origins or ()) if o.strip()]
    if auth_token:
        app = _BearerAuthMiddleware(
            app,
            token=auth_token,
            allow_cors_preflight=bool(resolved_origins),
            allow_public_web_shell=resolved_web_dir is not None,
        )
    if resolved_origins:
        app = CORSMiddleware(
            app,
            allow_origins=resolved_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Accept", "Last-Event-ID", "traceparent", "tracestate"],
        )
    wrapped: Any = OTelASGIMiddleware(app)
    wrapped.shutdown_event = shutdown_event
    return wrapped


def serve_agui(
    *,
    agent_name: str | None = None,
    model_override: str | None = None,
    host: str | None = None,
    port: int | None = None,
    permission_mode: str | None = None,
    token: str | None = None,
    cors_origins: Sequence[str] | None = None,
    serve_web: bool = True,
    enable_hub: bool = True,
    project_mode: Literal["code", "chat"] | None = None,
    project_id: str | None = None,
    chats_worker: bool = False,
) -> None:
    """Load an Ara agent into `AraRuntime` and serve it via Uvicorn on `http://host:port/ag-ui`."""
    import os
    import uvicorn
    from typing import cast
    from pydantic_ai_harness.permissions import PermissionMode

    from ara.core.hub import ProjectHub
    from ara.main import load_bound_agent
    from ara.core.projects import ProjectRegistry
    from ara.state_paths import resolve_project_state_layout, migrate_legacy_dbs
    from ara.packages import resolve_agent_spec
    from ara.settings import get_settings, load_dotenv_into_environ

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    settings = get_settings()
    resolved_agent = agent_name or settings.agent
    resolved_host = host or settings.server.host
    resolved_port = port if port is not None else settings.server.port
    resolved_token = (
        token
        if token is not None
        else (settings.server.token.get_secret_value() if settings.server.token else None)
    )
    resolved_cors = (
        list(cors_origins) if cors_origins is not None else list(settings.server.cors_origins)
    )
    raw_mode = permission_mode or settings.tui.permission_mode
    if raw_mode not in ("full", "auto", "read-only"):
        raise ValueError(f"Invalid permission mode {raw_mode!r}; expected full, auto, or read-only.")

    if not resolved_token and (not _is_loopback_host(resolved_host) or resolved_cors):
        sys.stderr.write(
            f"Warning: starting `ara serve` on {resolved_host!r}"
            f"{' with CORS enabled' if resolved_cors else ''} without "
            "`ARA_SERVER_TOKEN` / `--token` leaves the agent unauthenticated.\n"
        )
        sys.stderr.flush()

    workspace_root = Path.cwd().resolve()
    registry = ProjectRegistry()
    primary = registry.ensure_workspace(workspace_root, agent=resolved_agent) if enable_hub else None
    effective_mode = (
        primary.mode if primary else "chat" if chats_worker
        else project_mode or registry.mode_for_workspace(workspace_root)
    )
    layout = resolve_project_state_layout(workspace_root, chats_worker=chats_worker)
    spec_path = resolve_agent_spec(resolved_agent, workspace_dir=None if chats_worker else workspace_root)
    migrate_legacy_dbs(workspace_root, layout)

    configure_telemetry(service_name="ara-core", settings=settings.telemetry)
    try:
        selected_model = model_override or settings.model
        agent = load_bound_agent(
            spec_path, workspace_dir=workspace_root, state_dir=layout.state_dir,
            mode=effective_mode, model=selected_model,
        )
        runtime = AraRuntime(
            agent,
            model=selected_model,
            workspace_dir=workspace_root,
            permission_mode=cast(PermissionMode, raw_mode),
            enable_persistence=True,
            project_mode=effective_mode, state_dir=layout.state_dir, is_chats_worker=chats_worker,
            default_agent_spec_path=spec_path, default_agent_name=spec_path.stem,
        )
        hub = (
            ProjectHub(
                primary_workspace=workspace_root,
                primary_agent=resolved_agent,
                primary_model=selected_model,
                primary_permission_mode=raw_mode,
                telemetry_settings=settings.telemetry, registry=registry, primary_project=primary,
                worker_idle_timeout_seconds=settings.server.worker_idle_timeout_seconds,
                worker_idle_check_interval_seconds=settings.server.worker_idle_check_interval_seconds,
            )
            if enable_hub
            else None
        )
        app = create_agui_app(
            runtime,
            auth_token=resolved_token,
            cors_origins=resolved_cors,
            web_dir=settings.server.web_dir,
            serve_web=serve_web,
            hub=hub,
            child_worker=project_id is not None and not enable_hub,
        )

        class _GracefulSSEServer(uvicorn.Server):
            """Signal open `/events` SSE streams to close immediately on SIGINT/SIGTERM."""

            async def serve(self, sockets=None):
                async def shutdown_on_drain():
                    await app.shutdown_event.wait()
                    self.should_exit = True

                watcher = asyncio.create_task(shutdown_on_drain())
                try:
                    await super().serve(sockets)
                finally:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)

            def handle_exit(self, sig: int, frame: Any) -> None:
                app.shutdown_event.set()
                super().handle_exit(sig, frame)

        config = uvicorn.Config(
            app,
            host=resolved_host,
            port=resolved_port,
            timeout_graceful_shutdown=3,
        )
        _GracefulSSEServer(config).run()
    finally:
        shutdown_telemetry()
