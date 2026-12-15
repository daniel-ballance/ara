"""Persistent per-server MCP 2.0 connection owner task (`ServerConnection`).

Zero eager `fastmcp` imports.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from collections.abc import Callable
from contextlib import AsyncExitStack
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic_ai.toolsets import AbstractToolset, CombinedToolset

from ara.core.mcp_config import MCPServerConfig
from ara.core.mcp_credentials import McpCredentialsRequired
from ara.perf import measure_startup
from ara.telemetry import current_thread_id, log_event

if TYPE_CHECKING:
    import httpx2

    from ara.core.mcp_plugin import MCPState

logger = logging.getLogger("ara.mcp.plugin")

McpErrorCode = Literal[
    "credentials_required", "connection_failed", "timeout", "http_error", "tool_discovery_failed", "error",
]

_ERROR_DETAILS: dict[McpErrorCode, str] = {
    "credentials_required": "Credentials required for managed MCP server",
    "connection_failed": "Could not connect to the MCP server. Check its address or launch command.",
    "timeout": "The MCP server did not respond in time.",
    "http_error": "The MCP endpoint returned an HTTP error. Check its URL and credentials.",
    "tool_discovery_failed": "Connected to the MCP server but could not list its tools.",
    "error": "MCP server setup failed. Check the server configuration.",
}


class _ConnectionSetupError(RuntimeError):
    """An MCP setup error whose text is safe for projection and telemetry."""

    def __init__(self, code: McpErrorCode = "error", detail: str | None = None) -> None:
        super().__init__(detail or _ERROR_DETAILS[code])
        self.code = code


def _setup_error(exc: Exception, default: McpErrorCode) -> _ConnectionSetupError:
    import httpx2
    from mcp.shared.exceptions import MCPError
    from mcp_types import REQUEST_TIMEOUT

    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending:
        error = pending.pop()
        if id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, _ConnectionSetupError):
            return error
        if isinstance(error, (TimeoutError, httpx2.TimeoutException)) or (
            isinstance(error, MCPError) and error.code == REQUEST_TIMEOUT
        ):
            return _ConnectionSetupError("timeout")
        if isinstance(error, httpx2.HTTPStatusError):
            return _ConnectionSetupError("http_error")
        if isinstance(error, BaseExceptionGroup):
            pending.extend(error.exceptions)
        cause = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
        if cause is not None:
            pending.append(cause)
    return _ConnectionSetupError(default)


def _mcp_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
    *,
    follow_redirects: bool = True,
    protect_credentials: bool,
    report_http_status: Callable[[int], None],
    **_options: Any,
) -> httpx2.AsyncClient:
    import httpx2

    from ara.providers._http import create_async_http_client

    client = create_async_http_client(headers=headers, auth=auth, timeout=timeout or httpx2.Timeout(30, read=300))
    client.follow_redirects = follow_redirects and not protect_credentials

    async def observe_response(response: httpx2.Response) -> None:
        # The SDK can reduce a transport status to a generic JSON-RPC error.
        if response.request.method == "POST":
            report_http_status(response.status_code)
        # The MCP SDK also follows same-origin redirects independently of the HTTP client.
        if protect_credentials and response.has_redirect_location:
            raise _ConnectionSetupError("http_error", "MCP HTTP redirects are disabled for credential-bearing servers.")

    client.event_hooks.setdefault("response", []).append(observe_response)
    return client


class ServerConnection:
    """Manages one persistent `fastmcp.Client` + SEP-3415 subscribers in a dedicated owner task.

    Entering and closing the `AsyncExitStack` inside the same clean-context task
    satisfies `anyio` cancel-scope affinity cleanly without serializing concurrent
    tool calls or elicitations.
    """

    def __init__(
        self,
        config: MCPServerConfig,
        state: MCPState,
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
        self.tool_count: int | None = None
        self._setup_failure: _ConnectionSetupError | None = None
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

    @property
    def error_code(self) -> McpErrorCode | None:
        if self._setup_failure is not None:
            return self._setup_failure.code
        cfg = self.config
        if cfg.managed_secrets and (cfg.env_names or cfg.header_names) and cfg.credential_override is None:
            return "credentials_required"
        return None

    @property
    def last_error(self) -> str | None:
        if self._setup_failure is not None:
            return str(self._setup_failure)
        code = self.error_code
        return _ERROR_DETAILS[code] if code else None

    def record_failure(self, detail: str, code: McpErrorCode = "tool_discovery_failed") -> None:
        self._setup_failure = _ConnectionSetupError(code, detail)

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
                    except Exception as exc:
                        raise _setup_error(exc, "connection_failed") from None
                return True
            except asyncio.CancelledError:
                raise
            except (McpCredentialsRequired, _ConnectionSetupError) as exc:
                self._setup_failure = (
                    _ConnectionSetupError("credentials_required") if isinstance(exc, McpCredentialsRequired) else exc
                )
                log_event(
                    logger,
                    logging.WARNING,
                    str(self._setup_failure),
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
                self.tool_count = None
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

    def _build_transport(self, report_http_status: Callable[[int], None]) -> Any:
        cfg = self.config
        env, headers = cfg.connection_credentials()
        from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

        if cfg.server is not None:
            return cfg.server
        if cfg.url:
            return StreamableHttpTransport(
                url=cfg.url,
                headers=headers or None,
                httpx_client_factory=partial(
                    _mcp_http_client, protect_credentials=bool(headers), report_http_status=report_http_status,
                ),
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
        raise _ConnectionSetupError(detail="MCP server must configure `command`, `url`, or `server`.")

    async def _enter_stack(self, stack: AsyncExitStack) -> Any:
        cfg = self.config
        try:
            from fastmcp import Client
            from pydantic_ai.mcp import MCPToolset
        except ImportError:
            raise _ConnectionSetupError(
                detail="MCP 2.0 support requires the `mcp` extra (`uv sync --extra mcp`)."
            ) from None

        http_status = 0

        def report_http_status(status: int) -> None:
            nonlocal http_status
            http_status = status

        transport = self._build_transport(report_http_status)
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
        try:
            await stack.enter_async_context(client)
        except Exception as exc:
            raise _setup_error(exc, "http_error" if http_status >= 400 else "connection_failed") from None

        subscribers = await self._subscribe_events(client, stack)

        base_toolset = MCPToolset(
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
        try:
            capabilities = client.server_capabilities
            tool_count = 0 if capabilities is not None and capabilities.tools is None else len(await base_toolset.list_tools())
        except Exception as exc:
            raise _setup_error(exc, "http_error" if http_status >= 400 else "tool_discovery_failed") from None

        self.client = client
        self.subscribers = subscribers
        self.task_bridge = task_bridge
        self.skills_cap = skills_cap
        self.res_prompts_cap = res_prompts_cap
        self.toolset = combined
        self.connected = True
        self.tool_count = tool_count
        self._setup_failure = None
        self._state.schedule_status_refresh()
        return client

    async def _subscribe_events(self, client: Any, stack: AsyncExitStack) -> dict[str, Any]:
        cfg = self.config
        if not cfg.events:
            return {}
        from ara._shims.mcp.events import MCPEventSubscriber

        subscribers: dict[str, Any] = {}
        for ev_name in cfg.events:
            sub = MCPEventSubscriber(client, event_name=ev_name, delivery="push")
            sub.add_callback(lambda occ, _ev=ev_name: self._state.on_push_event(cfg.name, _ev, occ))
            await stack.enter_async_context(sub)
            subscribers[ev_name] = sub
        return subscribers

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
            self._setup_failure = None
        return await self.ensure_connected()
