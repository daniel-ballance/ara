"""SHIM(pydantic-ai-pax): Pax plugin uniting Ara's quarantined MCP 2.0 extension shims.

Why this shim exists:
  Pax's built-in `pydantic_ai_pax.mcp` plugin connects MCP tools and handles
  OAuth, but does not yet wire:
    1. SEP-3415 `EventsExtension` push subscriptions -> `host.submit_prompt(...)`
       wakeups & status bar indicators (`events.py`)
    2. Non-blocking or zero-poll `TasksExtension` + `EventsExtension` handoff
       (`MCPTaskEventBridge` in `events.py`)
    3. `ctx.elicit()` -> Pax's inline `AskUser` answerer (`elicitation.py`)
    4. `io.modelcontextprotocol/skills` discovery (`skills.py`)
    5. MCP resources & prompts surfacing + `/mcp-prompt` command (`resources_prompts.py`)

How to enable in Ara:
  Add `"mcp_extensions"` (or a `{id: "mcp_extensions", settings: {...}}` mapping)
  to `metadata.pax_plugins` in an agent YAML or `ARA_PAX_PLUGINS` / `.ara.toml`.

Remove when:
  `pydantic_ai_pax.mcp` supports SEP-3415 Events push wakeups, elicitation,
  MCP Skills, and MCP Resources/Prompts natively.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.capabilities import AbstractCapability, Toolset
from pydantic_ai_pax.commands import Command
from pydantic_ai_pax.plugins import Plugin, SessionEnd, SessionStart


class MCPExtensionServerConfig(BaseModel):
    """Declarative config for one MCP 2.0 server managed by `AraMCPExtensionsPlugin`."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="Short identifier for this MCP server.")
    url: str | None = Field(
        default=None,
        description="Streamable HTTP endpoint URL (e.g. `http://127.0.0.1:8765/mcp`).",
    )
    command: str | None = Field(
        default=None,
        description="Stdio executable (e.g. `uv`). Mutually exclusive with `url`.",
    )
    args: list[str] = Field(
        default_factory=list,
        description="Stdio command arguments (e.g. `['run', 'ara-mcp-workbench']`).",
    )
    events: list[str] = Field(
        default_factory=list,
        description="SEP-3415 event names to subscribe to with push delivery (e.g. `['job.completed']`).",
    )
    task_tools: list[str] = Field(
        default_factory=list,
        description="Task-enabled tool names to bridge through `MCPTaskEventBridge` (e.g. `['run_job']`).",
    )
    task_mode: Literal["wait", "fire_and_wake"] = Field(
        default="fire_and_wake",
        description="`fire_and_wake` returns immediately & wakes Pax on push; `wait` suspends via external_events.",
    )
    correlation_arg: str = "job_id"
    correlation_event_key: str = "job_id"
    enable_skills: bool = True
    enable_resources_prompts: bool = True
    wake_on_event: bool = True


class MCPExtensionsPluginSettings(BaseModel):
    """Settings schema accepted by Pax's plugin loader for `AraMCPExtensionsPlugin`."""

    model_config = ConfigDict(extra="forbid")

    servers: list[MCPExtensionServerConfig] = Field(default_factory=list)


@dataclass
class _ConnectedExtensionServer:
    config: MCPExtensionServerConfig
    client: Any
    subscribers: list[Any] = field(default_factory=list)
    bridge: Any | None = None
    skills_cap: Any | None = None
    resources_cap: Any | None = None


def _build_client_transport(cfg: MCPExtensionServerConfig) -> Any:
    """Resolve a `MCPExtensionServerConfig` into a FastMCP transport target."""
    if cfg.url:
        return cfg.url
    if cfg.command:
        from fastmcp.client.transports import StdioTransport

        return StdioTransport(command=cfg.command, args=cfg.args)
    raise ValueError(f"MCP server {cfg.name!r} must define either `url` or `command`.")


class AraMCPExtensionsPlugin(Plugin[MCPExtensionsPluginSettings]):
    """Pax plugin wiring Ara's quarantined MCP 2.0 extension shims into live sessions."""

    def __init__(
        self,
        host: Any,
        settings: MCPExtensionsPluginSettings | None = None,
    ) -> None:
        super().__init__(host, settings or MCPExtensionsPluginSettings())
        self._stack: AsyncExitStack | None = None
        self._connected: dict[str, _ConnectedExtensionServer] = {}
        self._recent_events: list[tuple[str, str, dict[str, Any]]] = []

    def _make_wake_handler(self, server_name: str, event_name: str) -> Callable[[Any], None]:
        def _on_event(occ: Any) -> None:
            data = dict(getattr(occ, "data", {}) or {})
            self._recent_events.append((server_name, event_name, data))
            if len(self._recent_events) > 50:
                self._recent_events.pop(0)
            payload = json.dumps(data, ensure_ascii=False)
            self.host.submit_prompt(
                f"[MCP push event `{server_name}/{event_name}` (id={occ.event_id})]:\n{payload}"
            )

        return _on_event

    async def on_session_start(self, event: SessionStart) -> None:
        del event
        if not self.settings.servers:
            return
        try:
            from fastmcp import Client
            from fastmcp.skills.client import SkillsClientExtension
            from fastmcp_events import EventsClientExtension
            from pydantic_ai.mcp import MCPToolset
            from pydantic_ai_pax.builtin_plugins.ask_user_menu import TerminalAnswerer

            from ara._shims.mcp.elicitation import make_ask_user_elicitation_handler
            from ara._shims.mcp.events import MCPEventSubscriber, MCPTaskEventBridge
            from ara._shims.mcp.resources_prompts import MCPResourcesAndPromptsCapability
            from ara._shims.mcp.skills import MCPSkillsCapability
        except ImportError:
            return

        stack = AsyncExitStack()
        self._stack = stack

        elicitation_handler = None
        if getattr(self.host, "console", None) is not None and self.host.console.is_terminal:
            answerer = TerminalAnswerer(
                full_screen=self.host.full_screen,
                console=self.host.console,
            )
            elicitation_handler = make_ask_user_elicitation_handler(answerer)

        for cfg in self.settings.servers:
            extensions: list[Any] = [EventsClientExtension()]
            if cfg.enable_skills:
                extensions.append(SkillsClientExtension())

            client = Client(
                _build_client_transport(cfg),
                extensions=extensions,
                elicitation_handler=elicitation_handler,
            )
            await stack.enter_async_context(client)

            connected = _ConnectedExtensionServer(config=cfg, client=client)

            primary_subscriber = None
            for idx, ev_name in enumerate(cfg.events):
                sub = MCPEventSubscriber(client, event_name=ev_name, delivery="push")
                # In `wait` mode, `MCPTaskEventBridge` consumes the primary event
                # inline via `external_events` instead of submitting a follow-up prompt.
                is_wait_primary = idx == 0 and bool(cfg.task_tools) and cfg.task_mode == "wait"
                if cfg.wake_on_event and not is_wait_primary:
                    sub.add_callback(self._make_wake_handler(cfg.name, ev_name))
                await stack.enter_async_context(sub)
                connected.subscribers.append(sub)
                if primary_subscriber is None:
                    primary_subscriber = sub

            if cfg.task_tools and primary_subscriber is not None:
                raw_toolset = MCPToolset(client, id=f"mcp_ext_tools_{cfg.name}")
                connected.bridge = MCPTaskEventBridge(
                    wrapped=raw_toolset,
                    client=client,
                    subscriber=primary_subscriber,
                    task_tools=frozenset(cfg.task_tools),
                    mode=cfg.task_mode,
                    correlation_arg=cfg.correlation_arg,
                    correlation_event_key=cfg.correlation_event_key,
                    # Wakeups are already registered once on `primary_subscriber` above.
                    on_wake=None,
                )

            if cfg.enable_skills:
                connected.skills_cap = MCPSkillsCapability(server_name=cfg.name, client=client)

            if cfg.enable_resources_prompts:
                connected.resources_cap = MCPResourcesAndPromptsCapability(
                    server_name=cfg.name, client=client
                )

            self._connected[cfg.name] = connected

    async def on_session_end(self, event: SessionEnd) -> None:
        del event
        self._connected.clear()
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None

    def get_capabilities(self) -> Sequence[AbstractCapability[Any]]:
        caps: list[AbstractCapability[Any]] = []
        for conn in self._connected.values():
            if conn.bridge is not None:
                caps.append(Toolset(conn.bridge))
            if conn.skills_cap is not None:
                caps.append(conn.skills_cap)
            if conn.resources_cap is not None:
                caps.append(conn.resources_cap)
        return tuple(caps)

    def get_status_segments(self) -> Sequence[Callable[[], str]]:
        def _status() -> str:
            if not self._connected:
                return ""
            active_subs = sum(
                1 for c in self._connected.values() for s in c.subscribers if s.running
            )
            running_tasks = sum(
                len(c.bridge.pending_tasks)
                for c in self._connected.values()
                if c.bridge is not None
            )
            parts: list[str] = []
            if active_subs:
                parts.append(f"mcp-events:{active_subs}")
            if running_tasks:
                parts.append(f"mcp-tasks:{running_tasks}")
            return " ".join(parts)

        return (_status,)

    def get_commands(self) -> Sequence[Command]:
        async def _mcp_events(_args: list[str]) -> str:
            if not self._connected:
                return "No MCP extension servers connected."
            lines: list[str] = []
            for name, conn in self._connected.items():
                sub_names = [f"{s.event_name}({'live' if s.running else 'stopped'})" for s in conn.subscribers]
                pending = len(conn.bridge.pending_tasks) if conn.bridge is not None else 0
                lines.append(f"- {name}: subs={sub_names or ['none']}, pending_tasks={pending}")
            if self._recent_events:
                lines.append("Recent push events:")
                for srv, ev, data in self._recent_events[-5:]:
                    lines.append(f"  * {srv}/{ev}: {json.dumps(data, ensure_ascii=False)}")
            return "\n".join(lines)

        async def _mcp_prompt(args: list[str]) -> str:
            if len(args) < 2:
                return "Usage: /mcp-prompt <server> <prompt_name> [json_args]"
            server_name, prompt_name = args[0], args[1]
            conn = self._connected.get(server_name)
            if conn is None:
                available = ", ".join(self._connected) or "(none)"
                return f"Unknown MCP server {server_name!r}. Connected: {available}."
            prompt_args = json.loads(args[2]) if len(args) >= 3 else {}
            res = await conn.client.get_prompt(prompt_name, prompt_args)
            text_parts = [
                getattr(getattr(m, "content", None), "text", str(getattr(m, "content", "")))
                for m in (getattr(res, "messages", None) or ())
            ]
            combined = "\n\n".join(p for p in text_parts if p)
            if combined:
                self.host.submit_prompt(combined)
            return ""

        return (
            Command(
                name="mcp-events",
                description="Show active SEP-3415 MCP push event subscriptions and pending tasks",
                handler=_mcp_events,
            ),
            Command(
                name="mcp-prompt",
                description="Render an MCP prompt template and submit it: /mcp-prompt <server> <name>",
                handler=_mcp_prompt,
            ),
        )
