"""Persistent per-server MCP 2.0 connection owner task (`_ServerConnection`).

Zero eager `fastmcp` imports.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic_ai.toolsets import AbstractToolset, CombinedToolset

from ara.core.mcp_config import MCPServerConfig
from ara.core.mcp_credentials import McpCredentialsRequired
from ara.perf import measure_startup
from ara.telemetry import current_thread_id, log_event

if TYPE_CHECKING:
    import httpx2

    from ara.core.mcp_plugin import _MCPState

logger = logging.getLogger("ara.mcp.plugin")


class _ConnectionSetupError(RuntimeError):
    """An MCP setup error whose text is safe for projection and telemetry."""


def _credential_http_client(
    *, headers: dict[str, str] | None = None, auth: httpx2.Auth | None = None,
    timeout: httpx2.Timeout | None = None, **_options: Any,
) -> httpx2.AsyncClient:
    import httpx2

    from ara.providers._http import create_async_http_client

    client = create_async_http_client(headers=headers, auth=auth, timeout=timeout or httpx2.Timeout(30, read=300))
    client.follow_redirects = False

    async def reject_redirect(response: httpx2.Response) -> None:
        # The MCP SDK also follows same-origin redirects independently of the HTTP client.
        if response.has_redirect_location:
            raise _ConnectionSetupError("MCP HTTP redirects are disabled for credential-bearing servers.")

    client.event_hooks.setdefault("response", []).append(reject_redirect)
    return client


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
        self.tool_generation = 0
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
    def prefix_tools(self) -> bool:
        return self._prefix_tools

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

    def raw_tool_name(self, exposed_name: str) -> str:
        """Strip this server's tool prefix when multi-server prefixing is enabled."""
        prefix = f"{self.config.name}_"
        if self._prefix_tools and exposed_name.startswith(prefix):
            return exposed_name.removeprefix(prefix)
        return exposed_name

    def push_active_call_thread(self, thread_id: str) -> None:
        self._active_call_threads.append(thread_id)

    def pop_active_call_thread(self, thread_id: str) -> None:
        try:
            self._active_call_threads.remove(thread_id)
        except ValueError:
            pass

    def _resolve_elicitation_thread(self) -> str | None:
        tid = current_thread_id()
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
                    try:
                        await self._start_owner_task()
                    except (McpCredentialsRequired, _ConnectionSetupError):
                        raise
                    except Exception:
                        raise _ConnectionSetupError("MCP server connection failed.") from None
                return True
            except asyncio.CancelledError:
                raise
            except (McpCredentialsRequired, _ConnectionSetupError) as exc:
                self.last_error = str(exc)
                log_event(
                    logger,
                    logging.WARNING,
                    self.last_error,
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
                self.tool_generation += 1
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

    def _build_transport(self) -> Any:
        cfg = self.config
        env, headers = cfg.connection_credentials()
        from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

        if cfg.server is not None:
            return cfg.server
        if cfg.url:
            return StreamableHttpTransport(
                url=cfg.url,
                headers=headers or None,
                httpx_client_factory=_credential_http_client if headers else None,
            )
        if cfg.command:
            return StdioTransport(
                command=cfg.command,
                args=list(cfg.args),
                env=env,
                cwd=cfg.cwd,
                keep_alive=False,
                log_file=Path(os.devnull) if cfg.managed_secrets else None,
            )
        raise _ConnectionSetupError("MCP server must configure `command`, `url`, or `server`.")

    async def _enter_stack(self, stack: AsyncExitStack) -> Any:
        cfg = self.config
        try:
            from fastmcp import Client
            from pydantic_ai.mcp import MCPToolset
        except ImportError:
            raise _ConnectionSetupError(
                "MCP 2.0 support requires the `mcp` extra (`uv sync --extra mcp`)."
            ) from None

        transport = self._build_transport()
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

        skills_cap, res_prompts_cap = await self._add_remote_capabilities(client, toolsets_to_combine)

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

    async def _add_remote_capabilities(
        self, client: Any, toolsets_to_combine: list[AbstractToolset[Any]],
    ) -> tuple[Any, Any]:
        cfg = self.config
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

        return skills_cap, res_prompts_cap

    async def disconnect(self) -> None:
        """Stop the connection owner task so the next call re-establishes lazily."""
        await self._stop_owner_task()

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
