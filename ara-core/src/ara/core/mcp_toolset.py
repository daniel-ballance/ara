"""Persistent MCP toolset adapter and capability wrapper (`PersistentMCPToolset`, `_MCPCapability`).

Zero eager `fastmcp` imports.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, ToolsetTool

from ara.core.mcp_connection import _ServerConnection
from ara.telemetry import current_thread_id, otel_active, set_current_span_attributes

if TYPE_CHECKING:
    from ara.core.mcp_plugin import _MCPState

logger = logging.getLogger("ara.mcp.plugin")

# Suppresses agent-call mirroring when a Canvas binding invokes an MCP tool directly for a human click.
DIRECT_CANVAS_MCP_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ara_direct_canvas_mcp_call", default=False
)


def make_direct_run_ctx() -> Any:
    """Create a minimal lazy `RunContext` for zero-LLM direct MCP tool calls."""
    from pydantic_ai import RunContext
    from pydantic_ai.models.test import TestModel
    from pydantic_ai.usage import RunUsage

    return RunContext(deps=None, model=TestModel(), usage=RunUsage())


def _match_task_tool_name(name: str, task_tools: Sequence[str]) -> str | None:
    if name in task_tools:
        return name
    for target in task_tools:
        if name.endswith(f"_{target}") or name.endswith(f":{target}"):
            return target
    return None


class PersistentMCPToolset(AbstractToolset[Any]):
    """Delegates to a warm `_ServerConnection` without crashing turns on broken servers."""

    def __init__(self, conn: _ServerConnection, state: _MCPState) -> None:
        self._conn = conn
        self._state = state

    @property
    def id(self) -> str:
        return f"ara_mcp_{self._conn.config.name}"

    async def __aenter__(self) -> PersistentMCPToolset:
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
            await self._conn.disconnect()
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
        return await self.call_pinned_tool(self._conn.toolset, name, tool_args, ctx, tool)

    async def call_pinned_tool(
        self, toolset: AbstractToolset[Any], name: str, tool_args: dict[str, Any],
        ctx: Any, tool: ToolsetTool[Any],
    ) -> Any:
        """Dispatch the captured tool definition through its original connection toolset."""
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
        origin_thread_id = current_thread_id() or self._state.host.thread_id
        pre_corr = (
            str(tool_args.get("job_id") or tool_args.get("correlation_id") or "")
            if isinstance(tool_args, dict)
            else ""
        )
        if origin_thread_id and pre_corr:
            self._state.task_threads[(self._conn.config.name, pre_corr)] = origin_thread_id

        if origin_thread_id:
            self._conn.push_active_call_thread(origin_thread_id)

        raw_tool_name = self._conn.raw_tool_name(name)
        observer = None if DIRECT_CANVAS_MCP_CALL.get() else self._state.tool_call_observer
        call_id = str(getattr(ctx, "tool_call_id", None) or f"m_{uuid4().hex[:10]}")
        started = time.monotonic()
        observation = {
            "thread_id": origin_thread_id,
            "server_name": self._conn.config.name,
            "raw_tool_name": raw_tool_name,
            "exposed_name": name,
            "args": dict(tool_args) if isinstance(tool_args, dict) else {},
            "call_id": call_id,
        }
        call_err: str | None = None
        phase = "completed"
        result: Any = None
        try:
            if observer is not None and origin_thread_id:
                try:
                    await observer.on_start(**observation)
                except Exception:
                    logger.debug("MCP tool start observer failed for %s", name, exc_info=True)
            result = await toolset.call_tool(name, tool_args, ctx, tool)
        except asyncio.CancelledError:
            call_err, phase = "cancelled", "cancelled"
            raise
        except Exception as exc:
            call_err, phase = str(exc).strip() or type(exc).__name__, "failed"
            raise
        finally:
            if origin_thread_id:
                self._conn.pop_active_call_thread(origin_thread_id)
            if observer is not None and origin_thread_id:
                duration_ms = int((time.monotonic() - started) * 1000)
                try:
                    await observer.on_finish(
                        **observation, result=result, error=call_err,
                        phase=phase, duration_ms=duration_ms,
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


@dataclass(kw_only=True)
class _MCPCapability(AbstractCapability[Any]):
    """Exposes all configured MCP 2.0 servers (tools + skill catalog instructions)."""

    state: _MCPState
    id: str = "ext-mcp-servers"
    _toolset: AbstractToolset[Any] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        per_server: list[AbstractToolset[Any]] = [
            PersistentMCPToolset(conn, self.state)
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


# Compatibility exports for callers of the original MCP adapter.
_PersistentMCPToolset = PersistentMCPToolset
_DIRECT_CANVAS_MCP_CALL = DIRECT_CANVAS_MCP_CALL
_make_direct_run_ctx = make_direct_run_ctx
