"""Reusable in-process FastMCP Streamable HTTP bridge for agentic model backends.

Both `claude` (Claude Agent SDK driving Claude Code) and `google-ai` (ACP driving
Antigravity) are full agent harnesses rather than raw completion endpoints. To keep
Ara's Pydantic AI `Agent` loop—`CodeMode`, `FileSystem`, `Shell`, compaction, loop
detection, and Ara's AG-UI tool streaming—in charge, this bridge implements a **queue-suspended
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
from collections.abc import Sequence
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.telemetry import suppress_fastmcp_telemetry
from fastmcp.tools import Tool, ToolResult
from mcp.types import TextContent
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pydantic_ai.tools import ToolDefinition

from ara.providers._common import ToolResultPayload, serialize_tool_return

__all__ = (
    "FastMCPToolBridge",
    "ToolResultPayload",
    "serialize_tool_return",
)


_CallKey = tuple[str, str]


@dataclass
class _PendingCall:
    call_id: str | None = None
    waiter: asyncio.Future[ToolResultPayload] | None = None
    result: ToolResultPayload | None = None


@dataclass(eq=False)
class _BridgeTurn:
    calls: dict[_CallKey, _PendingCall] = field(default_factory=dict)
    keys_by_id: dict[str, _CallKey] = field(default_factory=dict)
    error: str | None = None


class _BearerAuthMiddleware:
    """Reject requests lacking the per-session random `Authorization: Bearer <token>`."""

    def __init__(self, app: ASGIApp, *, token: str, bridge: FastMCPToolBridge) -> None:
        self._app = app
        self._token = token
        self._expected = f"Bearer {token}"
        self._bridge = bridge

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            request = Request(scope, receive)
            if self._token != self._bridge._token or not secrets.compare_digest(
                request.headers.get("authorization", ""), self._expected
            ):
                response = JSONResponse({"error": "unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        # Keep the internal tool-handoff loopback uniform with direct API providers:
        # suppress FastMCP's internal discovery/call spans while preserving propagation.
        # Capture the turn before FastMCP parses the request or starts its handler.
        turn_context = self._bridge._http_turn
        token = turn_context.set(self._bridge._turn)
        try:
            with suppress_fastmcp_telemetry():
                await self._app(scope, receive, send)
        finally:
            turn_context.reset(token)


class _BridgedTool(Tool):
    """FastMCP `Tool` that suspends on `FastMCPToolBridge` until Pydantic AI executes it."""

    bridge: Any  # FastMCPToolBridge (kept untyped for Pydantic model validation on Tool)

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        payload = await self.bridge._await_tool_result(self.name, arguments)
        return ToolResult(
            content=[TextContent(type="text", text=payload.content)],
            meta={"is_error": True} if payload.is_error else None,
            is_error=payload.is_error,
        )


class FastMCPToolBridge:
    """In-process localhost FastMCP HTTP server with queue-suspended tool handoff."""

    def __init__(self, *, server_name: str = "ara", ignore_tool_summary: bool = False) -> None:
        self._server_name = server_name
        self._token = secrets.token_urlsafe(32)
        self._mcp = FastMCP(server_name)
        self._registered_tools: set[str] = set()
        self._tool_signatures: dict[str, tuple[str, str]] = {}

        self._ignore_tool_summary = ignore_tool_summary
        self._tool_properties: dict[str, set[str]] = {}
        self._turn: _BridgeTurn | None = None
        self._http_turn: ContextVar[_BridgeTurn | None] = ContextVar("ara_mcp_turn", default=None)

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
            except KeyError:
                pass
            self._tool_signatures.pop(obsolete, None)

        for name, td in desired.items():
            schema = td.parameters_json_schema or {"type": "object", "properties": {}}
            description = td.description or ""
            signature = (description, json.dumps(schema, sort_keys=True, ensure_ascii=False, default=str))
            if name in self._registered_tools and self._tool_signatures.get(name) == signature:
                continue
            if name in self._registered_tools:
                try:
                    self._mcp.local_provider.remove_tool(name)
                except KeyError:
                    pass
            self._mcp.add_tool(
                _BridgedTool(
                    name=name,
                    description=description,
                    parameters=schema,
                    bridge=self,
                )
            )
            self._tool_signatures[name] = signature

        self._registered_tools = set(desired)
        self._tool_properties = {
            name: set((td.parameters_json_schema or {}).get("properties", {}))
            for name, td in desired.items()
        }

    async def start(self) -> None:
        """Bind an ephemeral localhost port and start serving FastMCP in the background."""
        if self._serve_task is not None:
            return

        try:
            await self._start_server()
        except BaseException:
            await self.stop()
            raise

    async def _start_server(self) -> None:
        sock = self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        self._port = sock.getsockname()[1]

        self._token = secrets.token_urlsafe(32)
        asgi_app = self._mcp.http_app(
            path="/mcp",
            stateless_http=True,
            middleware=[Middleware(_BearerAuthMiddleware, token=self._token, bridge=self)],
        )
        config = uvicorn.Config(
            asgi_app,
            host="127.0.0.1",
            port=self._port,
            log_level="critical",
            lifespan="on",
            timeout_graceful_shutdown=2.0,
        )
        self._server = uvicorn.Server(config)
        # SHIM(uvicorn): Prevent uvicorn from installing process-wide SIGINT/SIGTERM
        # handlers that conflict with Ara's terminal signal handling.
        # Remove when: `uvicorn.Config` supports disabling signal handler installation.
        self._server.capture_signals = nullcontext  # type: ignore[method-assign]
        self._serve_task = asyncio.create_task(self._server.serve(sockets=[sock]))

        while not self._server.started:
            if self._serve_task.done():
                raise RuntimeError("FastMCPToolBridge failed to start.")
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        """Release any waiting MCP handlers and shut down the localhost server cleanly."""
        self.cancel_pending("Ara session closed.")
        if self._server is not None:
            self._server.should_exit = True
        try:
            if self._serve_task is not None:
                await asyncio.wait_for(self._serve_task, timeout=3.0)
        except TimeoutError:
            if self._serve_task is not None and not self._serve_task.done():
                self._serve_task.cancel()
                await asyncio.gather(self._serve_task, return_exceptions=True)
        finally:
            if self._socket is not None:
                self._socket.close()
            self._serve_task = None
            self._socket = None
            self._server = None
            self._port = None

    async def __aenter__(self) -> FastMCPToolBridge:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    def begin_turn(self) -> None:
        self._turn = _BridgeTurn()

    def finish_turn(self) -> bool:
        """Close a completed prompt and report whether its backend can be reused."""
        turn = self._turn
        clean = turn is not None and turn.error is None and not turn.calls
        self.cancel_pending("Ara prompt ended.")
        return clean

    def _call_key(self, tool_name: str, arguments: dict[str, Any]) -> _CallKey:
        if (
            self._ignore_tool_summary
            and "toolSummary" in arguments
            and "toolSummary" not in self._tool_properties.get(tool_name, ())
        ):
            arguments = {name: value for name, value in arguments.items() if name != "toolSummary"}
        return tool_name, json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)

    def expect_call(self, call_id: str, tool_name: str, arguments: dict[str, Any]) -> None:
        """Register the provider-side call ID before exposing it to Pydantic AI."""
        turn = self._turn
        if turn is None:
            raise RuntimeError("No active Ara prompt for this call.")
        key = self._call_key(tool_name, arguments)
        call = turn.calls.setdefault(key, _PendingCall())
        if call.call_id is not None or call_id in turn.keys_by_id:
            reason = "Cannot correlate overlapping MCP calls with identical tools and arguments."
            self.cancel_pending(reason)
            raise RuntimeError(reason)
        call.call_id = call_id
        turn.keys_by_id[call_id] = key

    async def _await_tool_result(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> ToolResultPayload:
        """Serve this request using only the prompt that admitted its HTTP connection."""
        turn = self._http_turn.get()
        if turn is None or turn is not self._turn:
            reason = turn.error if turn is not None else None
            return ToolResultPayload(tool_name, reason or "No active Ara prompt for this call.", True)

        key = self._call_key(tool_name, arguments)
        call = turn.calls.setdefault(key, _PendingCall())
        if call.waiter is not None:
            reason = "Cannot correlate overlapping MCP calls with identical tools and arguments."
            self.cancel_pending(reason)
            return ToolResultPayload(tool_name, reason, True)

        try:
            if call.result is not None:
                return call.result
            call.waiter = asyncio.get_running_loop().create_future()
            result = await call.waiter
            if turn.error is not None:
                return ToolResultPayload(tool_name, turn.error, True)
            return result
        except asyncio.CancelledError:
            # The provider may report a prompt error later. Revoke this turn now so
            # neither a retried request nor a late Pydantic AI return can reuse it.
            if turn is self._turn:
                self.cancel_pending("MCP tool request cancelled.")
            raise
        finally:
            turn.calls.pop(key, None)
            if call.call_id is not None:
                turn.keys_by_id.pop(call.call_id, None)

    def deliver_tool_results(self, payloads: Sequence[ToolResultPayload]) -> bool:
        """Deliver only results for IDs announced in the current prompt."""
        turn = self._turn
        if turn is None:
            return False
        matched = False
        for payload in payloads:
            if payload.tool_call_id is None:
                continue
            key = turn.keys_by_id.get(payload.tool_call_id)
            if key is None or key[0] != payload.tool_name:
                continue
            matched = True
            call = turn.calls[key]
            if call.result is not None:
                continue
            call.result = payload
            if call.waiter is not None and not call.waiter.done():
                call.waiter.set_result(payload)
        return matched

    def cancel_pending(self, reason: str = "Turn cancelled.") -> None:
        """Revoke admission and release every handler already waiting in this prompt."""
        turn, self._turn = self._turn, None
        if turn is None:
            return
        turn.error = reason
        for (tool_name, _), call in turn.calls.items():
            if call.waiter is not None and not call.waiter.done():
                call.waiter.set_result(ToolResultPayload(tool_name, reason, True))
        turn.calls.clear()
        turn.keys_by_id.clear()
