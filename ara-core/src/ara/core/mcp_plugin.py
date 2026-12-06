"""UI-framework-free MCP 2.0 Core Extension (`create_mcp_extension` / `AraMCPPlugin`).

Discovers MCP servers from `~/.config/ara/mcp.json` (always trusted) and
`<workspace>/.mcp.json` (gated via `ara.trust.is_project_mcp_trusted`), and
wires all four MCP 2.0 extension shims cleanly through the public `Extension`
and `Host` APIs (zero `ag_ui.core` imports, zero private `runtime._*` access,
zero eager `fastmcp` imports when no MCP servers are configured).
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import os
import re
import tempfile
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, ToolsetTool
from pydantic_core import from_json, to_json

from ara.core.a2ui import ActionEvent, StatusChip, ui
from ara.core.plugins import Extension, Host
from ara.perf import measure_startup
from ara.settings import user_config_dir
from ara.telemetry import _THREAD_ID_VAR, log_event, otel_active, set_current_span_attributes
from ara.trust import is_project_mcp_trusted, trust_project_mcp

logger = logging.getLogger("ara.mcp.plugin")

# Suppresses agent-call mirroring when a Canvas binding invokes an MCP tool directly for a human click.
_DIRECT_CANVAS_MCP_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ara_direct_canvas_mcp_call", default=False
)


def _make_direct_run_ctx() -> Any:
    """Create a minimal lazy `RunContext` for zero-LLM direct MCP tool calls."""
    from pydantic_ai import RunContext
    from pydantic_ai.models.test import TestModel
    from pydantic_ai.usage import RunUsage

    return RunContext(deps=None, model=TestModel(), usage=RunUsage())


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


class _RecentEventRecord(BaseModel):
    server: str
    event_name: str
    event_id: str
    data: dict[str, Any] = Field(default_factory=dict)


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

    rendered = to_json(updated_doc, indent=2) + b"\n"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = (target_path.stat().st_mode & 0o777) if target_path.exists() else 0o600
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.stem}-", suffix=".tmp", dir=str(target_path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, existing_mode if target_path == proj_path else 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(rendered)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target_path


def servers_fingerprint(
    servers: Sequence[MCPServerConfig], *, untrusted_project_file: bool
) -> str:
    """Compute a full config fingerprint across all configured MCP servers + trust flag."""
    parts = [f"untrusted={int(untrusted_project_file)}"]
    for cfg in sorted(servers, key=lambda c: c.name):
        parts.append(f"{cfg.name}:{cfg.config_fingerprint()}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


class _ServerConnection:
    """Manages one persistent `fastmcp.Client` + SEP-3415 subscribers in a dedicated owner task.

    Entering and closing the `AsyncExitStack` inside the same clean-context task
    satisfies `anyio` cancel-scope affinity cleanly without serializing concurrent
    tool calls or elicitations.
    """

    def __init__(
        self,
        config: MCPServerConfig,
        state: _MCPState,
        *,
        prefix_tools: bool = False,
    ) -> None:
        self.config = config
        self._state = state
        self._prefix_tools = prefix_tools
        self._connect_lock = asyncio.Lock()
        self._owner_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._closing: bool = False
        self.client: Any | None = None
        self.toolset: AbstractToolset[Any] | None = None
        self.subscribers: dict[str, Any] = {}
        self.task_bridge: Any | None = None
        self.skills_cap: Any | None = None
        self.res_prompts_cap: Any | None = None
        self.connected: bool = False
        self.last_error: str | None = None
        # Track active in-flight call threads for elicitation routing when FastMCP invokes
        # elicitation outside the caller's ContextVar.
        self._active_call_threads: list[str] = []

    @property
    def transport_kind(self) -> Literal["stdio", "http", "in_process"] | None:
        if self.config.server is not None:
            return "in_process"
        if self.config.url:
            return "http"
        if self.config.command:
            return "stdio"
        return None

    @property
    def pending_count(self) -> int:
        if self.task_bridge is None:
            return 0
        return len(self.task_bridge.pending_tasks)

    def _resolve_elicitation_thread(self) -> str | None:
        tid = _THREAD_ID_VAR.get()
        if tid:
            return tid
        if self._active_call_threads:
            return self._active_call_threads[-1]
        return self._state.host.thread_id

    async def ensure_connected(self) -> bool:
        """Connect lazily, returning False (and recording `last_error`) on failure."""
        if self._closing:
            return False
        if self.connected and self.client is not None:
            return True
        async with self._connect_lock:
            if self._closing:
                return False
            if self.connected and self.client is not None:
                return True
            try:
                transport = self.transport_kind
                with measure_startup(
                    "mcp.connect",
                    logger,
                    attributes={"ara.mcp.transport": transport},
                    transport=transport,
                ):
                    await self._start_owner_task()
                return True
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log_event(
                    logger,
                    logging.WARNING,
                    f"MCP server connection failed: {exc}",
                    event="mcp.connect_error",
                    server=self.config.name,
                    error_type=type(exc).__name__,
                )
                self._state.schedule_status_refresh()
                return False

    async def _start_owner_task(self) -> None:
        ready = asyncio.Event()
        stop_event = asyncio.Event()
        startup_error: list[BaseException] = []

        async def _owner() -> None:
            stack = AsyncExitStack()
            client: Any | None = None
            try:
                client = await self._enter_stack(stack)
                ready.set()
                await stop_event.wait()
            except BaseException as exc:
                if not ready.is_set():
                    startup_error.append(exc)
                    ready.set()
            finally:
                self.connected = False
                self.client = None
                self.toolset = None
                self.subscribers.clear()
                self.task_bridge = None
                self.skills_cap = None
                self.res_prompts_cap = None
                try:
                    await asyncio.shield(stack.aclose())
                except Exception:
                    pass
                if client is not None and hasattr(client, "close"):
                    try:
                        await asyncio.shield(client.close())
                    except Exception:
                        pass

        self._stop_event = stop_event
        self._owner_task = asyncio.create_task(
            _owner(),
            name=f"ara-mcp-conn-{self.config.name}",
            context=contextvars.Context(),
        )
        await ready.wait()
        if startup_error:
            err = startup_error[0]
            await self._stop_owner_task()
            raise err

    async def _enter_stack(self, stack: AsyncExitStack) -> Any:
        try:
            from fastmcp import Client
            from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
            from pydantic_ai.mcp import MCPToolset
        except ImportError as exc:
            self.last_error = (
                "MCP 2.0 support requires the `mcp` extra (`uv sync --extra mcp`)."
            )
            raise RuntimeError(self.last_error) from exc

        cfg = self.config
        if cfg.server is not None:
            transport: Any = cfg.server
        elif cfg.url:
            transport = StreamableHttpTransport(
                url=cfg.url,
                headers=cfg.headers or None,
            )
        elif cfg.command:
            transport = StdioTransport(
                command=cfg.command,
                args=list(cfg.args),
                env=cfg.env,
                cwd=cfg.cwd,
                keep_alive=False,
            )
        else:
            raise ValueError(
                f"MCP server {cfg.name!r} must configure `command`, `url`, or `server`."
            )

        extensions: list[Any] = []
        if cfg.events:
            try:
                from fastmcp_events import EventsClientExtension

                extensions.append(EventsClientExtension())
            except ImportError:
                pass
        if cfg.enable_skills:
            try:
                from fastmcp.skills.client import SkillsClientExtension

                extensions.append(SkillsClientExtension())
            except ImportError:
                pass

        elicitation_handler = None
        host = self._state.host
        if cfg.enable_elicitation and host.can_ask_user:
            from ara._shims.mcp.elicitation import make_ask_user_elicitation_handler

            async def _answer(request: Any) -> Any:
                return await host.ask_user(
                    request, thread_id=self._resolve_elicitation_thread()
                )

            elicitation_handler = make_ask_user_elicitation_handler(_answer)

        client_kwargs: dict[str, Any] = {}
        if extensions:
            client_kwargs["extensions"] = extensions
        if elicitation_handler is not None:
            client_kwargs["elicitation_handler"] = elicitation_handler
        if cfg.legacy_mode:
            client_kwargs["mode"] = "legacy"

        client = Client(transport, **client_kwargs)
        await stack.enter_async_context(client)

        subscribers: dict[str, Any] = {}
        if cfg.events:
            from ara._shims.mcp.events import MCPEventSubscriber

            for ev_name in cfg.events:
                sub = MCPEventSubscriber(client, event_name=ev_name, delivery="push")
                sub.add_callback(
                    lambda occ, _ev=ev_name: self._state.on_push_event(cfg.name, _ev, occ)
                )
                await stack.enter_async_context(sub)
                subscribers[ev_name] = sub

        base_toolset: AbstractToolset[Any] = MCPToolset(
            client,
            id=f"mcp_{cfg.name}",
            max_retries=1,
            include_return_schema=True,
        )

        task_bridge = None
        if cfg.task_tools and subscribers:
            from ara._shims.mcp.events import MCPTaskEventBridge

            primary_sub = next(iter(subscribers.values()))
            task_bridge = MCPTaskEventBridge(
                wrapped=base_toolset,
                client=client,
                subscriber=primary_sub,
                task_tools=frozenset(cfg.task_tools),
                mode=cfg.task_mode,
                on_wake=lambda occ, _s=cfg.name: self._state.on_task_wake(_s, occ),
            )
            active_toolset: AbstractToolset[Any] = task_bridge
        else:
            active_toolset = base_toolset

        toolsets_to_combine: list[AbstractToolset[Any]] = [active_toolset]

        skills_cap = None
        if cfg.enable_skills:
            try:
                from ara._shims.mcp.skills import MCPSkillsCapability

                skills_cap = MCPSkillsCapability(server_name=cfg.name, client=client)
                await skills_cap.refresh_catalog()
                sk_ts = skills_cap.get_toolset()
                if sk_ts is not None:
                    toolsets_to_combine.append(sk_ts)
            except Exception:
                skills_cap = None

        res_prompts_cap = None
        if cfg.enable_resources_prompts:
            try:
                from ara._shims.mcp.resources_prompts import MCPResourcesAndPromptsCapability

                res_prompts_cap = MCPResourcesAndPromptsCapability(
                    server_name=cfg.name, client=client
                )
                rp_ts = res_prompts_cap.get_toolset()
                if rp_ts is not None:
                    toolsets_to_combine.append(rp_ts)
            except Exception:
                res_prompts_cap = None

        combined: AbstractToolset[Any] = (
            toolsets_to_combine[0]
            if len(toolsets_to_combine) == 1
            else CombinedToolset(toolsets_to_combine)
        )
        if self._prefix_tools:
            combined = combined.prefixed(cfg.name)

        await stack.enter_async_context(combined)

        self.client = client
        self.subscribers = subscribers
        self.task_bridge = task_bridge
        self.skills_cap = skills_cap
        self.res_prompts_cap = res_prompts_cap
        self.toolset = combined
        self.connected = True
        self.last_error = None
        self._state.schedule_status_refresh()
        return client

    async def _stop_owner_task(self) -> None:
        stop_ev = self._stop_event
        task = self._owner_task
        self._stop_event = None
        self._owner_task = None
        if stop_ev is not None:
            stop_ev.set()
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10.0)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                try:
                    await asyncio.wait_for(task, timeout=2.0)
                except BaseException:
                    pass

    async def aclose(self) -> None:
        self._closing = True
        async with self._connect_lock:
            await self._stop_owner_task()

    async def reconnect(self) -> bool:
        """Close any stale connection and re-establish from scratch."""
        async with self._connect_lock:
            await self._stop_owner_task()
            self._closing = False
            self.last_error = None
        return await self.ensure_connected()


class _PersistentMCPToolset(AbstractToolset[Any]):
    """Delegates to a warm `_ServerConnection` without crashing turns on broken servers."""

    def __init__(self, conn: _ServerConnection, state: _MCPState) -> None:
        self._conn = conn
        self._state = state

    @property
    def id(self) -> str:
        return f"ara_mcp_{self._conn.config.name}"

    async def __aenter__(self) -> _PersistentMCPToolset:
        await self._conn.ensure_connected()
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def get_tools(self, ctx: Any) -> dict[str, ToolsetTool[Any]]:
        if not await self._conn.ensure_connected() or self._conn.toolset is None:
            return {}
        try:
            return await self._conn.toolset.get_tools(ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._conn.last_error = f"{type(exc).__name__}: {exc}"
            await self._conn._stop_owner_task()
            self._state.schedule_status_refresh()
            return {}

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: Any,
        tool: ToolsetTool[Any],
    ) -> Any:
        if not await self._conn.ensure_connected() or self._conn.toolset is None:
            raise RuntimeError(
                f"MCP server {self._conn.config.name!r} unavailable: {self._conn.last_error}"
            )
        matched_task_tool = _match_task_tool_name(name, self._conn.config.task_tools)
        if otel_active():
            set_current_span_attributes(
                {
                    "ara.mcp.transport": self._conn.transport_kind,
                    "ara.mcp.task_mode": (
                        self._conn.config.task_mode
                        if matched_task_tool is not None and self._conn.task_bridge is not None
                        else "direct"
                    ),
                }
            )
        # Capture originating thread BEFORE submission so even an instant push completion
        # knows which thread started the task.
        origin_thread_id = _THREAD_ID_VAR.get() or self._state.host.thread_id
        pre_corr = (
            str(tool_args.get("job_id") or tool_args.get("correlation_id") or "")
            if isinstance(tool_args, dict)
            else ""
        )
        if origin_thread_id and pre_corr:
            self._state.task_threads[(self._conn.config.name, pre_corr)] = origin_thread_id

        if origin_thread_id:
            self._conn._active_call_threads.append(origin_thread_id)

        raw_tool_name = (
            name.removeprefix(f"{self._conn.config.name}_")
            if self._conn._prefix_tools and name.startswith(f"{self._conn.config.name}_")
            else name
        )
        observer = None if _DIRECT_CANVAS_MCP_CALL.get() else self._state.tool_call_observer
        call_id = str(getattr(ctx, "tool_call_id", None) or f"m_{uuid4().hex[:10]}")
        started = time.monotonic()
        if observer is not None and origin_thread_id:
            try:
                await observer.on_start(
                    thread_id=origin_thread_id,
                    server_name=self._conn.config.name,
                    raw_tool_name=raw_tool_name,
                    exposed_name=name,
                    args=dict(tool_args) if isinstance(tool_args, dict) else {},
                    call_id=call_id,
                )
            except Exception:
                logger.debug("MCP tool start observer failed for %s", name, exc_info=True)

        call_err: str | None = None
        result: Any = None
        try:
            result = await self._conn.toolset.call_tool(name, tool_args, ctx, tool)
        except Exception as exc:
            call_err = str(exc).strip() or type(exc).__name__
            raise
        finally:
            if origin_thread_id:
                try:
                    self._conn._active_call_threads.remove(origin_thread_id)
                except ValueError:
                    pass
            if observer is not None and origin_thread_id:
                duration_ms = int((time.monotonic() - started) * 1000)
                try:
                    await observer.on_finish(
                        thread_id=origin_thread_id,
                        server_name=self._conn.config.name,
                        raw_tool_name=raw_tool_name,
                        exposed_name=name,
                        args=dict(tool_args) if isinstance(tool_args, dict) else {},
                        call_id=call_id,
                        result=result,
                        error=call_err,
                        duration_ms=duration_ms,
                    )
                except Exception:
                    logger.debug("MCP tool finish observer failed for %s", name, exc_info=True)

        if (
            self._conn.config.task_mode == "fire_and_wake"
            and matched_task_tool is not None
            and isinstance(result, dict)
            and result.get("submitted") is True
        ):
            corr = str(result.get("correlation_id") or result.get("task_id") or "job")
            if origin_thread_id:
                self._state.task_threads[(self._conn.config.name, corr)] = origin_thread_id
            # Only emit the initial "running" card if completion hasn't already arrived.
            if (self._conn.config.name, corr) not in self._state.completed_tasks:
                self._state.spawn_task(
                    self._state.emit_task_started(
                        self._conn.config.name,
                        tool_name=matched_task_tool,
                        handle=result,
                        thread_id=origin_thread_id,
                    )
                )
        return result


def _match_task_tool_name(name: str, task_tools: Sequence[str]) -> str | None:
    if name in task_tools:
        return name
    for target in task_tools:
        if name.endswith(f"_{target}") or name.endswith(f":{target}"):
            return target
    return None


@dataclass(kw_only=True)
class _MCPCapability(AbstractCapability[Any]):
    """Exposes all configured MCP 2.0 servers (tools + skill catalog instructions)."""

    state: _MCPState
    id: str = "ext-mcp-servers"
    _toolset: AbstractToolset[Any] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        per_server: list[AbstractToolset[Any]] = [
            _PersistentMCPToolset(conn, self.state)
            for conn in self.state.connections.values()
        ]
        self._toolset = (
            per_server[0] if len(per_server) == 1 else CombinedToolset(per_server)
        )

    def get_toolset(self) -> AbstractToolset[Any] | None:
        return self._toolset if self.state.connections else None

    def get_instructions(self) -> Any:
        def _build(_ctx: Any) -> str | None:
            blocks: list[str] = []
            for _server_name, conn in sorted(self.state.connections.items()):
                if conn.skills_cap is not None:
                    inst_fn = conn.skills_cap.get_instructions()
                    text = inst_fn(_ctx) if callable(inst_fn) else inst_fn
                    if isinstance(text, str) and text.strip():
                        blocks.append(text.strip())
            return "\n\n".join(blocks) if blocks else None

        return _build


def _md_escape_inline(text: str) -> str:
    """Escape untrusted remote MCP text before interpolating into Markdown."""
    cleaned = str(text).replace("\r", " ").replace("\n", " ")
    for ch in ("\\", "`", "*", "_", "[", "]", "<", ">", "|"):
        cleaned = cleaned.replace(ch, f"\\{ch}")
    return cleaned


def _task_surface_id(server_name: str, correlation_id: str) -> str:
    raw = f"{server_name}-{correlation_id}"
    slug = re.sub(r"[^A-Za-z0-9_.-]", "-", raw)[:64]
    if slug != raw:
        digest = hashlib.sha256(to_json([server_name, correlation_id])).hexdigest()[:12]
        slug = f"{slug}-{digest}"
    return f"task-{slug}"


class _MCPState:
    """Runtime-scoped state held inside the MCP extension's `@ext.lifespan`."""

    def __init__(
        self,
        host: Host[Any],
        servers: Sequence[MCPServerConfig],
        *,
        untrusted_project_file: bool,
    ) -> None:
        self.host = host
        self.configs = list(servers)
        self.untrusted_project_file = untrusted_project_file
        prefix_tools = len(self.configs) > 1
        self.connections: dict[str, _ServerConnection] = {
            cfg.name: _ServerConnection(cfg, self, prefix_tools=prefix_tools)
            for cfg in self.configs
        }
        self.recent_events: deque[_RecentEventRecord] = deque(maxlen=50)
        self.task_threads: dict[tuple[str, str], str] = {}
        self.completed_tasks: set[tuple[str, str]] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self.tool_call_observer: Any = None
        self.capability: _MCPCapability | None = (
            _MCPCapability(state=self) if self.connections else None
        )

    async def resolve_tool(
        self, tool_spec: str
    ) -> tuple[_ServerConnection, str, ToolsetTool[Any], Any] | None:
        """Resolve a Canvas binding tool spec across connected MCP servers."""
        from ara.core.canvas_bindings import ResolvedMCPToolInfo, tool_name_matches

        ctx = _make_direct_run_ctx()
        for srv_name, conn in self.connections.items():
            if not await conn.ensure_connected() or conn.toolset is None:
                continue
            try:
                tools = await conn.toolset.get_tools(ctx)
            except Exception:
                continue
            for exposed_name, tool in tools.items():
                raw_name = (
                    exposed_name.removeprefix(f"{srv_name}_")
                    if conn._prefix_tools and exposed_name.startswith(f"{srv_name}_")
                    else exposed_name
                )
                if tool_name_matches(
                    tool_spec,
                    server_name=srv_name,
                    raw_tool_name=raw_name,
                    exposed_name=exposed_name,
                ):
                    meta = tool.tool_def.metadata or {}
                    annotations = meta.get("annotations") if isinstance(meta, dict) else None
                    ann_dict = dict(annotations) if isinstance(annotations, dict) else {}
                    info = ResolvedMCPToolInfo(
                        server_name=srv_name,
                        raw_tool_name=raw_name,
                        exposed_name=exposed_name,
                        title=str(ann_dict["title"]) if ann_dict.get("title") else None,
                        read_only=bool(ann_dict.get("readOnlyHint") is True),
                        destructive=bool(ann_dict.get("destructiveHint") is True),
                        annotations=ann_dict,
                    )
                    return conn, exposed_name, tool, info
        return None

    async def invoke_tool_direct(
        self,
        tool_spec: str,
        args: dict[str, Any],
        *,
        thread_id: str,
    ) -> Any:
        """Invoke a connected MCP tool directly (0 LLM tokens) through `_PersistentMCPToolset`."""
        resolved = await self.resolve_tool(tool_spec)
        if resolved is None:
            raise LookupError(f"MCP tool {tool_spec!r} is not connected.")
        conn, exposed_name, tool, _info = resolved
        ctx = _make_direct_run_ctx()
        tok_tid = _THREAD_ID_VAR.set(thread_id)
        tok_direct = _DIRECT_CANVAS_MCP_CALL.set(True)
        try:
            return await _PersistentMCPToolset(conn, self).call_tool(
                exposed_name, dict(args), ctx, tool
            )
        finally:
            _DIRECT_CANVAS_MCP_CALL.reset(tok_direct)
            _THREAD_ID_VAR.reset(tok_tid)

    def has_pending_work(self) -> bool:
        """Return True while background MCP `fire_and_wake` jobs or state tasks are active."""
        return bool(self._bg_tasks) or any(
            conn.pending_count > 0 for conn in self.connections.values()
        )

    def spawn_task(self, coro: Any) -> None:
        try:
            task = asyncio.create_task(coro, context=contextvars.Context())
        except RuntimeError:
            coro.close()
            return
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def schedule_status_refresh(self) -> None:
        self.spawn_task(self.host.refresh_status())

    async def aclose(self) -> None:
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()
        for conn in self.connections.values():
            try:
                await conn.aclose()
            except Exception:
                pass

    async def _prune_completed_task_tiles(self, thread_id: str | None, *, keep: int = 8) -> None:
        """Keep at most `keep` completed MCP task tiles so background jobs never fill the 24-tile cap."""
        completed_list = getattr(self, "_completed_task_surface_ids", None)
        if completed_list is None:
            completed_list = []
            self._completed_task_surface_ids: list[tuple[str, str | None]] = completed_list
        while len(completed_list) > keep:
            old_local_id, old_tid = completed_list.pop(0)
            try:
                await self.host.remove_surface(old_local_id, thread_id=old_tid)
            except Exception:
                pass

    async def emit_task_started(
        self,
        server_name: str,
        *,
        tool_name: str,
        handle: dict[str, Any],
        thread_id: str | None,
    ) -> None:
        from ara.core.canvas import CanvasError

        corr = str(handle.get("correlation_id") or handle.get("task_id") or "job")
        await self._prune_completed_task_tiles(thread_id, keep=7)
        try:
            await self.host.surface(
                _task_surface_id(server_name, corr),
                title=f"MCP Task · {server_name}/{tool_name}",
                root=ui.Card(
                    child=ui.Column(
                        children=[
                            ui.Text(text=f"### MCP Task · `{server_name}/{tool_name}`"),
                            ui.Text(text=f"**Status:** running (`{corr}`) — waiting for push event"),
                            ui.Text(
                                text=f"- **server:** `{server_name}`\n- **correlation_id:** `{corr}`",
                                variant="caption",
                            ),
                        ]
                    )
                ),
                data_model={
                    "server": server_name,
                    "tool": tool_name,
                    "correlation_id": corr,
                    "status": "running",
                },
                target="canvas",
                size="compact",
                replace=True,
                reveal_hint="auto",
                thread_id=thread_id,
            )
        except (CanvasError, ValueError) as exc:
            logger.warning("Skipping MCP task start tile: %s", exc)
        await self.host.refresh_status()

    def on_push_event(self, server_name: str, event_name: str, occ: Any) -> None:
        data = dict(getattr(occ, "data", {}) or {})
        event_id = str(getattr(occ, "event_id", ""))
        self.recent_events.append(
            _RecentEventRecord(
                server=server_name,
                event_name=event_name,
                event_id=event_id,
                data=data,
            )
        )

    def on_task_wake(self, server_name: str, occ: Any) -> None:
        data = dict(getattr(occ, "data", {}) or {})
        corr = str(
            data.get("job_id")
            or data.get("correlation_id")
            or getattr(occ, "event_id", "job")
        )
        status = str(data.get("status") or "completed")
        summary = str(data.get("summary") or data.get("error") or status)
        self.completed_tasks.add((server_name, corr))
        origin_thread = self.task_threads.pop((server_name, corr), None)
        self.spawn_task(
            self._deliver_task_completion(
                server_name=server_name,
                corr=corr,
                status=status,
                summary=summary,
                data=data,
                origin_thread=origin_thread,
            )
        )

    async def _deliver_task_completion(
        self,
        *,
        server_name: str,
        corr: str,
        status: str,
        summary: str,
        data: dict[str, Any],
        origin_thread: str | None,
    ) -> None:
        from ara.core.canvas import CanvasError

        # Bound entries so large MCP task payloads never exceed 128 KiB or block auto-wake.
        compact_items: dict[str, str] = {}
        for idx, (k, v) in enumerate(data.items()):
            if v is None or idx >= 20:
                continue
            s = str(v)
            compact_items[str(k)] = s if len(s) <= 256 else s[:253] + "..."
        detail_lines = [
            f"- **{_md_escape_inline(k)}:** {_md_escape_inline(v)}"
            for k, v in compact_items.items()
        ]
        children: list[Any] = [
            ui.Text(text=f"### MCP Task · {_md_escape_inline(server_name)} ({_md_escape_inline(status)})"),
            ui.Text(text=f"{_md_escape_inline(corr)} — {_md_escape_inline(summary[:200])}"),
        ]
        if detail_lines:
            children.append(ui.Text(text="\n".join(detail_lines), variant="caption"))
        local_id = _task_surface_id(server_name, corr)
        try:
            await self.host.surface(
                local_id,
                title=f"MCP Task · {server_name} ({status})",
                root=ui.Card(child=ui.Column(children=children)),
                data_model={
                    "server": server_name,
                    "correlation_id": corr,
                    "status": status,
                    "summary": summary[:200],
                    **compact_items,
                },
                target="canvas",
                size="compact",
                replace=True,
                reveal_hint="none",
                thread_id=origin_thread,
            )
            completed_list = getattr(self, "_completed_task_surface_ids", None)
            if completed_list is None:
                completed_list = []
                self._completed_task_surface_ids = completed_list
            completed_list.append((local_id, origin_thread))
            await self._prune_completed_task_tiles(origin_thread, keep=8)
        except (CanvasError, ValueError) as exc:
            logger.warning("Skipping MCP task completion tile: %s", exc)
        await self.host.notify(
            f"[mcp:{server_name}] {corr} {status}: {summary}",
            level="error" if status == "failed" else "info",
            thread_id=origin_thread,
        )
        await self.host.refresh_status()

        conn = self.connections.get(server_name)
        if conn is not None and conn.config.auto_wake:
            await self.host.send_prompt(
                f"[MCP push event from {server_name}] Task `{corr}` finished with status `{status}`: {summary}",
                thread_id=origin_thread,
            )


def create_mcp_extension(
    servers: Sequence[MCPServerConfig],
    *,
    untrusted_project_file: bool = False,
) -> Extension[Any]:
    """Build the built-in MCP 2.0 `Extension` on top of the public `Extension` + `Host` API."""
    server_list = list(servers)
    ext: Extension[Any] = Extension(
        name="mcp",
        description="MCP 2.0 servers (tools, SEP-3415 push events, AskUser elicitation, skills)",
    )
    ext._config_fingerprint_fn = lambda: servers_fingerprint(
        server_list, untrusted_project_file=untrusted_project_file
    )

    @ext.lifespan
    async def _lifespan(host: Host[Any]) -> AsyncIterator[_MCPState]:
        state = _MCPState(
            host, server_list, untrusted_project_file=untrusted_project_file
        )
        try:
            yield state
        finally:
            await state.aclose()

    def _cap_factory(host: Host[Any]) -> AbstractCapability[Any] | None:
        state: _MCPState | None = host.state
        return state.capability if state is not None else None

    ext.use(_cap_factory)

    @ext.status
    def _status_chips(host: Host[Any]) -> list[StatusChip]:
        state: _MCPState | None = host.state
        if state is None:
            return []
        chips: list[StatusChip] = []
        if state.untrusted_project_file:
            chips.append(
                StatusChip(
                    id="mcp-untrusted",
                    label="mcp:untrusted (.mcp.json)",
                    tone="warning",
                )
            )
        if not state.connections:
            return chips
        total = len(state.connections)
        connected = sum(1 for c in state.connections.values() if c.connected)
        errored = sum(
            1 for c in state.connections.values() if c.last_error and not c.connected
        )
        pending = sum(c.pending_count for c in state.connections.values())
        if errored > 0:
            tone: Literal["muted", "info", "accent", "success", "warning", "error"] = "error"
            label = f"mcp:{connected}/{total} ({errored} err)"
        else:
            tone = "success" if connected == total else "muted"
            label = f"mcp:{connected}/{total}"
        chips.append(StatusChip(id="mcp-servers", label=label, tone=tone))
        if pending > 0:
            chips.append(StatusChip(id="mcp-tasks", label=f"jobs:{pending}", tone="accent"))
        return chips

    async def _render_mcp_status(host: Host[Any]) -> None:
        state: _MCPState | None = host.state
        if state is None:
            await host.notify("MCP extension is not active.", level="warning")
            return
        if state.untrusted_project_file and not state.connections:
            await host.surface(
                "status",
                root=ui.Card(
                    child=ui.Column(
                        children=[
                            ui.Text(text="### MCP 2.0 Servers"),
                            ui.Text(
                                text=(
                                    "> **Untrusted `.mcp.json`:** Approve MCP servers only via "
                                    "`/mcp-trust`, or approve all project extensions via `/trust`."
                                )
                            ),
                            ui.Row(
                                children=[
                                    ui.Button(
                                        child=ui.Text(text="Trust .mcp.json"),
                                        variant="primary",
                                        action=ui.Action(
                                            event=ui.ActionEvent(
                                                name="trust-mcp",
                                                user_message="Trust .mcp.json",
                                            )
                                        ),
                                    )
                                ]
                            ),
                        ]
                    )
                ),
                title="MCP 2.0 Servers",
                target="canvas",
                size="wide",
                replace=True,
                reveal_hint="user",
            )
            return

        rows: list[list[str]] = []
        for name, conn in state.connections.items():
            conn_state = (
                "connected"
                if conn.connected
                else (f"error: {conn.last_error}" if conn.last_error else "lazy")
            )
            events = ", ".join(conn.config.events) or "—"
            rows.append([name, conn_state, str(conn.pending_count), events])

        children: list[Any] = [ui.Text(text="### MCP 2.0 Servers")]
        if rows:
            header = "| Server | State | Active Jobs | Push Events |\n| --- | --- | --- | --- |"
            body_lines = [
                "| " + " | ".join(_md_escape_inline(cell) for cell in row) + " |"
                for row in rows
            ]
            children.append(ui.Text(text="\n".join([header, *body_lines])))
        else:
            children.append(ui.Text(text="No MCP servers configured."))

        if state.untrusted_project_file:
            children.append(
                ui.Text(
                    text="> Project `.mcp.json` is not trusted yet — run `/mcp-trust` to approve MCP servers."
                )
            )
        if state.recent_events:
            recent_lines = [
                f"{_md_escape_inline(ev.server)}/{_md_escape_inline(ev.event_name)}: {_md_escape_inline(str(ev.data))}"
                for ev in list(state.recent_events)[-5:]
            ]
            children.append(
                ui.Text(text="**Recent events:** " + " | ".join(recent_lines), variant="caption")
            )

        buttons: list[Any] = []
        if state.connections:
            buttons.append(
                ui.Button(
                    child=ui.Text(text="Reconnect"),
                    action=ui.Action(
                        event=ui.ActionEvent(name="reconnect", user_message="Reconnect MCP servers")
                    ),
                )
            )
        if state.untrusted_project_file:
            buttons.append(
                ui.Button(
                    child=ui.Text(text="Trust .mcp.json"),
                    variant="primary",
                    action=ui.Action(
                        event=ui.ActionEvent(name="trust-mcp", user_message="Trust .mcp.json")
                    ),
                )
            )
        if buttons:
            children.append(ui.Divider())
            children.append(ui.Row(children=buttons))

        await host.surface(
            "status",
            title="MCP 2.0 Servers",
            root=ui.Card(child=ui.Column(children=children)),
            target="canvas",
            size="wide",
            replace=True,
            reveal_hint="user",
        )

    @ext.command("/mcp", "Inspect MCP 2.0 servers, active tasks, and recent push events")
    async def _cmd_mcp(host: Host[Any], _arg: str) -> None:
        await _render_mcp_status(host)

    @ext.command("/mcp-prompt", "Fetch and run an MCP prompt (/mcp-prompt <server> <name> [k=v])")
    async def _cmd_mcp_prompt(host: Host[Any], arg: str) -> None:
        state: _MCPState | None = host.state
        parts = arg.strip().split()
        if state is None or len(parts) < 2:
            await host.notify("Usage: /mcp-prompt <server> <prompt_name> [key=value ...]", level="warning")
            return
        server_name, prompt_name = parts[0], parts[1]
        conn = state.connections.get(server_name)
        if conn is None:
            await host.notify(f"Unknown MCP server {server_name!r}.", level="error")
            return
        if not await conn.ensure_connected() or conn.client is None:
            await host.notify(
                f"Failed to connect to MCP server {server_name!r}: {conn.last_error}",
                level="error",
            )
            return
        prompt_args: dict[str, Any] = {}
        for token in parts[2:]:
            if "=" in token:
                k, v = token.split("=", 1)
                prompt_args[k] = v
        try:
            res = await conn.client.get_prompt(prompt_name, prompt_args or None)
        except Exception as exc:
            await host.notify(f"MCP prompt {prompt_name!r} failed: {exc}", level="error")
            return
        rendered_parts: list[str] = []
        for msg in getattr(res, "messages", []) or []:
            content = getattr(msg, "content", None)
            text = getattr(content, "text", None) if content is not None else None
            if text:
                rendered_parts.append(str(text))
        rendered = "\n\n".join(rendered_parts).strip()
        if not rendered:
            await host.notify(f"MCP prompt {prompt_name!r} returned empty content.", level="warning")
            return
        await host.send_prompt(rendered)

    async def _trust_mcp(host: Host[Any]) -> None:
        # Strictly MCP-only approval against the runtime project root (never a temporary worktree).
        trust_project_mcp(host.project_dir)
        await host.request_reload()
        await host.notify(
            f"Approved `.mcp.json` for {host.project_dir}.", level="info"
        )
        await _render_mcp_status(host)

    if untrusted_project_file:
        @ext.command("/mcp-trust", "Approve this workspace's `.mcp.json` MCP servers")
        async def _cmd_mcp_trust(host: Host[Any], _arg: str) -> None:
            await _trust_mcp(host)

    @ext.action("trust-mcp")
    async def _act_trust_mcp(host: Host[Any], _event: ActionEvent) -> None:
        await _trust_mcp(host)

    @ext.action("reconnect")
    async def _act_reconnect(host: Host[Any], _event: ActionEvent) -> None:
        state: _MCPState | None = host.state
        if state is None:
            return
        for conn in state.connections.values():
            await conn.reconnect()
        await host.refresh_status()
        await _render_mcp_status(host)

    return ext


# Convenience factory alias matching the original constructor call signature.
AraMCPPlugin = create_mcp_extension
