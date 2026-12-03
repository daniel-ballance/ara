"""UI-framework-free MCP 2.0 Core Plugin (`AraMCPPlugin`) for `ara-core`.

Discovers MCP servers from `~/.config/ara/mcp.json` (always trusted) and
`<workspace>/.mcp.json` (gated on workspace trust via `ARA_TRUST_PROJECT_MCP=1`,
`trust_project_mcp = true` in `.ara.toml`/`config.toml`, or `/mcp-trust`), and
wires all four MCP 2.0 extension shims cleanly into `AraRuntime`:

  - `MCPToolset` (tools + `outputSchema` + `ToolAnnotations`)
  - `make_ask_user_elicitation_handler` (`ctx.elicit()` -> Ara `AskUser`)
  - `MCPEventSubscriber` + `MCPTaskEventBridge` (SEP-3415 zero-poll push + live A2UI progress cards)
  - `MCPSkillsCapability` (`io.modelcontextprotocol/skills` + skill catalog instructions)
  - `MCPResourcesAndPromptsCapability` (MCP resources/templates & prompts)

Zero UI toolkit imports and zero eager `fastmcp` imports when no MCP servers
are configured.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ag_ui.core import ActivitySnapshotEvent, CustomEvent
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, ToolsetTool
from pydantic_core import from_json, to_json

from ara.core.a2ui import StatusChip
from ara.core.plugins import AraPlugin, PluginContext, SlashCommand
from ara.perf import measure_startup
from ara.settings import get_settings
from ara.telemetry import log_event, otel_active, set_current_span_attributes

logger = logging.getLogger("ara.mcp.plugin")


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


class _RecentEventRecord(BaseModel):
    server: str
    event_name: str
    event_id: str
    data: dict[str, Any] = Field(default_factory=dict)


def _trusted_workspaces_path() -> Path:
    return get_settings().resolved_config_dir / "trusted_mcp.json"


def is_project_mcp_trusted(workspace_dir: Path) -> bool:
    """Return True if project-local `<workspace>/.mcp.json` execution is approved."""
    if get_settings().trust_project_mcp:
        return True
    trust_file = _trusted_workspaces_path()
    if not trust_file.is_file():
        return False
    try:
        data = from_json(trust_file.read_bytes())
    except Exception:
        return False
    if not isinstance(data, list):
        return False
    resolved = str(workspace_dir.resolve())
    return resolved in {str(x) for x in data}


def trust_project_mcp(workspace_dir: Path) -> None:
    """Persist workspace approval for `<workspace>/.mcp.json`."""
    trust_file = _trusted_workspaces_path()
    trust_file.parent.mkdir(parents=True, exist_ok=True)
    existing: list[str] = []
    if trust_file.is_file():
        try:
            raw = from_json(trust_file.read_bytes())
            if isinstance(raw, list):
                existing = [str(x) for x in raw]
        except Exception:
            pass
    resolved = str(workspace_dir.resolve())
    if resolved not in existing:
        existing.append(resolved)
    tmp = trust_file.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(to_json(existing))
    os.replace(tmp, trust_file)


def has_untrusted_project_mcp(workspace_dir: Path) -> bool:
    """Return True if `<workspace>/.mcp.json` exists with servers but is not yet trusted."""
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
    candidates: list[Path] = [get_settings().resolved_config_dir / "mcp.json"]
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


class _ServerConnection:
    """Manages one persistent `fastmcp.Client` + SEP-3415 subscribers for an MCP server."""

    def __init__(
        self,
        config: MCPServerConfig,
        plugin: AraMCPPlugin,
        *,
        prefix_tools: bool = False,
    ) -> None:
        self.config = config
        self._plugin = plugin
        self._prefix_tools = prefix_tools
        self._lock = asyncio.Lock()
        self._stack: AsyncExitStack | None = None
        self.client: Any | None = None
        self.toolset: AbstractToolset[Any] | None = None
        self.subscribers: dict[str, Any] = {}
        self.task_bridge: Any | None = None
        self.skills_cap: Any | None = None
        self.res_prompts_cap: Any | None = None
        self.connected: bool = False
        self.last_error: str | None = None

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

    async def ensure_connected(self) -> bool:
        """Connect lazily, returning False (and recording `last_error`) on failure."""
        if self.connected and self.client is not None:
            return True
        async with self._lock:
            if self.connected and self.client is not None:
                return True
            try:
                transport = self.transport_kind
                with measure_startup(
                    "mcp.connect", logger, attributes={"ara.mcp.transport": transport},
                    transport=transport,
                ):
                    await self._connect_locked()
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
                self._plugin._publish_status()
                return False

    async def _connect_locked(self) -> None:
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
        runtime = self._plugin.runtime
        if cfg.enable_elicitation and runtime is not None and getattr(runtime, "_enable_ask_user", True):
            from ara._shims.mcp.elicitation import make_ask_user_elicitation_handler

            elicitation_handler = make_ask_user_elicitation_handler(runtime._answer_ask_user)

        client_kwargs: dict[str, Any] = {}
        if extensions:
            client_kwargs["extensions"] = extensions
        if elicitation_handler is not None:
            client_kwargs["elicitation_handler"] = elicitation_handler
        if cfg.legacy_mode:
            client_kwargs["mode"] = "legacy"

        stack = AsyncExitStack()
        client: Any | None = None
        try:
            client = Client(transport, **client_kwargs)
            await stack.enter_async_context(client)

            subscribers: dict[str, Any] = {}
            if cfg.events:
                from ara._shims.mcp.events import MCPEventSubscriber

                for ev_name in cfg.events:
                    sub = MCPEventSubscriber(client, event_name=ev_name, delivery="push")
                    sub.add_callback(
                        lambda occ, _ev=ev_name: self._plugin._on_push_event(cfg.name, _ev, occ)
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
                    on_wake=lambda occ, _s=cfg.name: self._plugin._on_task_wake(_s, occ),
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
                    from ara._shims.mcp.resources_prompts import (
                        MCPResourcesAndPromptsCapability,
                    )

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

            self._stack = stack
            self.client = client
            self.subscribers = subscribers
            self.task_bridge = task_bridge
            self.skills_cap = skills_cap
            self.res_prompts_cap = res_prompts_cap
            self.toolset = combined
            self.connected = True
            self.last_error = None
            self._plugin._publish_status()
        except BaseException:
            # Cancellation-safe teardown of partially initialized subscribers/clients.
            try:
                await asyncio.shield(stack.aclose())
            except Exception:
                pass
            if client is not None and hasattr(client, "close"):
                try:
                    await asyncio.shield(client.close())
                except Exception:
                    pass
            raise

    async def aclose(self) -> None:
        async with self._lock:
            stack = self._stack
            client = self.client
            self._stack = None
            self.client = None
            self.toolset = None
            self.subscribers.clear()
            self.task_bridge = None
            self.skills_cap = None
            self.res_prompts_cap = None
            self.connected = False
            if stack is not None:
                try:
                    await stack.aclose()
                except Exception:
                    pass
            if client is not None and hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass


class _PersistentMCPToolset(AbstractToolset[Any]):
    """Delegates to a warm `_ServerConnection` without crashing turns on broken servers."""

    def __init__(self, conn: _ServerConnection, plugin: AraMCPPlugin) -> None:
        self._conn = conn
        self._plugin = plugin

    @property
    def id(self) -> str:
        return f"ara_mcp_{self._conn.config.name}"

    async def __aenter__(self) -> _PersistentMCPToolset:
        await self._conn.ensure_connected()
        return self

    async def __aexit__(self, *_: object) -> None:
        # Intentionally keep the client & SEP-3415 push subscribers alive across turns.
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
            self._conn.connected = False
            self._plugin._publish_status()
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
        # Match bare or prefixed task tool name (`<server>_<tool>`).
        matched_task_tool = _match_task_tool_name(name, self._conn.config.task_tools)
        if otel_active():
            set_current_span_attributes({
                "ara.mcp.transport": self._conn.transport_kind,
                "ara.mcp.task_mode": (
                    self._conn.config.task_mode
                    if matched_task_tool is not None and self._conn.task_bridge is not None
                    else "direct"
                ),
            })
        origin_thread_id = getattr(self._plugin.runtime, "thread_id", None)
        result = await self._conn.toolset.call_tool(name, tool_args, ctx, tool)

        if (
            self._conn.config.task_mode == "fire_and_wake"
            and matched_task_tool is not None
            and isinstance(result, dict)
            and result.get("submitted") is True
        ):
            corr = str(result.get("correlation_id") or result.get("task_id") or "job")
            if origin_thread_id:
                self._plugin._task_threads[(self._conn.config.name, corr)] = origin_thread_id
            self._plugin._emit_task_started_surface(
                self._conn.config.name,
                tool_name=matched_task_tool,
                handle=result,
            )
        return result


def _match_task_tool_name(name: str, task_tools: Sequence[str]) -> str | None:
    if name in task_tools:
        return name
    for target in task_tools:
        if name.endswith(f"_{target}") or name.endswith(f":{target}"):
            return target
    return None


@dataclass
class _MCPCapability(AbstractCapability[Any]):
    """Exposes all configured MCP 2.0 servers (tools + skill catalog instructions)."""

    plugin: AraMCPPlugin
    _toolset: AbstractToolset[Any] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        per_server: list[AbstractToolset[Any]] = [
            _PersistentMCPToolset(conn, self.plugin)
            for conn in self.plugin._connections.values()
        ]
        self._toolset = (
            per_server[0] if len(per_server) == 1 else CombinedToolset(per_server)
        )

    def get_toolset(self) -> AbstractToolset[Any] | None:
        return self._toolset if self.plugin._connections else None

    def get_instructions(self) -> Any:
        def _build(_ctx: Any) -> str | None:
            blocks: list[str] = []
            for _server_name, conn in sorted(self.plugin._connections.items()):
                if conn.skills_cap is not None:
                    inst_fn = conn.skills_cap.get_instructions()
                    text = inst_fn(_ctx) if callable(inst_fn) else inst_fn
                    if isinstance(text, str) and text.strip():
                        blocks.append(text.strip())
            return "\n\n".join(blocks) if blocks else None

        return _build


class AraMCPPlugin(AraPlugin):
    """Portable Core Plugin wiring MCP 2.0 servers, Tasks+Events push, Elicitation, and Skills."""

    name = "mcp"
    description = "MCP 2.0 servers (tools, SEP-3415 push events, AskUser elicitation, skills)"

    def __init__(
        self,
        servers: Sequence[MCPServerConfig],
        *,
        untrusted_project_file: bool = False,
    ) -> None:
        self._configs = list(servers)
        self._untrusted_project_file = untrusted_project_file
        prefix_tools = len(self._configs) > 1
        self._connections: dict[str, _ServerConnection] = {
            cfg.name: _ServerConnection(cfg, self, prefix_tools=prefix_tools)
            for cfg in self._configs
        }
        self._runtime: Any | None = None
        self.recent_events: deque[_RecentEventRecord] = deque(maxlen=50)
        self._task_threads: dict[tuple[str, str], str] = {}
        self._capability = _MCPCapability(plugin=self) if self._connections else None

    @property
    def runtime(self) -> Any | None:
        return self._runtime

    def on_attach(self, runtime: Any) -> None:
        self._runtime = runtime

    async def aclose(self) -> None:
        for conn in self._connections.values():
            try:
                await conn.aclose()
            except Exception:
                pass

    def capabilities(self) -> Sequence[AbstractCapability[Any]]:
        return (self._capability,) if self._capability is not None else ()

    def status_chips(self) -> Sequence[StatusChip]:
        chips: list[StatusChip] = []
        if self._untrusted_project_file:
            chips.append(
                StatusChip(
                    id="mcp-untrusted",
                    label="mcp:untrusted (.mcp.json)",
                    tone="warning",
                )
            )
        if not self._connections:
            return chips

        total = len(self._connections)
        connected = sum(1 for c in self._connections.values() if c.connected)
        errored = sum(1 for c in self._connections.values() if c.last_error and not c.connected)
        pending = sum(c.pending_count for c in self._connections.values())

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

    def commands(self) -> Sequence[SlashCommand]:
        cmds = [
            SlashCommand(
                name="/mcp",
                description="Inspect MCP 2.0 servers, active tasks, and recent push events",
                handler=self._cmd_mcp,
            ),
            SlashCommand(
                name="/mcp-prompt",
                description="Fetch and run an MCP prompt (/mcp-prompt <server> <name> [k=v])",
                handler=self._cmd_mcp_prompt,
            ),
        ]
        if self._untrusted_project_file:
            cmds.append(
                SlashCommand(
                    name="/mcp-trust",
                    description="Approve this workspace's `.mcp.json` servers",
                    handler=self._cmd_mcp_trust,
                )
            )
        return cmds

    def _publish_status(self) -> None:
        if self._runtime is not None:
            self._runtime.publish_event(self._runtime.status_snapshot_event())

    def _emit_task_started_surface(
        self, server_name: str, *, tool_name: str, handle: dict[str, Any]
    ) -> None:
        if self._runtime is None:
            return
        corr = str(handle.get("correlation_id") or handle.get("task_id") or "job")
        surface_id = f"mcp-task-{server_name}-{corr}"
        self._runtime.publish_event(
            ActivitySnapshotEvent(
                message_id=surface_id,
                activity_type="a2ui",
                content={
                    "title": f"MCP Task · {server_name}/{tool_name}",
                    "components": [
                        {
                            "type": "progress",
                            "label": f"{corr} (running — waiting for push event)",
                            "value": 0.25,
                        },
                        {
                            "type": "kv",
                            "items": {
                                "server": server_name,
                                "correlation_id": corr,
                                "status": "running",
                            },
                        },
                    ],
                },
                replace=True,
            )
        )
        self._publish_status()

    def _on_push_event(self, server_name: str, event_name: str, occ: Any) -> None:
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

    def _on_task_wake(self, server_name: str, occ: Any) -> None:
        data = dict(getattr(occ, "data", {}) or {})
        corr = str(data.get("job_id") or data.get("correlation_id") or getattr(occ, "event_id", "job"))
        status = str(data.get("status") or "completed")
        summary = str(data.get("summary") or data.get("error") or status)
        surface_id = f"mcp-task-{server_name}-{corr}"

        origin_thread = self._task_threads.pop((server_name, corr), None)
        current_thread = getattr(self._runtime, "thread_id", None) if self._runtime else None

        if self._runtime is not None:
            self._runtime.publish_event(
                ActivitySnapshotEvent(
                    message_id=surface_id,
                    activity_type="a2ui",
                    content={
                        "title": f"MCP Task · {server_name} ({status})",
                        "components": [
                            {
                                "type": "progress",
                                "label": f"{corr} — {summary}",
                                "value": 1.0,
                            },
                            {
                                "type": "kv",
                                "items": {k: str(v) for k, v in data.items() if v is not None},
                            },
                        ],
                    },
                    replace=True,
                )
            )
            self._runtime.publish_event(
                CustomEvent(
                    name="ara.notice",
                    value={
                        "text": f"[mcp:{server_name}] {corr} {status}: {summary}",
                        "level": "error" if status == "failed" else "info",
                    },
                )
            )
            self._publish_status()

            conn = self._connections.get(server_name)
            # Only wake the active session if it is still the originating conversation.
            same_session = origin_thread is None or origin_thread == current_thread
            if conn is not None and conn.config.auto_wake and same_session:
                self._runtime.trigger_wakeup(
                    f"[MCP push event from {server_name}] Task `{corr}` finished with status `{status}`: {summary}"
                )

    async def _cmd_mcp(self, ctx: PluginContext, _arg: str) -> None:
        if self._untrusted_project_file and not self._connections:
            await ctx.notify(
                "Found untrusted `.mcp.json` in this workspace. Run `/mcp-trust` or set `ARA_TRUST_PROJECT_MCP=1` to enable its servers.",
                level="warning",
            )
            return

        rows: list[list[str]] = []
        for name, conn in self._connections.items():
            state = "connected" if conn.connected else (f"error: {conn.last_error}" if conn.last_error else "lazy")
            events = ", ".join(conn.config.events) or "—"
            rows.append([name, state, str(conn.pending_count), events])

        components: list[dict[str, Any]] = [
            {
                "type": "table",
                "headers": ["Server", "State", "Active Jobs", "Push Events"],
                "rows": rows,
            }
        ]
        if self._untrusted_project_file:
            components.append(
                {
                    "type": "callout",
                    "tone": "warning",
                    "text": "Project `.mcp.json` is not trusted yet — run `/mcp-trust` to approve it.",
                }
            )
        if self.recent_events:
            recent_lines = [
                f"{ev.server}/{ev.event_name}: {ev.data}"
                for ev in list(self.recent_events)[-5:]
            ]
            components.append(
                {
                    "type": "kv",
                    "items": {"recent_events": " | ".join(recent_lines)},
                }
            )
        await ctx.emit_surface(
            "mcp-status",
            title="MCP 2.0 Servers",
            components=components,
            replace=True,
        )

    async def _cmd_mcp_trust(self, ctx: PluginContext, _arg: str) -> None:
        trust_project_mcp(ctx.workspace_dir)
        self._untrusted_project_file = False
        new_configs = load_mcp_server_configs(ctx.workspace_dir, trust_project=True)
        prefix_tools = len(new_configs) > 1
        for cfg in new_configs:
            if cfg.name not in self._connections:
                self._connections[cfg.name] = _ServerConnection(
                    cfg, self, prefix_tools=prefix_tools
                )
        if self._connections:
            self._capability = _MCPCapability(plugin=self)
        await ctx.notify(
            f"Approved `.mcp.json` for {ctx.workspace_dir.name} ({len(self._connections)} servers ready)."
        )
        await ctx.publish_status()

    async def _cmd_mcp_prompt(self, ctx: PluginContext, arg: str) -> None:
        tokens = arg.strip().split()
        if len(tokens) < 2:
            await ctx.notify("Usage: /mcp-prompt <server> <prompt_name> [key=value ...]", level="warning")
            return
        server_name, prompt_name, *kv_args = tokens
        conn = self._connections.get(server_name)
        if conn is None:
            await ctx.notify(f"Unknown MCP server: {server_name}", level="error")
            return
        if not await conn.ensure_connected() or conn.client is None:
            await ctx.notify(f"MCP server {server_name} unavailable: {conn.last_error}", level="error")
            return
        parsed_args: dict[str, str] = {}
        for item in kv_args:
            if "=" in item:
                k, _, v = item.partition("=")
                parsed_args[k.strip()] = v.strip()
        result = await conn.client.get_prompt(prompt_name, parsed_args or None)
        rendered_parts: list[str] = []
        for msg in getattr(result, "messages", ()) or ():
            content = getattr(msg, "content", None)
            text = getattr(content, "text", None)
            if isinstance(text, str) and text.strip():
                rendered_parts.append(text.strip())
        if not rendered_parts:
            await ctx.notify(f"Prompt `{prompt_name}` returned no text.", level="warning")
            return
        await ctx.send_prompt("\n\n".join(rendered_parts))
