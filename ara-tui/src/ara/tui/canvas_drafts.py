"""Keep Canvas form edits local until blur, submit, or an explicit control change."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ara.core.canvas.pointers import apply_pointer_patch

if TYPE_CHECKING:
    from ara.tui.canvas_controller import CanvasController


def pointer_delta(
    before: dict[str, Any], after: dict[str, Any], parent: str = "",
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Return changed JSON pointers, keeping updates to existing array elements narrow."""
    patch: dict[str, Any] = {}
    deletes: list[str] = []
    for key in dict.fromkeys((*before, *after)):
        path = parent + "/" + key.replace("~", "~0").replace("/", "~1")
        if key not in after:
            deletes.append(path)
        elif key not in before:
            patch[path] = after[key]
        else:
            _diff_value(before[key], after[key], path, patch, deletes)
    return patch, tuple(deletes)


def _diff_value(
    before: Any, after: Any, path: str, patch: dict[str, Any], deletes: list[str],
) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        assignments, removals = pointer_delta(before, after, path)
        patch.update(assignments)
        deletes.extend(removals)
    elif isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for index, (old, new) in enumerate(zip(before, after, strict=True)):
            _diff_value(old, new, f"{path}/{index}", patch, deletes)
    elif type(before) is not type(after) or before != after:
        patch[path] = after


@dataclass(frozen=True, eq=False)
class DraftEdit:
    value: Any = None
    delete: bool = False


class CanvasDrafts:
    """Serialize patches per tile and retain newer edits while a write is in flight."""

    def __init__(self, canvas: CanvasController) -> None:
        self._canvas = canvas
        self._pending: dict[str, dict[str, DraftEdit]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._scheduled: dict[str, asyncio.Task[None]] = {}

    def stage(self, instance_id: str, patch: dict[str, Any], deletes: tuple[str, ...] = ()) -> None:
        changes = {path: DraftEdit(deepcopy(value)) for path, value in patch.items()}
        changes.update((path, DraftEdit(delete=True)) for path in deletes)
        if not changes:
            return
        edits = self._pending.setdefault(instance_id, {})
        for path, edit in changes.items():
            edits.pop(path, None)
            edits[path] = edit

    def overlay(self, instance_id: str, model: dict[str, Any]) -> dict[str, Any]:
        return self._apply(model, self._pending.get(instance_id, {}))

    @staticmethod
    def _apply(model: dict[str, Any], edits: dict[str, DraftEdit]) -> dict[str, Any]:
        for path, edit in edits.items():
            if edit.delete:
                model = apply_pointer_patch(model, {}, (path,))
            else:
                model = apply_pointer_patch(model, {path: edit.value})
        return model

    def schedule(self, instance_id: str) -> None:
        if instance_id not in self._pending or instance_id in self._scheduled:
            return

        async def write_after_input() -> None:
            try:
                await asyncio.sleep(0.08)
                if not self._canvas.actions.draft_paused(instance_id):
                    await self.flush(instance_id)
            finally:
                self._scheduled.pop(instance_id, None)

        self._scheduled[instance_id] = asyncio.create_task(write_after_input(), name="ara-tui-canvas-draft")

    async def flush(self, instance_id: str) -> bool:
        if instance_id not in self._pending:
            return True
        async with self._locks.setdefault(instance_id, asyncio.Lock()):
            app = self._canvas.app
            thread_id = app.transport.thread_id
            while edits := self._pending.get(instance_id):
                sent = dict(edits)
                model = self._canvas.surface_data(instance_id)
                if model is None or app.state.active_thread_id != thread_id:
                    return False
                try:
                    patch, deletes = pointer_delta(model, self._apply(model, sent))
                    result = await app.transport.patch_surface_data(
                        instance_id, patch=patch, deletes=deletes, client_mutation_id=uuid4().hex,
                    ) if patch or deletes else {}
                    if result.get("ok") is False:
                        raise ValueError(result.get("detail") or result.get("message") or "Canvas draft rejected.")
                    if app.transport.thread_id != thread_id:
                        return False
                    for path, edit in sent.items():
                        if edits.get(path) is edit:
                            del edits[path]
                    if not edits:
                        self._pending.pop(instance_id, None)
                    await self._canvas.apply_commit(result.get("commit"))
                except Exception as exc:
                    for path, edit in sent.items():
                        if edits.get(path) is edit:
                            del edits[path]
                    if not edits:
                        self._pending.pop(instance_id, None)
                    await self._canvas.notice(f"Canvas draft failed: {exc}")
                    return False
            return True

    def prune(self, live_ids: set[str]) -> None:
        for instance_id in self._pending.keys() - live_ids:
            self._pending.pop(instance_id)
        for instance_id in self._locks.keys() - live_ids:
            self._locks.pop(instance_id)

    async def reset(self) -> None:
        tasks = tuple(self._scheduled.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._pending.clear()
        self._locks.clear()
