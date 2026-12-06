"""Mirror agent MCP calls and coalesce bounded automatic Canvas refreshes."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic_core import to_jsonable_python

from ara.core.a2ui import extract_button_actions
from ara.core.canvas import A2UIPayload
from ara.core.canvas.binding_spec import ToolBinding, tool_name_matches
from ara.core.codrive.activity import CanvasActivityEvent
from ara.core.codrive.args import compact_args_preview, normalize_mcp_result, summarize_tool_result
from ara.core.codrive.outcomes import BindingCall, BindingOutcomes, apply_binding_outcome, settle_cancelled
from ara.core.codrive.policy import ResolvedMCPToolInfo

logger = logging.getLogger(__name__)

_JobKey = tuple[str, str, str]
_CallKey = tuple[str, str, str, str]


@dataclass
class _Refresh:
    pending: ToolBinding | None
    finished: asyncio.Future[None]


class BindingMirrors:
    def __init__(
        self, outcomes: BindingOutcomes, publish: Callable[[str, CanvasActivityEvent], None],
        spawn: Callable[[Awaitable[Any]], None] | None,
        run_automatic: Callable[[str, str, str, ToolBinding], Awaitable[None]],
    ) -> None:
        self._outcomes = outcomes
        self._publish = publish
        self._spawn = spawn
        self._run_automatic = run_automatic
        self._mirrors: dict[_CallKey, list[tuple[BindingCall, CanvasActivityEvent]]] = {}
        self._refreshes: dict[_JobKey, _Refresh] = {}
        self._slots = asyncio.Semaphore(4)

    def clear(self, thread_id: str | None) -> None:
        for registry in (self._mirrors, self._refreshes):
            for key in tuple(registry):
                if thread_id is None or key[0] == thread_id:
                    registry.pop(key, None)

    async def on_agent_tool_start(
        self, *, thread_id: str, server_name: str, raw_tool_name: str,
        exposed_name: str, args: Mapping[str, Any], call_id: str, activity_scope_id: str | None = None,
    ) -> None:
        key = (thread_id, server_name, raw_tool_name, call_id)
        tool = ResolvedMCPToolInfo(server_name, raw_tool_name, exposed_name)
        await self._start_mirrors_for_scope(key, thread_id, tool, args)
        if activity_scope_id is not None and activity_scope_id != thread_id:
            await self._start_mirrors_for_scope(key, activity_scope_id, tool, args, modules_only=True)

    async def _start_mirrors_for_scope(
        self, key: _CallKey, scope_id: str, tool: ResolvedMCPToolInfo,
        args: Mapping[str, Any], *, modules_only: bool = False,
    ) -> None:
        owner_kinds = ("module",) if modules_only else ("model", "module")
        async with self._outcomes.lock(scope_id):
            if not self._outcomes.is_open():
                return
            for record in self._outcomes.state(scope_id).active_canvas_records():
                payload = record.payload
                if record.owner_kind not in owner_kinds or record.stale or not isinstance(payload, A2UIPayload):
                    continue
                for action, binding in payload.tool_bindings.items():
                    if binding.mirror != "off" and tool_name_matches(
                        binding.tool, server_name=tool.server_name, raw_tool_name=tool.raw_tool_name,
                        exposed_name=tool.exposed_name,
                    ):
                        call = BindingCall(scope_id, record, action, binding, dict(args), "model", tool.exposed_name)
                        await self._start_mirror(key, call, payload)
                        break

    async def _start_mirror(self, key: _CallKey, call: BindingCall, payload: A2UIPayload) -> None:
        is_module_tile = call.record.owner_kind == "module"
        patch = (
            {}
            if is_module_tile
            else {
                path: to_jsonable_python(call.args[name])
                for name, path in call.binding.input_map.items()
                if name in call.args and not path.startswith("@page/")
            }
        )
        if not is_module_tile:
            self._outcomes.reserve(call, patch)
        component_id = next((
            component for component, action in extract_button_actions(payload.components).items()
            if action == call.action_id
        ), None)
        activity = CanvasActivityEvent(
            call_id=key[-1], thread_id=call.thread_id, instance_id=call.instance_id,
            surface_id=call.record.surface_id, page_id=call.record.page_id, action_id=call.action_id,
            component_id=component_id, actor="model", tool=call.label, phase="running",
            args_preview=compact_args_preview(call.args),
        )
        self._mirrors.setdefault(key, []).append((call, activity))
        self._publish(call.thread_id, activity)
        if is_module_tile:
            # Non-destructive mirroring: persistent module tiles receive ephemeral activity overlays only.
            return
        try:
            await self._outcomes.write_loading(call, patch)
        except Exception:
            logger.debug("Canvas mirror start patch failed", exc_info=True)

    async def on_agent_tool_finish(
        self, *, thread_id: str, server_name: str, raw_tool_name: str, exposed_name: str,
        args: Mapping[str, Any], call_id: str, result: Any = None, error: str | None = None,
        phase: Literal["completed", "failed", "cancelled"] = "completed", duration_ms: int = 0,
    ) -> None:
        mirrored = deque(self._mirrors.pop((thread_id, server_name, raw_tool_name, call_id), []))
        cancelled = phase == "cancelled"
        try:
            normalized = normalize_mcp_result(result) if error is None and not cancelled and mirrored else None
        except Exception as exc:
            normalized, error = None, str(exc) or type(exc).__name__
        terminal = "cancelled" if cancelled else ("failed" if error else "completed")
        summary = "cancelled" if cancelled else (error or summarize_tool_result(normalized))
        try:
            while mirrored:
                call, activity = mirrored[0]
                if call.record.owner_kind != "module":
                    try:
                        if cancelled:
                            await settle_cancelled(self._outcomes, call)
                        else:
                            await apply_binding_outcome(self._outcomes, call, result=normalized, error=error)
                    except Exception:
                        logger.debug("Canvas mirror outcome failed", exc_info=True)
                self._publish(call.thread_id, activity.model_copy(
                    update={"phase": terminal, "summary": summary, "duration_ms": duration_ms},
                ))
                mirrored.popleft()
                if call.record.owner_kind != "module":
                    self._outcomes.release(call)
        except asyncio.CancelledError:
            for call, activity in mirrored:
                if call.record.owner_kind != "module" and not call.committed:
                    await settle_cancelled(self._outcomes, call)
                self._publish(call.thread_id, activity.model_copy(update={
                    "phase": terminal if call.committed else "cancelled",
                    "summary": summary if call.committed else "cancelled",
                    "duration_ms": duration_ms,
                }))
            raise
        finally:
            for call, _ in mirrored:
                if call.record.owner_kind != "module":
                    self._outcomes.release(call)
        if terminal == "completed":
            self.schedule_refresh(thread_id, ResolvedMCPToolInfo(server_name, raw_tool_name, exposed_name))

    def _targets(
        self, thread_id: str, predicate: Callable[[str, str, ToolBinding], bool],
    ) -> list[tuple[_JobKey, ToolBinding]]:
        if not self._outcomes.is_open():
            return []
        return [
            ((thread_id, record.instance_id, action), binding)
            for record in self._outcomes.state(thread_id).active_canvas_records()
            if record.owner_kind in ("model", "module") and not record.stale and isinstance(record.payload, A2UIPayload)
            for action, binding in record.payload.tool_bindings.items()
            if binding.confirm is not True and predicate(record.instance_id, action, binding)
        ]

    async def hydrate_on_load(self, thread_id: str, instance_ids: Sequence[str] | None) -> None:
        allowed = set(instance_ids) if instance_ids is not None else None
        targets = self._targets(thread_id, lambda iid, _act, b: b.on_load and (allowed is None or iid in allowed))
        await self._run_targets(targets)

    def schedule_refresh(
        self, thread_id: str, tool: ResolvedMCPToolInfo, *, exclude: tuple[str, str] | None = None,
    ) -> None:
        if self._spawn is None:
            return

        def watches(instance_id: str, action: str, binding: ToolBinding) -> bool:
            return (instance_id, action) != exclude and any(
                tool_name_matches(
                    name, server_name=tool.server_name, raw_tool_name=tool.raw_tool_name, exposed_name=tool.exposed_name,
                )
                for name in binding.refresh_on
            )

        for key, binding in self._targets(thread_id, watches):
            job, created = self._queue_refresh(key, binding)
            if created:
                self._spawn(self._run_refresh(key, job))

    async def _run_targets(self, targets: list[tuple[_JobKey, ToolBinding]]) -> None:
        await asyncio.gather(*(self._request_refresh(key, binding) for key, binding in targets))

    def _queue_refresh(self, key: _JobKey, binding: ToolBinding) -> tuple[_Refresh, bool]:
        existing = self._refreshes.get(key)
        if existing is not None:
            existing.pending = binding
            return existing, False
        job = _Refresh(binding, asyncio.get_running_loop().create_future())
        self._refreshes[key] = job
        return job, True

    async def _request_refresh(self, key: _JobKey, binding: ToolBinding) -> None:
        job, created = self._queue_refresh(key, binding)
        if created:
            await self._run_refresh(key, job)
        else:
            await asyncio.shield(job.finished)

    async def _run_refresh(self, key: _JobKey, job: _Refresh) -> None:
        try:
            while job.pending is not None and self._refreshes.get(key) is job:
                async with self._slots:
                    if self._refreshes.get(key) is not job:
                        return
                    current, job.pending = job.pending, None
                    try:
                        await self._run_automatic(*key, current)
                    except Exception:
                        logger.debug("Automatic Canvas binding failed for %s", key, exc_info=True)
        finally:
            if self._refreshes.get(key) is job:
                del self._refreshes[key]
            job.finished.set_result(None)
