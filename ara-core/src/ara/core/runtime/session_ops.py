"""Persisted session CRUD, lifecycle metadata, fork/resume, snapshots, and canonical history."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import anyio
from ag_ui.core import CustomEvent, MessagesSnapshotEvent
from pydantic_ai.messages import ModelMessage

from ara.core.a2ui import ThreadSurfaceStore
from ara.core.protocol import SESSION_DELETED_EVENT_NAME, SESSION_UPDATED_EVENT_NAME
from ara.core.sessions import (
    RunOutcome,
    SessionStore,
    SessionSummary,
    TurnNode,
    validate_session_id,
    derive_title_from_text,
    list_user_turns,
    slice_messages_through_turn,
)
from ara.core.step_retention import idle_session, purge_steps
from ara.perf import should_measure_op
from ara.providers import format_model_display_name
from ara.telemetry import log_event

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


logger = logging.getLogger("ara.core.session")


class SessionOps:
    """Session persistence operations bound to one runtime."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def save_session(
        self,
        *,
        messages: Sequence[ModelMessage] | None = None,
        thread_id: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        use_default_effort: bool = True,
        run_outcome: RunOutcome | None = None,
        agent_name: str | None = None,
        clear_active_step: bool = False,
    ) -> SessionSummary | None:
        """Persist current conversation history when persistence is enabled.

        `run_outcome` stamps how the run that produced this history ended, in the same write.
        """
        rt = self._rt
        if rt._session_store is None:
            return None
        hist = list(rt.message_history if messages is None else messages)
        if not hist:
            return None
        tid = thread_id or rt._thread_id
        wt = rt._thread_worktrees.get(tid)
        surfaces = rt._a2ui_stores.get(tid)
        summary = rt._session_store.save(
            session_id=tid,
            workspace_dir=rt.workspace_dir,
            agent_name=agent_name or rt._default_profile.name,
            clear_active_step=clear_active_step,
            model=model or rt._model_label,
            reasoning_effort=(
                rt._reasoning_effort
                if (reasoning_effort is None and use_default_effort)
                else reasoning_effort
            ),
            messages=hist,
            model_surfaces=surfaces.model_checkpoint() if surfaces is not None else None,
            worktree_path=str(wt[0]) if wt else None,
            branch=wt[1] if wt else None,
            lifecycle=(
                {"last_run_status": run_outcome, "last_run_completed_at": datetime.now(UTC)}
                if run_outcome is not None
                else None
            ),
        )
        if not should_measure_op():
            log_event(
                logger,
                logging.DEBUG,
                "Saved session",
                event="session.save",
                session_id=summary.session_id,
                count=summary.message_count,
                model=summary.model,
            )
        return summary

    def list_sessions(
        self,
        *,
        all_workspaces: bool = False,
        query: str | None = None,
        include_archived: bool = True,
        limit: int = 50,
    ) -> list[SessionSummary]:
        """List persisted sessions newest-first."""
        rt = self._rt
        store = rt._session_store or SessionStore()
        return store.list(
            workspace_dir=None if all_workspaces else rt.workspace_dir,
            query=query,
            include_archived=include_archived,
            limit=limit,
        )

    def get_session(self, session_id: str) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Read a persisted session WITHOUT mutating runtime-global thread/model state."""
        rt = self._rt
        store = rt._session_store or SessionStore()
        summary, messages = store.load(session_id)
        if summary.session_id not in rt._thread_histories:
            rt._thread_histories[summary.session_id] = list(messages)
        if summary.worktree_path and summary.branch and Path(summary.worktree_path).is_dir():
            rt._thread_worktrees.setdefault(
                summary.session_id, (Path(summary.worktree_path), summary.branch)
            )
        return summary, rt._canvas.snapshot_with_surfaces(summary.session_id, messages)

    def broadcast_session_updated(self, summary: SessionSummary) -> None:
        rt = self._rt
        rt._record_journal_event(
            "",
            CustomEvent(
                name=SESSION_UPDATED_EVENT_NAME,
                value={"summary": summary.model_dump(mode="json")},
            ),
        )

    def create_session(
        self,
        session_id: str | None = None,
        *,
        title: str | None = None,
        agent: str | None = None,
    ) -> SessionSummary:
        """Create and persist an empty session immediately (idempotent if already persisted)."""
        rt = self._rt
        tid = (session_id or str(uuid4())).strip()
        store = rt._session_store or SessionStore()
        existing = rt.owned_session(tid)
        if existing is not None and (existing.message_count or agent is None):
            if agent is not None:
                rt._resolve_thread_profile(tid, requested_agent=agent)
            return existing
        profile = rt._resolve_thread_profile(tid, requested_agent=agent)
        chat_dir = None
        if rt.is_chats_worker and existing is None:
            from ara.core.context_store import allocate_chat

            chat_dir = str(allocate_chat(tid).workspace)
        wt = rt._thread_worktrees.get(tid)
        summary = store.save(
            session_id=tid,
            workspace_dir=rt.workspace_dir,
            agent_name=profile.name,
            project_id="scratch" if rt.is_chats_worker else None,
            thread_workspace_dir=chat_dir,
            model=rt._model_label,
            reasoning_effort=rt._reasoning_effort,
            messages=rt._thread_histories.get(tid, ()),
            title=title,
            worktree_path=str(wt[0]) if wt else None,
            branch=wt[1] if wt else None,
            record_metrics=False,
            create_only=existing is None,
        )
        if summary.workspace_dir != str(rt.workspace_dir):
            raise FileNotFoundError("Session not found.")
        if summary.message_count == 0:
            rt._thread_histories.setdefault(tid, [])
        self.broadcast_session_updated(summary)
        return summary

    async def create_session_async(self, session_id: str | None, *, title: str | None, agent: str | None):
        rt = self._rt
        tid = validate_session_id((session_id or str(uuid4())).strip())
        async with rt._lock_for_thread(tid):
            return rt.create_session(tid, title=title, agent=agent)

    def ensure_session_persisted_for_prompt(
        self,
        thread_id: str,
        prompt: str,
        *,
        model: str,
        reasoning_effort: str | None,
        use_default_effort: bool,
        existing_messages: Sequence[ModelMessage],
        pending_messages: Sequence[ModelMessage] | None = None,
        agent_name: str | None = None,
        active_step: tuple[str, str, datetime] | None = None,
    ) -> SessionSummary | None:
        """Persist a thread (including the submitted user prompt) at turn start so mid-turn errors or crashes never lose it."""
        rt = self._rt
        if rt._session_store is None:
            return None
        store = rt._session_store
        derived = derive_title_from_text(prompt)
        wt = rt._thread_worktrees.get(thread_id)

        def save(title: str | None) -> SessionSummary:
            return store.save(
                session_id=thread_id,
                workspace_dir=rt.workspace_dir,
                agent_name=agent_name or rt._default_profile.name,
                active_step=active_step,
                recovery_notice=None,
                model=model,
                reasoning_effort=(
                    rt._reasoning_effort
                    if (reasoning_effort is None and use_default_effort)
                    else reasoning_effort
                ),
                messages=pending_messages if pending_messages is not None else existing_messages,
                title=title,
                worktree_path=str(wt[0]) if wt else None,
                branch=wt[1] if wt else None,
                record_metrics=False,
            )

        try:
            existing = store.load_meta(thread_id, exact=True)
        except FileNotFoundError:
            return save(derived or None)
        if active_step is not None or pending_messages is not None or (not existing.title and derived):
            return save(None if existing.title else (derived or None))
        return None

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        settled: bool | None = None,
        snoozed_until: datetime | None = None,
        clear_snooze: bool = False,
        visited: bool = False,
        unread: bool = False,
        exact: bool = True,
    ) -> SessionSummary:
        """Atomically update persisted session metadata and thread lifecycle state.

        Lifecycle arguments: `settled` folds the thread away (and drops any snooze) or brings
        it back; `snoozed_until` hides it until then (and un-settles it); `clear_snooze` wakes
        it now; `visited` marks the latest run as seen; `unread` marks it unseen again.
        Settling or snoozing is itself an acknowledgement, so both also mark the run as seen.
        """
        rt = self._rt
        store = rt._session_store or SessionStore()
        now = datetime.now(UTC)
        lifecycle: dict[str, Any] = {}
        if settled is not None or unread:
            existing = store.load_meta(session_id, exact=exact)
        if settled is True:
            # Re-settling an already settled thread keeps its place on the shelf.
            lifecycle.update(
                settled=True,
                settled_at=existing.settled_at if existing.settled and existing.settled_at else now,
                snoozed_until=None,
            )
        elif settled is False:
            lifecycle.update(settled=False, settled_at=None, unsettled_at=now)
        if snoozed_until is not None:
            lifecycle.update(snoozed_until=snoozed_until, settled=False, settled_at=None)
        elif clear_snooze:
            lifecycle["snoozed_until"] = None
        if visited or settled is True or snoozed_until is not None:
            lifecycle["last_visited_at"] = now
        elif unread:
            completed_at = existing.last_run_completed_at
            lifecycle["last_visited_at"] = (
                completed_at - timedelta(milliseconds=1) if completed_at is not None else None
            )
        summary = store.update_meta(
            session_id,
            title=title,
            pinned=pinned,
            archived=archived,
            lifecycle=lifecycle or None,
            exact=exact,
        )
        self.broadcast_session_updated(summary)
        return summary

    def record_run_lifecycle(self, thread_id: str, outcome: RunOutcome | None) -> None:
        """Persist run-driven lifecycle changes: a new run brings a settled or snoozed thread
        back (`outcome=None`), and a finished run stamps what the unread state derives from."""
        rt = self._rt
        store = rt._session_store
        if store is None:
            return
        try:
            if outcome is None:
                meta = store.load_meta(thread_id, exact=True)
                if not meta.settled and meta.snoozed_until is None:
                    return  # the common case: no file rewrite at run start
                lifecycle: dict[str, Any] = {
                    "settled": False,
                    "settled_at": None,
                    "unsettled_at": datetime.now(UTC),
                    "snoozed_until": None,
                }
            else:
                lifecycle = {
                    "last_run_status": outcome,
                    "last_run_completed_at": datetime.now(UTC),
                }
            summary = store.update_meta(thread_id, lifecycle=lifecycle, exact=True)
        except (FileNotFoundError, ValueError, OSError):
            return  # never persisted (or unreadable): there is no thread row to update
        self.broadcast_session_updated(summary)

    def delete_session(self, session_id: str, *, exact: bool = False) -> bool:
        """Delete a persisted session by exact ID (or unambiguous prefix when `exact=False`).

        Refuses deletion (`ValueError`) only while a turn is actively running on
        that session. Deleting the currently loaded idle session resets the
        runtime to a fresh thread ID.
        """
        rt = self._rt
        cleaned = session_id.strip()
        if rt._runs.is_thread_running(cleaned):
            raise ValueError("Cannot delete a session while a turn is actively running.")
        store = rt._session_store or SessionStore()
        if not exact:
            try:
                cleaned = store.resolve_session_id(cleaned)
            except FileNotFoundError:
                return False
            if rt._runs.is_thread_running(cleaned):
                raise ValueError("Cannot delete a session while a turn is actively running.")
        with idle_session(store, cleaned):
            if rt.owned_session(cleaned) is not None:
                purge_steps(rt._profiles.state_for(cleaned).steps_db, cleaned)
            return self.delete_idle_session(cleaned, store)

    def delete_idle_session(self, cleaned: str, store: SessionStore) -> bool:
        rt = self._rt
        deleted = store.delete(cleaned, exact=True)
        rt._thread_histories.pop(cleaned, None)
        rt._thread_surfaces.pop(cleaned, None)
        rt._canvas.clear_thread_presence(cleaned)
        rt._queue.drop_thread(cleaned)
        rt._thread_status.pop(cleaned, None)
        rt._thread_live_events.pop(cleaned, None)
        rt._thread_pending_interrupts.pop(cleaned, None)
        rt._thread_interrupt_ended_at.pop(cleaned, None)
        rt._thread_pending_ask.pop(cleaned, None)
        rt._thread_worktrees.pop(cleaned, None)
        rt._a2ui_stores.pop(cleaned, None)
        if deleted:
            rt._record_journal_event(
                "",
                CustomEvent(name=SESSION_DELETED_EVENT_NAME, value={"sessionId": cleaned}),
            )
        if deleted and cleaned == rt._thread_id:
            rt.reset()
        return deleted

    async def delete_session_async(self, session_id: str) -> bool:
        rt = self._rt
        meta = rt.owned_session(session_id)
        if meta is None:
            return False
        lock = rt._lock_for_thread(session_id)
        if lock.locked() or rt._runs.is_thread_running(session_id) or session_id in rt._detached_run_tasks:
            raise ValueError("Cannot delete a session while a turn is actively running.")
        store = rt._session_store or SessionStore()
        async with lock:
            with idle_session(store, session_id):
                return await self._remove_session(session_id, meta, store)

    async def _remove_session(self, session_id: str, meta: SessionSummary, store: SessionStore) -> bool:
        rt = self._rt
        location = rt.context_location(session_id) if rt.is_chats_worker and meta.thread_workspace_dir else None
        if location is not None:
            from ara.core.context_store import remove_readonly_tree
            await anyio.to_thread.run_sync(remove_readonly_tree, location.workspace)
            await anyio.to_thread.run_sync(remove_readonly_tree, location.layout.state_dir)
            for key in tuple(rt._profile_cache):
                if key[2] == str(location.layout.state_dir):
                    del rt._profile_cache[key]
        else:
            await anyio.to_thread.run_sync(purge_steps, rt._profiles.state_for(session_id).steps_db, session_id)
        return self.delete_idle_session(session_id, store)

    def list_turns(self, thread_id: str | None = None) -> list[TurnNode]:
        """List user prompt turns for `/tree` navigation and turn-level forking."""
        rt = self._rt
        tid = thread_id or rt._thread_id
        msgs = self.get_canonical_history(tid)
        if msgs is None and tid == rt._thread_id:
            msgs = list(rt.message_history)
        return list_user_turns(msgs or ())

    def fork_session(
        self,
        *,
        source_session_id: str | None = None,
        title: str | None = None,
        turn_index: int | None = None,
        mutate_runtime: bool = True,
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Branch the active (or specified persisted) conversation into a brand-new session ID."""
        rt = self._rt
        if mutate_runtime and rt._runs.is_thread_running(rt._thread_id):
            raise RuntimeError("Cannot fork while a turn is active.")

        store = rt._session_store or SessionStore()
        existing_title = ""
        meta = None
        parent_id: str | None = None
        if source_session_id is not None:
            # Explicit source IDs MUST load strictly; never fall back to shared runtime history.
            meta, messages = store.load(source_session_id)
            existing_title = meta.title
            parent_id = meta.session_id
        else:
            parent_id = rt._thread_id
            messages = list(rt._thread_histories.get(rt._thread_id) or rt.message_history)
            if not messages:
                try:
                    meta, loaded = store.load(rt._thread_id)
                    existing_title = meta.title
                    messages = loaded
                except FileNotFoundError:
                    messages = []
            else:
                try:
                    meta, _ = store.load(rt._thread_id)
                    existing_title = meta.title
                except Exception:
                    pass

        if not messages:
            raise ValueError("Cannot fork an empty session.")

        if turn_index is not None:
            messages = slice_messages_through_turn(messages, turn_index)
            surfaces = ThreadSurfaceStore.from_history(messages)
        else:
            assert parent_id is not None
            checkpoint = store.load_model_surfaces(parent_id)
            surfaces = (
                ThreadSurfaceStore.from_checkpoint(checkpoint)
                if checkpoint is not None else ThreadSurfaceStore.from_history(messages)
            )

        new_id = str(uuid4())
        fork_title = title.strip() if title and title.strip() else None
        if fork_title is None and existing_title:
            fork_title = (
                existing_title
                if existing_title.endswith("(fork)")
                else f"{existing_title} (fork)"
            )
        chat_dir = None
        if rt.is_chats_worker:
            from ara.core.context_store import remove_readonly_tree, allocate_chat, copy_chat_context

            target = allocate_chat(new_id)
            try:
                if meta is not None and meta.thread_workspace_dir:
                    copy_chat_context(rt.context_location(meta.session_id), target)
            except BaseException:
                remove_readonly_tree(target.workspace)
                remove_readonly_tree(target.layout.state_dir)
                raise
            chat_dir = str(target.workspace)
        summary = store.save(
            session_id=new_id,
            workspace_dir=rt.workspace_dir,
            agent_name=meta.agent_name if meta else rt._default_profile.name,
            project_id="scratch" if rt.is_chats_worker else None,
            thread_workspace_dir=chat_dir,
            model=rt._model_label,
            reasoning_effort=rt._reasoning_effort,
            messages=messages,
            title=fork_title,
            parent_session_id=parent_id,
            parent_turn_index=turn_index,
            model_surfaces=surfaces.model_checkpoint(),
        )
        rt._a2ui_stores[summary.session_id] = surfaces
        rt._thread_histories[summary.session_id] = list(messages)
        if parent_id is not None:
            src_surfaces = rt.get_surface_state(parent_id)
            forked_surfaces = src_surfaces.fork_for_thread(
                summary.session_id,
                turn_index=turn_index,
            )
            rt._thread_surfaces[summary.session_id] = forked_surfaces
            if forked_surfaces.surfaces or forked_surfaces.canvas_rev > 0:
                store.save_surfaces(forked_surfaces)
        if mutate_runtime:
            rt._thread_id = summary.session_id
            rt.message_history = list(messages)
        return summary, rt._canvas.snapshot_with_surfaces(summary.session_id, messages)

    def snapshot_event(self) -> MessagesSnapshotEvent:
        """Build an AG-UI 1.0 `MessagesSnapshotEvent` for the current history."""
        rt = self._rt
        return rt._canvas.snapshot_with_surfaces(rt._thread_id, rt.message_history)

    def resume_session(
        self, session_id: str, *, restore_model: bool = True
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Load a persisted session by ID (or prefix) into this runtime."""
        rt = self._rt
        store = rt._session_store or SessionStore()
        summary, messages = store.load(session_id)
        rt._thread_id = summary.session_id
        rt.message_history = list(messages)
        rt._thread_histories[summary.session_id] = list(messages)
        if summary.worktree_path and summary.branch and Path(summary.worktree_path).is_dir():
            rt._thread_worktrees[summary.session_id] = (
                Path(summary.worktree_path),
                summary.branch,
            )
        if (
            restore_model
            and summary.model
            and ":" in summary.model
            and not summary.model.startswith(("function:", "test:", "remote:"))
        ):
            try:
                rt.set_model(summary.model)
            except Exception:
                # Keep current model if saved model's provider/extra isn't available now.
                pass
        if restore_model and summary.reasoning_effort is not None:
            try:
                rt.set_reasoning_effort(summary.reasoning_effort)
            except ValueError:
                pass
        return summary, rt._canvas.snapshot_with_surfaces(summary.session_id, messages)

    def resume_latest(
        self, *, all_workspaces: bool = False, restore_model: bool = True
    ) -> tuple[SessionSummary, MessagesSnapshotEvent] | None:
        """Load the most recent session for this workspace (used by `ara -c`)."""
        rt = self._rt
        store = rt._session_store or SessionStore()
        latest = store.latest(workspace_dir=None if all_workspaces else rt.workspace_dir)
        if latest is None:
            return None
        return rt.resume_session(latest.session_id, restore_model=restore_model)

    def get_thread_snapshot(self, thread_id: str) -> dict[str, Any]:
        """Return full non-mutating state for rehydrating `thread_id` (committed + live stream)."""
        rt = self._rt
        summary: SessionSummary | None = None
        messages: list[ModelMessage] = []
        cached = rt._thread_histories.get(thread_id)
        store = rt._session_store or SessionStore()
        try:
            if cached is not None:
                loaded_meta = store.load_meta(thread_id)
                summary = loaded_meta
                messages = list(cached)
            else:
                loaded_meta, loaded_msgs = store.load(thread_id)
                summary = loaded_meta
                messages = loaded_msgs
                rt._thread_histories[thread_id] = list(messages)
            if loaded_meta.worktree_path and loaded_meta.branch and Path(loaded_meta.worktree_path).is_dir():
                rt._thread_worktrees.setdefault(
                    thread_id, (Path(loaded_meta.worktree_path), loaded_meta.branch)
                )
        except FileNotFoundError:
            if cached is not None:
                messages = list(cached)
            elif thread_id == rt._thread_id and rt.message_history:
                messages = list(rt.message_history)

        snapshot_event = rt._canvas.snapshot_with_surfaces(thread_id, messages)

        wt = rt._thread_worktrees.get(thread_id)
        return {
            "threadId": thread_id,
            "runtimeId": rt._runtime_id,
            "status": rt.thread_status(thread_id),
            "activeRunId": rt._thread_active_runs.get(thread_id),
            "lastSeq": rt.last_seq,
            "summary": summary.model_dump(mode="json") if summary is not None else None,
            "snapshot": snapshot_event.model_dump(mode="json", by_alias=True),
            "surfaces": rt.get_surface_state(thread_id).to_client_projection(),
            "liveEvents": list(rt._thread_live_events.get(thread_id, ())),
            "pendingInterrupts": list(rt._thread_pending_interrupts.get(thread_id, ())),
            "pendingAskUser": rt._thread_pending_ask.get(thread_id),
            "queue": [q.model_dump(mode="json") for q in rt.list_queue(thread_id)],
            "model": (summary.model if summary and summary.model else rt._model_label),
            "modelDisplayName": format_model_display_name(
                summary.model if summary and summary.model else rt._model_label
            ),
            "reasoningEffort": (
                summary.reasoning_effort
                if summary and summary.reasoning_effort is not None
                else rt._reasoning_effort
            ),
            "permissionMode": rt._permission_mode,
            "contextWindow": rt._context_window,
            "worktreePath": str(wt[0]) if wt else (summary.worktree_path if summary else None),
            "branch": wt[1] if wt else (summary.branch if summary else None),
        }

    def get_canonical_history(
        self, thread_id: str, *, include_pending_calls: bool = False
    ) -> list[ModelMessage] | None:
        """Load the server-owned canonical `ModelMessage` history for an exact `thread_id`."""
        rt = self._rt
        cached = rt._thread_histories.get(thread_id)
        if cached is not None:
            return list(cached)
        store = rt._session_store
        if store is None:
            return None
        try:
            path = store._path_for(thread_id)
        except Exception:
            return None
        if not path.is_file():
            return None
        try:
            meta, messages = store.load(thread_id, sanitize=not include_pending_calls)
            if meta.worktree_path and meta.branch and Path(meta.worktree_path).is_dir():
                rt._thread_worktrees.setdefault(
                    thread_id, (Path(meta.worktree_path), meta.branch)
                )
            rt._thread_histories[thread_id] = list(messages)
            return list(messages)
        except Exception:
            return None
