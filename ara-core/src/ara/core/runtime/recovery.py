"""Cross-process turn locks, durable step stores, and interrupted-run reconciliation."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from ara.core.sessions import _validate_session_id, sanitize_resumed_messages

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class RunRecovery:
    """Session run locks and reconciliation of interrupted durable runs."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def session_run_lock_path(self, thread_id: str) -> Path | None:
        rt = self._rt
        if rt._session_store is None:
            return None
        try:
            safe_id = _validate_session_id(thread_id)
        except ValueError:
            return None
        return rt._session_store.sessions_dir / f".{safe_id}.run.lock"

    def try_acquire_session_run_lock(self, thread_id: str) -> int | None:
        """Acquire a non-blocking cross-process advisory lock for an active turn on `thread_id`."""
        path = self.session_run_lock_path(thread_id)
        if path is None:
            return -1
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        if os.name == "posix":
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return None
        return fd

    @staticmethod
    def release_session_run_lock(fd: int | None) -> None:
        if fd is None or fd < 0:
            return
        try:
            if os.name == "posix":
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    async def ensure_thread_reconciled(self, thread_id: str) -> None:
        rt = self._rt
        meta = rt.owned_session(thread_id, exact=False)
        if (
            rt._session_store is None or meta is None or not meta.active_step_run_id
            or rt._runs.is_thread_running(meta.session_id) or meta.session_id in rt._detached_run_tasks
        ):
            return
        async with rt._lock_for_thread(meta.session_id):
            await self.reconcile_thread_locked(meta.session_id)

    def new_step_store(self, thread_id: str):
        from pydantic_ai_harness.step_persistence import SqliteStepStore

        rt = self._rt
        layout = rt._profiles.state_for(thread_id)
        layout.ensure()
        return SqliteStepStore(database=layout.steps_db, max_snapshots_per_run=16)

    async def reconcile_thread_locked(self, thread_id: str, *, live_failure: bool = False) -> None:
        from pydantic_ai.messages import (
            SYNTHESIZED_TOOL_RETURN_METADATA_KEY, ModelRequest, ToolReturnPart,
        )
        from pydantic_ai_harness.step_persistence.recovery import inspect_recovery

        rt = self._rt
        store = rt._session_store
        if store is None:
            return
        try:
            meta = store.load_meta(thread_id, exact=True)
        except FileNotFoundError:
            return
        if (run_id := meta.active_step_run_id) is None:
            return
        if not live_failure and meta.active_step_runtime_id == rt._runtime_id and (
            rt._runs.is_thread_running(thread_id) or thread_id in rt._detached_run_tasks
        ):
            return
        probe_fd: int | None = None
        if not live_failure:
            # Verify across processes (e.g. `ara tui` or `ara run` sharing this session store)
            # that no live owner holds the turn lock before treating `active_step_run_id` as orphaned.
            probe_fd = await asyncio.to_thread(self.try_acquire_session_run_lock, thread_id)
            if probe_fd is None:
                return
        try:
            try:
                meta = store.load_meta(thread_id, exact=True)
            except FileNotFoundError:
                return
            if (run_id := meta.active_step_run_id) is None:
                return
            _, raw = await asyncio.to_thread(store.load, thread_id, sanitize=False)
            try:
                info = await inspect_recovery(store=rt._new_step_store(thread_id), run_id=run_id)
            except LookupError:
                # A worker may stop before Harness has registered the run.
                info = None
            unresolved = {effect.tool_call_id for effect in info.unresolved} if info else set()
            messages = sanitize_resumed_messages(info.latest.messages if info and info.latest else raw)
            if unresolved:
                warning = (
                    "Interrupted: worker stopped while this tool call was in flight (side effects unknown). "
                    "Do not re-run automatically without verifying workspace state or asking the user."
                )
                messages = [
                    replace(message, parts=[
                        replace(part, content=warning)
                        if isinstance(part, ToolReturnPart) and part.tool_call_id in unresolved
                        and (part.metadata or {}).get(SYNTHESIZED_TOOL_RETURN_METADATA_KEY) else part
                        for part in message.parts
                    ]) if isinstance(message, ModelRequest) else message
                    for message in messages
                ]
            notice = (
                "The previous run was interrupted. In-flight tools may have changed workspace state."
                if unresolved else "The previous run was interrupted. Its saved progress was recovered."
            )
            if live_failure and not unresolved:
                notice = None
            summary = await asyncio.to_thread(
                store.commit_recovery, thread_id, expected_active_step_run_id=run_id,
                messages=messages, run_outcome="failed", recovery_notice=notice,
            )
            if summary is not None:
                rt._thread_histories[thread_id] = messages
                if thread_id == rt._thread_id:
                    rt.message_history = messages
                rt._sessions.broadcast_session_updated(summary)
        finally:
            self.release_session_run_lock(probe_fd)
