"""Persistent MCP toolset adapter and capability wrapper (`PersistentMCPToolset`, `_MCPCapability`).

Zero eager `fastmcp` imports.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pydantic_ai import ApprovalRequired
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, ToolsetTool

from ara.core.codrive.args import summarize_tool_result
from ara.core.mcp_connection import _ServerConnection
from ara.telemetry import current_thread_id, otel_active, set_current_span_attributes

if TYPE_CHECKING:
    from ara.core.mcp_plugin import _MCPState

logger = logging.getLogger("ara.mcp.plugin")


class PushEventMailbox:
    """Bounded O(1) non-blocking mailbox so `MCPEventSubscriber` never stalls the stdio pipe."""

    def __init__(self, *, maxsize: int = 256) -> None:
        self._queue: asyncio.Queue[tuple[str, str, dict[str, Any]]] = asyncio.Queue(maxsize=maxsize)
        self._listener: Any = None
        self._dropped: int = 0
        self._task: asyncio.Task[None] | None = None

    def set_listener(self, listener: Any) -> None:
        self._listener = listener

    @property
    def dropped_count(self) -> int:
        return self._dropped

    def enqueue(self, server_name: str, event_name: str, data: dict[str, Any]) -> None:
        if self._listener is None:
            return
        if self._queue.full():
            try:
                self._queue.get_nowait()
                self._dropped += 1
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait((server_name, event_name, data))
        except asyncio.QueueFull:
            self._dropped += 1
            return
        if self._task is None or self._task.done():
            try:
                self._task = asyncio.create_task(self._drain())
            except RuntimeError:
                pass

    async def _drain(self) -> None:
        while True:
            server_name, event_name, data = await self._queue.get()
            listener = self._listener
            if listener is not None:
                try:
                    listener(server_name, event_name, data)
                except Exception:
                    logger.debug("MCP push listener failed for %s/%s", server_name, event_name, exc_info=True)

    async def aclose(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

# Suppresses agent-call mirroring when a Canvas binding invokes an MCP tool directly for a human click.
DIRECT_CANVAS_MCP_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ara_direct_canvas_mcp_call", default=False
)
# Controls whether default (non-rule) write confirmations require operator approval on agent MCP calls.
MCP_POLICY_CONFIRM_DEFAULTS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ara_mcp_policy_confirm_defaults", default=True
)


@contextmanager
def mcp_confirm_defaults(enabled: bool) -> Iterator[None]:
    """Scope default-write MCP confirmation enforcement for one agent turn."""
    token = MCP_POLICY_CONFIRM_DEFAULTS.set(enabled)
    try:
        yield
    finally:
        MCP_POLICY_CONFIRM_DEFAULTS.reset(token)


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


def _tool_safety_flags(tool: ToolsetTool[Any]) -> tuple[bool, bool]:
    definition = getattr(tool, "tool_def", None)
    metadata = getattr(definition, "metadata", None) or {}
    annotations = metadata.get("annotations")
    if not isinstance(annotations, dict):
        annotations = {}
    read_only = annotations.get("readOnlyHint") is True or metadata.get("ara_read_only") is True
    destructive_hint = annotations.get("destructiveHint")
    destructive = destructive_hint is True or (destructive_hint is None and not read_only)
    return read_only, destructive


def _is_speculation_suppressed(
    *,
    server_name: str,
    raw_tool_name: str,
    exposed_name: str,
    tool: ToolsetTool[Any],
    no_speculate_tools: Sequence[str],
    controller: Any,
) -> bool:
    for pattern in no_speculate_tools:
        cleaned = str(pattern).strip()
        if not cleaned:
            continue
        if cleaned in ("*", "*:*", raw_tool_name, exposed_name, f"{server_name}:{raw_tool_name}"):
            return True
    if controller is not None and not controller.allows_speculation(
        server_name=server_name,
        raw_tool_name=raw_tool_name,
        exposed_name=exposed_name,
    ):
        return True
    definition = getattr(tool, "tool_def", None)
    metadata = getattr(definition, "metadata", None) or {}
    for container in (metadata.get("annotations"), metadata.get("meta")):
        if not isinstance(container, dict):
            continue
        if container.get("ara:speculate") is False:
            return True
        if str(container.get("costHint") or "").strip().lower() in ("high", "expensive"):
            return True
    meta = metadata.get("meta")
    fastmcp_meta = meta.get("fastmcp") if isinstance(meta, dict) else None
    tags = fastmcp_meta.get("tags") if isinstance(fastmcp_meta, dict) else None
    return isinstance(tags, (list, tuple, set)) and any(
        str(t).strip().lower() in ("no_speculate", "expensive") for t in tags
    )


def _without_speculation(tool: ToolsetTool[Any]) -> ToolsetTool[Any]:
    """Return a copy of `tool` that keeps Ara's read-only semantics while disabling CodeMode speculation."""
    definition = getattr(tool, "tool_def", None)
    if definition is None:
        return tool
    metadata = dict(getattr(definition, "metadata", None) or {})
    raw_ann = metadata.get("annotations")
    if isinstance(raw_ann, dict):
        ann = dict(raw_ann)
        ann.pop("readOnlyHint", None)
        metadata["annotations"] = ann
    metadata["read_only"] = False
    metadata["ara_read_only"] = True
    return replace(tool, tool_def=replace(definition, metadata=metadata))


def _plan_digest_from_args(args: dict[str, Any]) -> str | None:
    raw = args.get("plan_digest")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _record_agent_audit(
    audit: Any,
    *,
    call_id: str,
    phase: str,
    scope_id: str,
    server: str,
    tool_name: str,
    read_only: bool,
    destructive: bool,
    autonomy_mode: str,
    confirmed: bool,
    args: dict[str, Any],
    summary: str | None = None,
    error: str | None = None,
    duration_ms: float | None = None,
) -> None:
    if audit is None:
        return
    try:
        audit.record(
            call_id=call_id,
            phase=phase,
            scope_id=scope_id,
            actor="model",
            server=server,
            tool=tool_name,
            read_only=read_only,
            destructive=destructive,
            autonomy_mode=autonomy_mode,
            confirmed=confirmed,
            plan_digest=_plan_digest_from_args(args),
            args=args,
            summary=summary,
            error=error,
            duration_ms=duration_ms,
        )
    except Exception:
        logger.debug("Agent MCP audit write failed for %s", tool_name, exc_info=True)


def _enforce_agent_mcp_policy(
    controller: Any,
    audit: Any,
    *,
    server_name: str,
    raw_tool_name: str,
    exposed_name: str,
    args: dict[str, Any],
    read_only: bool,
    destructive: bool,
    ctx: Any,
    call_id: str,
    scope_id: str,
) -> None:
    if controller is None:
        return
    decision = controller.evaluate_call(
        server_name=server_name,
        raw_tool_name=raw_tool_name,
        exposed_name=exposed_name,
        args=args,
        read_only=read_only,
        destructive=destructive,
    )
    if decision.action == "deny":
        reason = decision.reason or f"MCP tool {server_name}:{raw_tool_name} denied by autonomy policy."
        _record_agent_audit(
            audit, call_id=call_id, phase="blocked", scope_id=scope_id,
            server=server_name, tool_name=exposed_name, read_only=read_only,
            destructive=destructive, autonomy_mode=controller.mode,
            confirmed=False, args=args, error=reason,
        )
        raise PermissionError(reason)
    if decision.action != "confirm":
        return
    must_confirm = decision.matched_rule is not None or MCP_POLICY_CONFIRM_DEFAULTS.get()
    if must_confirm and not getattr(ctx, "tool_call_approved", False):
        reason = (
            decision.reason
            or f"MCP tool `{server_name}:{raw_tool_name}` requires operator confirmation."
        )
        raise ApprovalRequired(
            metadata={
                "ara_mcp_policy": {
                    "server": server_name,
                    "tool": raw_tool_name,
                    "exposedTool": exposed_name,
                    "destructive": destructive,
                    "readOnly": read_only,
                    "reason": reason,
                    "matchedRule": decision.matched_rule,
                }
            }
        )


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
            tools = await self._conn.toolset.get_tools(ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._conn.last_error = "MCP tool discovery failed."
            await self._conn.disconnect()
            self._state.schedule_status_refresh()
            return {}
        controller = self._state.autonomy_controller
        no_spec = self._conn.config.no_speculate_tools
        filtered: dict[str, ToolsetTool[Any]] = {}
        for exposed_name, tool in tools.items():
            raw_name = self._conn.raw_tool_name(exposed_name)
            read_only, destructive = _tool_safety_flags(tool)
            if controller is not None and not controller.is_tool_visible_to_agent(
                server_name=self._conn.config.name,
                raw_tool_name=raw_name,
                exposed_name=exposed_name,
                read_only=read_only,
                destructive=destructive,
            ):
                continue
            if read_only and _is_speculation_suppressed(
                server_name=self._conn.config.name,
                raw_tool_name=raw_name,
                exposed_name=exposed_name,
                tool=tool,
                no_speculate_tools=no_spec,
                controller=controller,
            ):
                tool = _without_speculation(tool)
            filtered[exposed_name] = tool
        return filtered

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

    def _maybe_emit_fire_and_wake_task(
        self,
        *,
        matched_task_tool: str | None,
        result: Any,
        is_direct_canvas: bool,
        origin_thread_id: str | None,
    ) -> None:
        if (
            self._conn.config.task_mode != "fire_and_wake"
            or matched_task_tool is None
            or not isinstance(result, dict)
            or result.get("submitted") is not True
        ):
            return
        corr = str(result.get("correlation_id") or result.get("task_id") or "job")
        if is_direct_canvas:
            self._state.no_wake_tasks.add((self._conn.config.name, corr))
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
        origin_thread_id = current_thread_id() or self._state.host.thread_id
        raw_tool_name = self._conn.raw_tool_name(name)
        is_direct_canvas = DIRECT_CANVAS_MCP_CALL.get()
        controller = self._state.autonomy_controller
        audit = None if is_direct_canvas else self._state.audit_ledger
        clean_args = dict(tool_args) if isinstance(tool_args, dict) else {}
        read_only, destructive = _tool_safety_flags(tool)
        call_id = str(getattr(ctx, "tool_call_id", None) or f"m_{uuid4().hex[:10]}")
        autonomy_mode = controller.mode if controller is not None else "assist"
        confirmed = bool(getattr(ctx, "tool_call_approved", False))
        if not is_direct_canvas:
            _enforce_agent_mcp_policy(
                controller, audit, server_name=self._conn.config.name,
                raw_tool_name=raw_tool_name, exposed_name=name, args=clean_args,
                read_only=read_only, destructive=destructive, ctx=ctx,
                call_id=call_id, scope_id=origin_thread_id or "",
            )
        # Capture originating thread BEFORE submission so even an instant push completion
        # knows which thread started the task.
        pre_corr = str(clean_args.get("job_id") or clean_args.get("correlation_id") or "")
        if origin_thread_id and pre_corr:
            self._state.task_threads[(self._conn.config.name, pre_corr)] = origin_thread_id
            if is_direct_canvas:
                self._state.no_wake_tasks.add((self._conn.config.name, pre_corr))
        if origin_thread_id:
            self._conn.push_active_call_thread(origin_thread_id)
        observer = None if is_direct_canvas else self._state.tool_call_observer
        started = time.monotonic()
        observation = {
            "thread_id": origin_thread_id,
            "server_name": self._conn.config.name,
            "raw_tool_name": raw_tool_name,
            "exposed_name": name,
            "args": clean_args,
            "call_id": call_id,
        }
        _record_agent_audit(
            audit, call_id=call_id, phase="intent", scope_id=origin_thread_id or "",
            server=self._conn.config.name, tool_name=name, read_only=read_only,
            destructive=destructive, autonomy_mode=autonomy_mode,
            confirmed=confirmed, args=clean_args,
        )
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
            duration_ms = int((time.monotonic() - started) * 1000)
            _record_agent_audit(
                audit, call_id=call_id, phase=phase, scope_id=origin_thread_id or "",
                server=self._conn.config.name, tool_name=name, read_only=read_only,
                destructive=destructive, autonomy_mode=autonomy_mode,
                confirmed=confirmed, args=clean_args,
                summary=summarize_tool_result(result) if call_err is None and result is not None else None,
                error=call_err, duration_ms=float(duration_ms),
            )
            if observer is not None and origin_thread_id:
                try:
                    await observer.on_finish(
                        **observation, result=result, error=call_err,
                        phase=phase, duration_ms=duration_ms,
                    )
                except Exception:
                    logger.debug("MCP tool finish observer failed for %s", name, exc_info=True)

        self._maybe_emit_fire_and_wake_task(
            matched_task_tool=matched_task_tool,
            result=result,
            is_direct_canvas=is_direct_canvas,
            origin_thread_id=origin_thread_id,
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
