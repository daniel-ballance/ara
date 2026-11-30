"""Reusable in-process FastMCP Streamable HTTP bridge for agentic model backends.

Both `claude` (Claude Agent SDK driving Claude Code) and `google-ai` (ACP driving
Antigravity) are full agent harnesses rather than raw completion endpoints. To keep
Ara's Pydantic AI `Agent` loop—`CodeMode`, `FileSystem`, `Shell`, compaction, loop
detection, and Pax's tool UI—in charge, this bridge implements a **queue-suspended
FastMCP server**:

1. Ara exposes `model_request_parameters.function_tools` (e.g. `run_code`) as MCP
   tools over an ephemeral localhost Streamable HTTP endpoint (`127.0.0.1:<port>/mcp`)
   guarded by a per-session random Bearer token.
2. When the backend (Claude Code or Antigravity) invokes an MCP tool, the tool's
   `run()` handler suspends on an `asyncio.Future` instead of executing locally.
3. Our Pydantic AI `Model` returns the corresponding `ToolCallPart` to Pydantic AI.
4. Pydantic AI executes the tool (through `CodeMode` + all Ara capabilities) and
   calls `Model.request()` / `Model.request_stream()` again with the `ToolReturnPart`.
5. The bridge resolves the suspended `Future` with that tool output, resuming the
   backend cleanly inside its existing session and prompt cache.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import socket
from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.tools import Tool, ToolResult
from mcp.types import TextContent
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pydantic_ai.messages import RetryPromptPart, ToolReturnPart
from pydantic_ai.tools import ToolDefinition


@dataclass(frozen=True)
class ToolResultPayload:
    """Serialized tool return passed back through the FastMCP bridge."""

    tool_name: str
    content: str
    is_error: bool = False


class _BearerAuthMiddleware:
    """Reject requests lacking the per-session random `Authorization: Bearer <token>`."""

    def __init__(self, app: ASGIApp, *, token: str) -> None:
        self._app = app
        self._expected = f"Bearer {token}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            request = Request(scope, receive)
            if not secrets.compare_digest(
                request.headers.get("authorization", ""), self._expected
            ):
                response = JSONResponse({"error": "unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        await self._app(scope, receive, send)


class _BridgedTool(Tool):
    """FastMCP `Tool` that suspends on `FastMCPToolBridge` until Pydantic AI executes it."""

    bridge: Any  # FastMCPToolBridge (kept untyped for Pydantic model validation on Tool)

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        payload = await self.bridge._await_tool_result(self.name, arguments)
        return ToolResult(
            content=[TextContent(type="text", text=payload.content)],
            meta={"is_error": payload.is_error} if payload.is_error else None,
        )


def serialize_tool_return(part: ToolReturnPart | RetryPromptPart) -> ToolResultPayload:
    """Convert a Pydantic AI `ToolReturnPart` or `RetryPromptPart` into MCP text."""
    if isinstance(part, RetryPromptPart):
        return ToolResultPayload(
            tool_name=part.tool_name or "",
            content=f"Tool call retry requested:\n{part.model_response()}",
            is_error=True,
        )

    content = part.content
    if isinstance(content, str):
        text = content
    elif isinstance(content, (dict, list, int, float, bool)) or content is None:
        text = json.dumps(content, ensure_ascii=False, default=str)
    else:
        text = part.model_response_str()

    return ToolResultPayload(tool_name=part.tool_name, content=text, is_error=False)


class FastMCPToolBridge:
    """In-process localhost FastMCP HTTP server with queue-suspended tool handoff."""

    def __init__(self, *, server_name: str = "ara") -> None:
        self._server_name = server_name
        self._token = secrets.token_urlsafe(32)
        self._mcp = FastMCP(server_name)
        self._registered_tools: set[str] = set()

        # Bidirectional rendezvous queues per tool name so neither order races:
        # - `_waiters[name]`: Futures created when the MCP client calls `run()` first.
        # - `_pre_results[name]`: Payloads delivered if Pydantic AI finishes before
        #   the MCP client's HTTP request reaches `run()`.
        self._waiters: dict[str, deque[asyncio.Future[ToolResultPayload]]] = defaultdict(deque)
        self._pre_results: dict[str, deque[ToolResultPayload]] = defaultdict(deque)
        self._call_seen = asyncio.Event()

        self._socket: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._serve_task: asyncio.Task[None] | None = None
        self._port: int | None = None

    @property
    def server_name(self) -> str:
        return self._server_name

    @property
    def url(self) -> str:
        if self._port is None:
            raise RuntimeError("FastMCPToolBridge has not been started yet.")
        return f"http://127.0.0.1:{self._port}/mcp"

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    @property
    def mcp_http_config(self) -> dict[str, Any]:
        """Standard HTTP MCP server config accepted by Claude Agent SDK and ACP."""
        return {
            "type": "http",
            "url": self.url,
            "headers": self.headers,
        }

    def mcp_tool_prefix(self) -> str:
        """Prefix Claude Code prepends to MCP tool names (`mcp__<server>__`)."""
        return f"mcp__{self._server_name}__"

    def strip_prefix(self, name: str) -> str:
        """Convert `mcp__ara__run_code` back to Pydantic AI's `run_code`."""
        prefix = self.mcp_tool_prefix()
        return name.removeprefix(prefix)

    def sync_tools(self, tool_defs: Sequence[ToolDefinition]) -> None:
        """Mirror `tool_defs` onto the live FastMCP server (add/update/remove)."""
        desired = {td.name: td for td in tool_defs}

        for obsolete in self._registered_tools - desired.keys():
            try:
                self._mcp.local_provider.remove_tool(obsolete)
            except Exception:
                pass

        for name, td in desired.items():
            if name in self._registered_tools:
                try:
                    self._mcp.local_provider.remove_tool(name)
                except Exception:
                    pass
            schema = td.parameters_json_schema or {"type": "object", "properties": {}}
            self._mcp.add_tool(
                _BridgedTool(
                    name=name,
                    description=td.description or "",
                    parameters=schema,
                    bridge=self,
                )
            )

        self._registered_tools = set(desired.keys())

    async def start(self) -> None:
        """Bind an ephemeral localhost port and start serving FastMCP in the background."""
        if self._serve_task is not None:
            return

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        self._socket = sock
        self._port = sock.getsockname()[1]

        asgi_app = self._mcp.http_app(
            path="/mcp",
            stateless_http=True,
            middleware=[Middleware(_BearerAuthMiddleware, token=self._token)],
        )
        config = uvicorn.Config(
            asgi_app,
            host="127.0.0.1",
            port=self._port,
            log_level="critical",
            lifespan="on",
        )
        self._server = uvicorn.Server(config)
        # Prevent uvicorn from installing process-wide SIGINT/SIGTERM handlers
        # that would conflict with Pax's own terminal signal handling.
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._serve_task = asyncio.create_task(self._server.serve(sockets=[sock]))

        while not self._server.started:
            if self._serve_task.done():
                exc = self._serve_task.exception()
                raise RuntimeError(f"FastMCPToolBridge failed to start: {exc}") from exc
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        """Release any waiting MCP handlers and shut down the localhost server cleanly."""
        self.cancel_pending("Ara session closed.")
        if self._server is not None:
            self._server.should_exit = True
        if self._serve_task is not None:
            try:
                await asyncio.wait_for(self._serve_task, timeout=3.0)
            except (TimeoutError, asyncio.CancelledError):
                self._serve_task.cancel()
            self._serve_task = None
        if self._socket is not None:
            self._socket.close()
            self._socket = None
        self._server = None
        self._port = None

    async def __aenter__(self) -> FastMCPToolBridge:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    async def _await_tool_result(
        self, tool_name: str, _arguments: dict[str, Any]
    ) -> ToolResultPayload:
        """Called inside FastMCP when the backend invokes `tool_name`."""
        self._call_seen.set()
        if self._pre_results[tool_name]:
            return self._pre_results[tool_name].popleft()

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[ToolResultPayload] = loop.create_future()
        self._waiters[tool_name].append(fut)
        return await fut

    def deliver_tool_results(self, payloads: Sequence[ToolResultPayload]) -> None:
        """Resume suspended FastMCP tool handlers with Pydantic AI's tool results."""
        for payload in payloads:
            queue = self._waiters[payload.tool_name]
            while queue:
                fut = queue.popleft()
                if not fut.done():
                    fut.set_result(payload)
                    break
            else:
                self._pre_results[payload.tool_name].append(payload)

    def cancel_pending(self, reason: str = "Turn cancelled.") -> None:
        """Unblock all suspended MCP handlers so the backend exits without hanging."""
        for tool_name, queue in list(self._waiters.items()):
            while queue:
                fut = queue.popleft()
                if not fut.done():
                    fut.set_result(
                        ToolResultPayload(
                            tool_name=tool_name,
                            content=reason,
                            is_error=True,
                        )
                    )
        self._waiters.clear()
        self._pre_results.clear()
