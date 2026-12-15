"""SHIM(pydantic-ai): SEP-3415 MCP Events push subscriber & zero-poll Tasks+Events bridge.
Remove when: `pydantic-ai`'s `MCPToolset` supports SEP-3415 `EventsExtension` push subscriptions natively.

Why this shim exists:
  1. `pydantic_ai.mcp.MCPToolset` currently runs `fastmcp[tasks]` tools by
     blocking on `tool_task.result()` (which polls `tasks/get`) and does not
     subscribe to `fastmcp[events]` (`EventsExtension`, SEP-3415) push streams.
  2. There is no built-in session-level push event listener to wake an idle or
     active agent session when a background MCP task completes.

What this shim provides:
  - `MCPEventSubscriber`: holds open a SEP-3415 push subscription
    (`subscribe_events(..., delivery="push")`, with automatic cursor tracking)
    and dispatches `EventOccurrence` callbacks immediately — zero polling.
  - `MCPTaskEventBridge`: `WrapperToolset` supporting BOTH zero-poll patterns
    for `task=True` MCP tools whose server emits completion events:
      * `mode="wait"`: submits via `call_tool_task(...)`, suspends on
        `pydantic_ai.external_events.wait_for_external_event(...)`, and resolves
        immediately when the push event arrives (no polling loop).
      * `mode="fire_and_wake"`: submits via `call_tool_task(...)`, returns a
        structured handle immediately so the agent is not blocked, and calls
        `on_wake(occurrence)` when the push event arrives.

Remove when:
  `pydantic-ai`'s `MCPToolset` supports SEP-3415 `EventsExtension` push
  subscriptions and non-blocking task handoff natively.
"""

import asyncio
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, Literal

import anyio
from pydantic import BaseModel
from pydantic_ai.exceptions import UserError
from pydantic_ai.external_events import (
    fail_external_event,
    resolve_external_event,
    wait_for_external_event,
)
from pydantic_ai.in_flight import InFlightRegistry, InFlightWork
from pydantic_ai.tools import RunContext, ToolAnnotations
from pydantic_ai.toolsets import ToolsetTool, WrapperToolset

try:
    from fastmcp import Client
    from fastmcp_events import EventOccurrence, subscribe_events
    from fastmcp_tasks import ToolTask, call_tool_task
except ImportError as exc:  # pragma: no cover - guarded optional extra
    raise ImportError(
        "MCP Events/Tasks shims require the `mcp` extra (`fastmcp[tasks,events]>=4.2.6`). "
        "Install with: uv sync --extra mcp"
    ) from exc

EventCallback = Callable[[EventOccurrence], Awaitable[None] | None]


class PendingMCPTask(BaseModel):
    """Lightweight handle tracked while a background MCP task is in flight."""

    task_id: str
    correlation_id: str
    tool_name: str
    event_name: str
    status: Literal["running", "completed", "failed", "cancelled"] = "running"


class SubmittedTaskHandle(BaseModel):
    """Structured tool return for `fire_and_wake` mode so the agent isn't blocked."""

    submitted: bool = True
    mode: Literal["fire_and_wake"] = "fire_and_wake"
    task_id: str
    correlation_id: str
    tool_name: str
    event_name: str
    status: Literal["running"] = "running"
    note: str = (
        "Task is running asynchronously on the MCP server. You do NOT need to poll; "
        "a push event will wake this session automatically upon completion."
    )


async def _invoke_callback(cb: EventCallback, occ: EventOccurrence) -> None:
    maybe = cb(occ)
    if asyncio.iscoroutine(maybe) or isinstance(maybe, Awaitable):
        await maybe


class MCPEventSubscriber:
    """Holds open a SEP-3415 push subscription (`delivery='push'`) for one event type."""

    def __init__(
        self,
        client: Client,
        *,
        event_name: str,
        arguments: dict[str, Any] | None = None,
        delivery: Literal["push", "poll"] = "push",
        history_size: int = 50,
    ) -> None:
        self._client = client
        self.event_name = event_name
        self._arguments = arguments
        self._delivery = delivery
        self._callbacks: list[EventCallback] = []
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._stopped = False
        self.recent_events: deque[EventOccurrence] = deque(maxlen=history_size)
        self.last_error: Exception | None = None

    def add_callback(self, callback: EventCallback) -> None:
        """Register a listener invoked immediately on each pushed `EventOccurrence`."""
        self._callbacks.append(callback)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        """Start the background push stream subscription."""
        if self.running:
            return
        self._stopped = False
        self._ready.clear()
        self.last_error = None
        self._task = asyncio.create_task(
            self._run_loop(), name=f"ara-mcp-events:{self.event_name}"
        )
        # Yield briefly so the `events/stream` request opens before callers submit tasks.
        await asyncio.sleep(0.02)

    async def stop(self) -> None:
        """Cancel and cleanly await the background push subscription."""
        self._stopped = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def _run_loop(self) -> None:
        try:
            self._ready.set()
            async for occ in subscribe_events(
                self._client,
                self.event_name,
                self._arguments,
                delivery=self._delivery,
            ):
                if self._stopped:
                    return
                self.recent_events.append(occ)
                for cb in list(self._callbacks):
                    try:
                        await _invoke_callback(cb, occ)
                    except Exception:
                        # Isolate one listener failure from other subscribers.
                        pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = exc

    async def __aenter__(self) -> MCPEventSubscriber:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()


@dataclass
class _Job:
    pending: PendingMCPTask
    registry: InFlightRegistry | None = None
    work: InFlightWork[None] | None = None
    token: str | None = None

    def register(self, ctx: RunContext[Any], *, detached: bool) -> None:
        if ctx.run_id is None:  # Direct Canvas calls have no agent run.
            return
        self.registry = ctx.in_flight
        self.work = self.registry.register(
            kind="mcp_task", name=self.pending.tool_name,
            id=f"mcp:{ctx.tool_call_id or self.pending.correlation_id}:{self.pending.correlation_id}",
            on_end="detach" if detached else "cancel",
            cancel=None if detached else self.cancel_wait,
        )

    def cancel_wait(self) -> None:
        if self.token is not None:
            with suppress(UserError):  # The external wait may already have timed out.
                fail_external_event(self.token, "MCP wait cancelled.")

    def settle(self, status: str, error: BaseException | None = None) -> None:
        self.pending.status = status if status in ("failed", "cancelled") else "completed"
        if self.work is None or self.registry is None:
            return
        self.token = None
        if status == "cancelled":
            self.work.cancel()
        else:
            if status == "failed" and error is None:
                error = RuntimeError("Remote MCP task failed.")
            self.registry.settle(self.work, error=error)


@dataclass(kw_only=True)
class MCPTaskEventBridge(WrapperToolset[Any]):
    """Marries `fastmcp[tasks]` execution with `fastmcp[events]` push completion.

    Intercepts calls to `task_tools` on the wrapped toolset:
      - `mode="wait"`: submits via `call_tool_task` and suspends on
        `wait_for_external_event(token)` until the push `MCPEventSubscriber`
        delivers the matching `EventOccurrence` (zero polling).
      - `mode="fire_and_wake"`: submits via `call_tool_task` and immediately
        returns `SubmittedTaskHandle`; when the push event arrives, triggers
        `on_wake(occurrence)` (e.g. Pax `host.submit_prompt(...)`).
    """

    client: Client
    subscriber: MCPEventSubscriber
    task_tools: frozenset[str] = field(default_factory=lambda: frozenset({"run_job"}))
    mode: Literal["wait", "fire_and_wake"] = "wait"
    correlation_arg: str = "job_id"
    correlation_event_key: str = "job_id"
    wait_timeout: float = 300.0
    on_wake: EventCallback | None = None

    _pending: dict[str, _Job] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self.subscriber.add_callback(self._handle_event)

    @property
    def pending_tasks(self) -> list[PendingMCPTask]:
        return [job.pending for job in self._pending.values()]

    async def _handle_event(self, occ: EventOccurrence) -> None:
        corr = occ.data.get(self.correlation_event_key)
        if not isinstance(corr, str) or (job := self._pending.get(corr)) is None:
            return  # Unrelated or duplicate event.
        if self.mode == "wait":
            if job.token is not None:
                resolve_external_event(job.token, occ.data)
                job.token = None
            return

        del self._pending[corr]
        job.settle(str(occ.data.get("status", "completed")))
        if self.on_wake is not None:
            await _invoke_callback(self.on_wake, occ)

    async def get_tools(self, ctx: RunContext[Any]) -> dict[str, ToolsetTool[Any]]:
        tools = dict(await super().get_tools(ctx))
        for name, tool in tools.items():
            if self._resolve_tool_name(name) is not None:
                definition = tool.tool_def
                hints = replace(definition.annotations or ToolAnnotations(), long_running=True)
                tools[name] = replace(tool, tool_def=replace(definition, annotations=hints))
        return tools

    def _resolve_tool_name(self, name: str) -> str | None:
        """Match bare tool name or prefixed `<prefix>_<tool>` against `task_tools`."""
        if name in self.task_tools:
            return name
        for target in self.task_tools:
            if name.endswith(f"_{target}") or name.endswith(f":{target}"):
                return target
        return None

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[Any],
        tool: ToolsetTool[Any],
    ) -> Any:
        remote_name = self._resolve_tool_name(name)
        if remote_name is None:
            return await super().call_tool(name, tool_args, ctx, tool)

        if not self.subscriber.running:
            await self.subscriber.start()

        args = dict(tool_args)
        corr_id = str(args.get(self.correlation_arg) or f"job-{uuid.uuid4().hex[:10]}")
        args[self.correlation_arg] = corr_id

        # Install one record before submitting. An instant push can arrive inside
        # call_tool_task(), and the external waiter already accepts replies then.
        if corr_id in self._pending:
            raise ValueError(f"MCP job {corr_id!r} is already pending.")
        job = _Job(PendingMCPTask(
            task_id="submitting", correlation_id=corr_id, tool_name=remote_name,
            event_name=self.subscriber.event_name,
        ))
        detached = self.mode == "fire_and_wake"
        job.register(ctx, detached=detached)
        self._pending[corr_id] = job
        task: ToolTask | None = None

        async def submit(token: str) -> None:
            nonlocal task
            job.token = token
            task = await call_tool_task(self.client, remote_name, args)
            job.pending.task_id = task.task_id

        try:
            if detached:
                task = await call_tool_task(self.client, remote_name, args)
                job.pending.task_id = task.task_id
                return SubmittedTaskHandle(
                    task_id=task.task_id, correlation_id=corr_id,
                    tool_name=remote_name, event_name=self.subscriber.event_name,
                ).model_dump()

            result = await wait_for_external_event(
                f"mcp_task:{corr_id}", ask=submit, timeout=timedelta(seconds=self.wait_timeout),
            )
            status = str(result.get("status", "completed")) if isinstance(result, dict) else "completed"
            job.settle(status)
            return result
        except BaseException as exc:
            job.settle("cancelled" if isinstance(exc, asyncio.CancelledError) else "failed", exc)
            if task is not None and not detached:
                # The run owns this wait. Ask the server to stop, preserving the
                # caller's cancellation or timeout if cancellation is unsupported.
                with suppress(Exception), anyio.move_on_after(2, shield=True):
                    await task.cancel()
            raise
        finally:
            if (not detached or task is None) and self._pending.get(corr_id) is job:
                del self._pending[corr_id]
