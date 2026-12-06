"""Sequence and apply Canvas tool writes against the authoritative surface model."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Literal

import anyio

from ara.core.canvas import A2UIPayload, CanvasError, SurfaceRecord, ThreadSurfaceState
from ara.core.canvas.binding_spec import ToolBinding
from ara.core.canvas.pointers import apply_pointer_patch, pointer_segments

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class BindingCall:
    thread_id: str
    record: SurfaceRecord
    action_id: str
    binding: ToolBinding
    args: dict[str, Any]
    actor: Literal["user", "model"]
    label: str
    sequence: int = 0
    committed: bool = False

    @property
    def instance_id(self) -> str:
        return self.record.instance_id

    def mark_committed(self) -> None:
        self.committed = True


def active_binding(
    state: ThreadSurfaceState, instance_id: str, action_id: str,
) -> tuple[SurfaceRecord, ToolBinding] | None:
    record = state.get_active(instance_id)
    if record is None or record.instance_id != instance_id or record.stale or record.owner_kind not in ("model", "module"):
        return None
    if not isinstance(record.payload, A2UIPayload):
        return None
    binding = record.payload.tool_bindings.get(action_id)
    return (record, binding) if binding is not None else None


class BindingOutcomes:
    def __init__(
        self, *,
        get_surface_lock: Callable[[str], AbstractAsyncContextManager[Any]],
        get_surface_state: Callable[[str], ThreadSurfaceState],
        commit_surface_state: Callable[..., Awaitable[Any]],
        run_handler: Callable[..., Awaitable[Any]] | None,
        is_open: Callable[[], bool],
    ) -> None:
        self.lock = get_surface_lock
        self.state = get_surface_state
        self.commit = commit_surface_state
        self.run_handler = run_handler
        self.is_open = is_open
        self._sequence = 0
        self._latest: dict[tuple[str, str], int] = {}
        self._paths: dict[tuple[str, str], dict[tuple[str, ...], int]] = {}

    def reserve(self, call: BindingCall, extra_paths: Mapping[str, Any]) -> None:
        """Reserve target paths while holding the thread's surface lock."""
        self._sequence += 1
        call.sequence = self._sequence
        self._latest[(call.thread_id, call.instance_id)] = call.sequence
        if call.record.placement != "canvas":
            return
        binding = call.binding
        paths = {
            pointer_segments(path)
            for path in (*extra_paths, binding.loading_path, binding.error_path, binding.result_path)
            if path is not None
        }
        if not paths:
            return
        owners = self._paths.setdefault((call.thread_id, call.instance_id), {})
        for existing in tuple(owners):
            if any(_overlaps(existing, path) for path in paths):
                del owners[existing]
        owners.update(dict.fromkeys(paths, call.sequence))

    def owns(self, call: BindingCall, path: str) -> bool:
        owners = self._paths.get((call.thread_id, call.instance_id), {})
        return owners.get(pointer_segments(path)) == call.sequence

    def is_latest(self, call: BindingCall) -> bool:
        return self._latest.get((call.thread_id, call.instance_id)) == call.sequence

    def release(self, call: BindingCall) -> None:
        key = (call.thread_id, call.instance_id)
        if self._latest.get(key) == call.sequence:
            self._latest.pop(key, None)
        owners = self._paths.get(key)
        if owners is not None:
            for path in tuple(owners):
                if owners[path] == call.sequence:
                    del owners[path]
            if not owners:
                self._paths.pop(key, None)

    def clear(self, thread_id: str | None = None) -> None:
        if thread_id is None:
            self._paths.clear()
            self._latest.clear()
        else:
            for key in tuple(self._latest):
                if key[0] == thread_id:
                    self._latest.pop(key, None)
            for key in tuple(self._paths):
                if key[0] == thread_id:
                    self._paths.pop(key, None)

    async def write_loading(self, call: BindingCall, mirror_patch: dict[str, Any]) -> None:
        """Apply the start patch while the caller holds the surface lock."""
        if call.record.placement != "canvas":
            return
        patch = dict(mirror_patch)
        if call.binding.loading_path:
            patch[call.binding.loading_path] = True
        if call.binding.error_path:
            patch[call.binding.error_path] = ""
        if patch:
            state = self.state(call.thread_id)
            await self.write_patch(state, call, patch)

    async def write_patch(
        self, state: ThreadSurfaceState, call: BindingCall, patch: dict[str, Any],
    ) -> None:
        record = state.get_active(call.instance_id)
        if record is None or record.placement != "canvas" or not isinstance(record.payload, A2UIPayload):
            return
        data_model = apply_pointer_patch(record.payload.data_model, patch)
        # The tool-owned output paths may be large. User draft request limits do not apply.
        next_state, commit, _ = state.update_surface(
            surface_ref=call.instance_id, actor=call.actor, data_model=data_model,
        )
        await self.commit(call.thread_id, next_state, commit, via_active_stream=False)


def _overlaps(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    length = min(len(left), len(right))
    return left[:length] == right[:length]


def _outcome_patch(
    binding: ToolBinding, result: Any, error: str | None, *, cancelled: bool,
) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    if not cancelled:
        if error is None and binding.result_path:
            patch[binding.result_path] = result
        if binding.error_path:
            patch[binding.error_path] = error or ""
    if binding.loading_path:
        patch[binding.loading_path] = False
    return patch


async def _run_result_handler(
    outcomes: BindingOutcomes, call: BindingCall, payload: A2UIPayload,
    data_model: dict[str, Any], result: Any,
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    if not (payload.handler_code and call.binding.on_result_action and outcomes.run_handler):
        return data_model, {}, None
    handler = await outcomes.run_handler(
        payload.handler_code, action=call.binding.on_result_action, state=data_model,
        context={"result": result, "args": call.args, "actor": call.actor},
    )
    if not handler.handled:
        return data_model, {}, None
    return (
        handler.data_model if handler.data_model is not None else data_model,
        {"components": handler.components, "remove_component_ids": handler.remove_component_ids,
         "title": handler.title},
        handler.message,
    )


async def apply_binding_outcome(
    outcomes: BindingOutcomes, call: BindingCall, *, result: Any = None,
    error: str | None = None, cancelled: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """Commit owned paths and run a result handler only for the latest live binding."""
    async with outcomes.lock(call.thread_id):
        state = outcomes.state(call.thread_id)
        record = state.get_active(call.instance_id)
        initial = call.record.payload
        if (
            record is None or record.placement != call.record.placement
            or not isinstance(record.payload, A2UIPayload) or not isinstance(initial, A2UIPayload)
        ):
            return None, None
        payload = record.payload
        current = (
            payload.tool_bindings.get(call.action_id) == call.binding
            and initial.handler_code == payload.handler_code
            and initial.components == payload.components
        )
        patch = _outcome_patch(call.binding, result, error, cancelled=cancelled or not current)
        owns_all = True
        if record.placement == "canvas":
            owns_all = all(outcomes.owns(call, path) for path in patch)
            patch = {path: value for path, value in patch.items() if outcomes.owns(call, path)}
        try:
            data_model = apply_pointer_patch(payload.data_model, patch) if patch else payload.data_model
        except ValueError:
            # A newer edit can remove an array element addressed by an older tool.
            patch = {path: value for path, value in patch.items() if path == call.binding.loading_path}
            data_model = _apply_cleanup_patch(payload.data_model, patch)
            owns_all = False
        handler_updates: dict[str, Any] = {}
        message = None
        if error is None and not cancelled and current and owns_all and outcomes.is_latest(call) and outcomes.is_open():
            try:
                data_model, handler_updates, message = await _run_result_handler(
                    outcomes, call, payload, data_model, result,
                )
            except Exception as exc:
                logger.warning("Canvas on_result_action %r failed: %s", call.binding.on_result_action, exc)
                path = call.binding.error_path
                if path and (record.placement != "canvas" or outcomes.owns(call, path)):
                    data_model = _apply_cleanup_patch(data_model, {path: str(exc)})
        if record.placement != "canvas":
            return (data_model if data_model != payload.data_model else None), message
        if outcomes.state(call.thread_id) is not state:
            return None, None
        await _commit_outcome(
            outcomes, state, call, data_model, handler_updates,
            error=error, record_interaction=current and owns_all and not cancelled,
            on_committed=call.mark_committed if current and not cancelled else None,
        )
        return data_model, message


def _apply_cleanup_patch(data_model: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    try:
        return apply_pointer_patch(data_model, patch)
    except ValueError:
        return data_model


async def _commit_outcome(
    outcomes: BindingOutcomes, state: ThreadSurfaceState, call: BindingCall,
    data_model: dict[str, Any], handler_updates: dict[str, Any], *,
    error: str | None, record_interaction: bool, on_committed: Callable[[], None] | None,
) -> None:
    record = state.get_active(call.instance_id)
    assert record is not None and isinstance(record.payload, A2UIPayload)
    if data_model != record.payload.data_model or any(handler_updates.values()):
        try:
            next_state, commit, _ = state.update_surface(
                surface_ref=call.instance_id, actor=call.actor,
                data_model=data_model, **handler_updates,
            )
        except CanvasError:
            loading = call.binding.loading_path
            if loading and outcomes.owns(call, loading):
                await outcomes.write_patch(state, call, {loading: False})
            raise
    elif record_interaction:
        next_state, commit = state.record_interaction(
            instance_id=call.instance_id, action_id=call.action_id, label=call.label,
            status="failed" if error else "completed",
        )
    else:
        return
    if next_state is not state:
        await outcomes.commit(
            call.thread_id, next_state, commit, via_active_stream=False, on_committed=on_committed,
        )


async def settle_cancelled(outcomes: BindingOutcomes, call: BindingCall) -> None:
    """Finish a loading cleanup even if the caller is cancelled again while it waits."""
    async def cleanup() -> None:
        try:
            await apply_binding_outcome(outcomes, call, error="cancelled", cancelled=True)
        except Exception:
            logger.warning("Failed to clear cancelled Canvas binding", exc_info=True)

    task = asyncio.create_task(cleanup())
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
    task.result()
