"""Idle-thread maintenance: manual compaction, export, and Git worktrees."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Literal

from ag_ui.core import MessagesSnapshotEvent
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_core import to_json

from ara.core.runtime.types import CompactResult, WorktreeInfo
from ara.core.sessions import SessionStore, SessionSummary, export_session_html, list_user_turns

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class ThreadOps:
    """Compaction, export, and worktree operations on idle threads."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def find_compaction_strategy(self, *, agent: Agent[Any, Any] | None = None) -> Any:
        """Find the agent's configured compaction strategy, or fall back to `SummarizingCompaction`."""
        from pydantic_ai_harness.compaction import (
            CompactOnRequest,
            FallbackCompaction,
            SummarizingCompaction,
        )

        rt = self._rt
        root_cap = getattr(agent or rt._agent, "root_capability", None)
        caps = getattr(root_cap, "capabilities", None) or ()
        for cap in caps:
            if isinstance(cap, CompactOnRequest):
                return cap.strategy
        for cap in caps:
            if isinstance(cap, FallbackCompaction):
                return cap
        for cap in caps:
            if callable(getattr(cap, "compact", None)):
                return cap
        return SummarizingCompaction(keep_messages=8)

    async def compact_thread(
        self,
        thread_id: str | None = None,
        *,
        focus: str | None = None,
    ) -> tuple[CompactResult, MessagesSnapshotEvent]:
        """Manually compact an idle thread's conversation history (`/compact [focus]`)."""
        rt = self._rt
        tid = thread_id or rt._thread_id
        lock = rt._lock_for_thread(tid)
        if lock.locked() or tid in rt._detached_run_tasks:
            raise RuntimeError("Cannot compact a thread while a turn is actively running.")
        async with lock:
            await rt._recovery.reconcile_thread_locked(tid)
            return await self.compact_thread_locked(tid, focus=focus)

    async def compact_thread_locked(
        self, tid: str, *, focus: str | None,
    ) -> tuple[CompactResult, MessagesSnapshotEvent]:
        from pydantic_ai_harness.compaction import compact_now, estimate_context_tokens

        rt = self._rt
        msgs = rt._sessions.get_canonical_history(tid)
        if msgs is None and tid == rt._thread_id:
            msgs = list(rt.message_history)
        if not msgs:
            raise ValueError("Cannot compact an empty session.")

        before_count = len(msgs)
        before_tokens = estimate_context_tokens(msgs)
        profile = rt._resolve_thread_profile(tid)
        strategy = self.find_compaction_strategy(agent=profile.agent)
        effective_model: Model | str = (
            rt._model_override
            if rt._model_override is not None
            else (profile.agent.model if profile.agent.model is not None else rt._model_label)
        )
        compacted = await compact_now(
            strategy,
            list(msgs),
            model=effective_model,
            focus=focus.strip() if focus and focus.strip() else None,
            conversation_id=tid,
        )
        after_count = len(compacted)
        after_tokens = estimate_context_tokens(compacted)
        changed = compacted != msgs
        rt._thread_histories[tid] = list(compacted)
        if tid == rt._thread_id:
            rt.message_history = list(compacted)
        if changed:
            turns = list_user_turns(compacted)
            rebase_idx = max(0, len(turns) - 1) if turns else 0
            async with rt._canvas.surface_lock(tid):
                cur_s = rt.get_surface_state(tid, create_cache=False)
                if cur_s.surfaces or cur_s.turn_checkpoints or cur_s.canvas_rev > 0:
                    rebased = cur_s.clear_turn_checkpoints(rebase_turn_index=rebase_idx)
                    await rt._commit_surface_state(tid, rebased)
        await asyncio.to_thread(rt.save_session, messages=compacted, thread_id=tid, agent_name=profile.name)
        result = CompactResult(
            thread_id=tid,
            before_messages=before_count,
            after_messages=after_count,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            compacted=changed,
        )
        return result, rt._canvas.snapshot_with_surfaces(tid, compacted)

    def export_thread(
        self,
        thread_id: str | None = None,
        *,
        fmt: Literal["html", "jsonl"] = "html",
    ) -> tuple[str, str, str]:
        """Export a session as rt-contained HTML or raw JSONL `(content, media_type, filename)`."""
        rt = self._rt
        tid = thread_id or rt._thread_id
        store = rt._session_store or SessionStore()
        try:
            summary, messages = store.load(tid)
        except FileNotFoundError:
            msgs = rt._thread_histories.get(tid) or (
                rt.message_history if tid == rt._thread_id else []
            )
            if not msgs:
                raise
            summary = SessionSummary(
                session_id=tid,
                title=f"Session {tid[:8]}",
                workspace_dir=str(rt.workspace_dir),
                agent_name=rt.agent_name,
                model=rt._model_label,
                reasoning_effort=rt._reasoning_effort,
                message_count=len(msgs),
            )
            messages = list(msgs)

        safe_id = summary.session_id[:12]
        if fmt == "jsonl":
            path = store._path_for(summary.session_id)
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
            else:
                from pydantic_ai.messages import ModelMessagesTypeAdapter
                from pydantic_core import to_json

                meta_line = to_json({"type": "meta", "summary": summary.model_dump(mode="json")}).decode("utf-8")
                msgs_line = to_json(
                    {"type": "messages", "messages": ModelMessagesTypeAdapter.dump_python(messages, mode="json")}
                ).decode("utf-8")
                raw = f"{meta_line}\n{msgs_line}\n"
            return raw, "application/x-ndjson; charset=utf-8", f"ara-{safe_id}.jsonl"

        html_doc = export_session_html(summary, messages)
        return html_doc, "text/html; charset=utf-8", f"ara-{safe_id}.html"

    async def create_thread_worktree(
        self,
        thread_id: str,
        *,
        branch: str | None = None,
    ) -> WorktreeInfo:
        """Create an isolated git worktree for `thread_id` under `~/.config/ara/worktrees/`."""
        rt = self._rt
        if rt.project_mode != "code":
            raise ValueError("Git worktrees are only supported in code projects.")
        if rt._runs.is_thread_running(thread_id):
            raise RuntimeError("Cannot switch worktree while a turn is actively running.")
        existing = rt._thread_worktrees.get(thread_id)
        if existing and existing[0].is_dir():
            return WorktreeInfo(
                thread_id=thread_id,
                worktree_path=str(existing[0]),
                branch=existing[1],
            )
        from ara.settings import user_config_dir

        short_id = thread_id[:8]
        target_branch = (branch or f"ara/{short_id}").strip()
        repo_slug = rt.workspace_dir.name or "repo"
        wt_root = user_config_dir() / "worktrees"
        wt_root.mkdir(parents=True, exist_ok=True)
        wt_path = (wt_root / f"{repo_slug}-{short_id}").resolve()

        proc = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(rt.workspace_dir),
            "worktree",
            "add",
            "-b",
            target_branch,
            str(wt_path),
            "HEAD",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _out, err = await proc.communicate()
        if proc.returncode != 0:
            # Retry attaching an existing branch if `-b` collided.
            proc2 = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                str(rt.workspace_dir),
                "worktree",
                "add",
                str(wt_path),
                target_branch,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _out2, err2 = await proc2.communicate()
            if proc2.returncode != 0:
                detail = (err2 or err).decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Failed to create git worktree: {detail}")

        rt._thread_worktrees[thread_id] = (wt_path, target_branch)
        if rt._session_store is not None:
            try:
                rt._session_store.update_meta(
                    thread_id,
                    worktree_path=str(wt_path),
                    branch=target_branch,
                    exact=True,
                )
            except FileNotFoundError:
                pass
        return WorktreeInfo(
            thread_id=thread_id,
            worktree_path=str(wt_path),
            branch=target_branch,
        )
