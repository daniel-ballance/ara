"""Persistent JSONL session storage for `ara-core` (`-c`, `--resume`, `/resume`).

Each session is stored as `<sessions_dir>/<session_id>.jsonl` with two lines:
  1. `SessionMetaRecord` (type="meta") — fast O(1) header scan for `list_sessions()`
  2. `SessionMessagesRecord` (type="messages") — canonical `ModelMessagesTypeAdapter` snapshot

Writes are atomic (`*.tmp` + `os.replace`) so `Ctrl+C` or crashes never leave
a corrupted session file, and compacted histories stay authoritative on resume.
Heavy `pydantic_ai` / `ag_ui` imports are deferred via PEP 810 so `ara sessions`
stays fast.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from pydantic_core import from_json, to_json

from ara.perf import current_turn, measure_operation
from ara.settings import get_settings

if TYPE_CHECKING:
    from ag_ui.core import MessagesSnapshotEvent
    from pydantic_ai.messages import ModelMessage

    from ara.core.canvas import ThreadSurfaceState

_VALID_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

logger = logging.getLogger(__name__)


RunOutcome = Literal["completed", "failed", "cancelled"]

# Metadata fields `SessionStore.save` never derives from messages, so it carries them over.
_LIFECYCLE_FIELDS = (
    "settled",
    "settled_at",
    "unsettled_at",
    "snoozed_until",
    "last_visited_at",
    "last_run_status",
    "last_run_completed_at",
)


_UNSET = object()
_ACTIVE_STEP_FIELDS = ("active_step_run_id", "active_step_runtime_id", "active_step_started_at")


def _serialize_session_write(method):
    from functools import wraps

    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._session_write_lock:
            return method(self, *args, **kwargs)

    return locked


class SessionSummary(BaseModel):
    """Metadata header for one persisted Ara session."""

    session_id: str
    workspace_dir: str
    agent_name: str = "ara"
    model: str = "default"
    reasoning_effort: str | None = None
    title: str = ""
    message_count: int = 0
    pinned: bool = False
    archived: bool = False
    # Thread lifecycle (inbox triage). `settled` = "dealt with, fold it away"; any new run
    # un-settles. `snoozed_until` hides the thread until that instant. A thread is unread
    # while `last_run_completed_at` is newer than `last_visited_at`.
    settled: bool = False
    settled_at: datetime | None = None
    unsettled_at: datetime | None = None
    snoozed_until: datetime | None = None
    last_visited_at: datetime | None = None
    last_run_status: RunOutcome | None = None
    last_run_completed_at: datetime | None = None
    parent_session_id: str | None = None
    parent_turn_index: int | None = None
    project_id: str | None = None
    thread_workspace_dir: str | None = None
    active_step_run_id: str | None = None
    active_step_runtime_id: str | None = None
    active_step_started_at: datetime | None = None
    recovery_notice: str | None = None
    worktree_path: str | None = None
    branch: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class _SessionMetaRecord(BaseModel):
    type: Literal["meta"] = "meta"
    summary: SessionSummary


class _SessionSurfaceRecord(BaseModel):
    type: Literal["model_surfaces"] = "model_surfaces"
    operations: list[dict[str, Any]]


_MESSAGES_JSON_PREFIX = b'{"type":"messages","messages":'


def _validate_session_id(session_id: str) -> str:
    """Strictly validate a session ID or prefix (blocks glob & path traversal)."""
    if not _VALID_SESSION_ID_RE.fullmatch(session_id):
        raise ValueError(
            f"Invalid session id {session_id!r}; expected only letters, digits, '-' or '_'."
        )
    return session_id


class SessionStore:
    """File-backed JSONL session store under `~/.config/ara/sessions/`."""

    def __init__(self, sessions_dir: Path | None = None) -> None:
        self._explicit_dir = sessions_dir
        self._session_write_lock = RLock()
        self._surface_write_lock = RLock()
        self._written_canvas_revs: dict[str, int] = {}
        self._deleted_surface_sessions: set[str] = set()

    @property
    def sessions_dir(self) -> Path:
        if self._explicit_dir is not None:
            return self._explicit_dir
        return get_settings().resolved_config_dir / "sessions"

    def _path_for(self, session_id: str) -> Path:
        safe_id = _validate_session_id(session_id)
        return self.sessions_dir / f"{safe_id}.jsonl"

    def _surfaces_path_for(self, session_id: str) -> Path:
        safe_id = _validate_session_id(session_id)
        return self.sessions_dir / f"{safe_id}.surfaces.json"

    def save_surfaces(self, state: ThreadSurfaceState) -> bool:
        """Atomically persist `ThreadSurfaceState` sidecar (`<id>.surfaces.json`, mode 0600)."""
        with self._surface_write_lock:
            thread_id = state.thread_id
            if thread_id in self._deleted_surface_sessions:
                return False
            if thread_id not in self._written_canvas_revs:
                disk = self.load_surfaces(thread_id)
                self._written_canvas_revs[thread_id] = disk.canvas_rev
            if state.canvas_rev < self._written_canvas_revs[thread_id]:
                return False
            self._write_surfaces(state)
            self._written_canvas_revs[thread_id] = state.canvas_rev
            return True

    def _write_surfaces(self, state: ThreadSurfaceState) -> None:
        directory = self.sessions_dir
        directory.mkdir(parents=True, exist_ok=True)
        target = self._surfaces_path_for(state.thread_id)
        payload = state.model_dump_json().encode("utf-8")
        tmp_path = target.with_suffix(f".{uuid4().hex[:8]}.tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def load_surfaces(self, session_id: str) -> ThreadSurfaceState:
        """Load `<session_id>.surfaces.json` if present, else return an empty state."""
        from ara.core.canvas import ThreadSurfaceState

        safe_id = _validate_session_id(session_id)
        target = self.sessions_dir / f"{safe_id}.surfaces.json"
        if not target.is_file():
            return ThreadSurfaceState(thread_id=safe_id)
        try:
            raw = target.read_bytes()
            if not raw.strip():
                return ThreadSurfaceState(thread_id=safe_id)
            loaded = ThreadSurfaceState.model_validate_json(raw)
            if loaded.thread_id != safe_id:
                loaded = loaded.model_copy(update={"thread_id": safe_id})
            return loaded
        except Exception:
            logger.warning("Corrupt or unreadable surfaces sidecar %s; starting empty", target, exc_info=True)
            return ThreadSurfaceState(thread_id=safe_id)

    def delete_surfaces(self, session_id: str) -> bool:
        """Delete `<session_id>.surfaces.json` if it exists."""
        try:
            target = self._surfaces_path_for(session_id)
        except ValueError:
            return False
        with self._surface_write_lock:
            self._deleted_surface_sessions.add(session_id)
            self._written_canvas_revs.pop(session_id, None)
            existed = target.is_file()
            target.unlink(missing_ok=True)
            return existed

    @_serialize_session_write
    def save(
        self,
        *,
        session_id: str,
        workspace_dir: Path,
        agent_name: str,
        model: str,
        messages: Sequence[ModelMessage],
        reasoning_effort: str | None = None,
        title: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        parent_session_id: str | None = None,
        parent_turn_index: int | None = None,
        project_id: str | None = None,
        worktree_path: str | None = None,
        branch: str | None = None,
        record_metrics: bool = True,
        create_only: bool = False,
        model_surfaces: Sequence[dict[str, Any]] | None = None,
        lifecycle: Mapping[str, Any] | None = None,
        thread_workspace_dir: str | None = None,
        active_step: tuple[str, str, datetime] | None = None,
        clear_active_step: bool = False,
        recovery_notice: Any = _UNSET,
    ) -> SessionSummary:
        """Atomically persist `messages` and return the updated `SessionSummary`.

        `lifecycle` overrides thread lifecycle fields in the same write (e.g. stamping the run
        that produced these messages as completed); the rest carry over unchanged.
        """
        metrics_ctx = measure_operation("session.save", logger) if record_metrics else nullcontext(None)
        with metrics_ctx as timing:
            started = time.monotonic() if timing is not None else 0.0

            directory = self.sessions_dir
            directory.mkdir(parents=True, exist_ok=True)
            target = self._path_for(session_id)

            existing = self._read_meta(target)
            if create_only and existing is not None:
                return existing
            now = datetime.now(UTC)
            created_at = existing.created_at if existing is not None else now
            # Preserve original workspace when resuming a session from another directory.
            resolved_workspace = (
                existing.workspace_dir if existing is not None else str(workspace_dir.resolve())
            )
            derived_title = _derive_title(messages) if messages else ""
            resolved_title = (
                title.strip()
                if title and title.strip()
                else (existing.title if existing and existing.title else derived_title)
            )

            step_values = active_step or (
                tuple(getattr(existing, field) for field in _ACTIVE_STEP_FIELDS)
                if existing and not clear_active_step else (None, None, None)
            )
            summary = SessionSummary(
                session_id=session_id,
                workspace_dir=resolved_workspace,
                agent_name=agent_name,
                model=model,
                reasoning_effort=reasoning_effort,
                title=resolved_title,
                message_count=len(messages),
                pinned=pinned if pinned is not None else (existing.pinned if existing else False),
                archived=(
                    archived if archived is not None else (existing.archived if existing else False)
                ),
                parent_session_id=(
                    parent_session_id
                    if parent_session_id is not None
                    else (existing.parent_session_id if existing else None)
                ),
                parent_turn_index=(
                    parent_turn_index
                    if parent_turn_index is not None
                    else (existing.parent_turn_index if existing else None)
                ),
                project_id=(
                    project_id
                    if project_id is not None
                    else (existing.project_id if existing else None)
                ),
                thread_workspace_dir=thread_workspace_dir or (existing.thread_workspace_dir if existing else None),
                recovery_notice=(
                    existing.recovery_notice if existing else None
                ) if recovery_notice is _UNSET else recovery_notice,
                **dict(zip(_ACTIVE_STEP_FIELDS, step_values, strict=True)),
                worktree_path=(
                    worktree_path
                    if worktree_path is not None
                    else (existing.worktree_path if existing else None)
                ),
                branch=branch if branch is not None else (existing.branch if existing else None),
                created_at=created_at,
                updated_at=now,
                **{
                    **({name: getattr(existing, name) for name in _LIFECYCLE_FIELDS} if existing else {}),
                    **{name: value for name, value in (lifecycle or {}).items() if name in _LIFECYCLE_FIELDS},
                },
            )

            meta_bytes = _SessionMetaRecord(summary=summary).model_dump_json().encode("utf-8")
            if messages:
                from pydantic_ai.messages import ModelMessagesTypeAdapter

                messages_bytes = ModelMessagesTypeAdapter.dump_json(list(messages))
            else:
                messages_bytes = b"[]"

            if model_surfaces is None and existing is not None:
                model_surfaces = self.load_model_surfaces(session_id)
            surface_line = (
                _SessionSurfaceRecord(operations=list(model_surfaces)).model_dump_json().encode("utf-8")
                # An empty checkpoint is still authoritative: once every surface is deleted,
                # compacted history must not resurrect them via the from_history fallback.
                if model_surfaces is not None else None
            )
            tmp_path = target.with_suffix(f".{uuid4().hex[:8]}.tmp")
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(meta_bytes)
                    fh.write(b"\n")
                    fh.write(_MESSAGES_JSON_PREFIX)
                    fh.write(messages_bytes)
                    fh.write(b"}\n")
                    if surface_line is not None:
                        fh.write(surface_line + b"\n")
                    if timing is not None:
                        fh.flush()
                        size = os.fstat(fh.fileno()).st_size
                with self._surface_write_lock:
                    if create_only:
                        try:
                            os.link(tmp_path, target)
                        except FileExistsError:
                            return self.load_meta(session_id, exact=True)
                        finally:
                            tmp_path.unlink(missing_ok=True)
                    else:
                        os.replace(tmp_path, target)
                    self._deleted_surface_sessions.discard(session_id)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            if timing is not None:
                duration = (time.monotonic() - started) * 1000
                timing.update(session_bytes=size, session_messages_count=len(messages), session_save_ms=duration)
                if (turn := current_turn()) is not None:
                    turn.add_session_save(duration, size, len(messages))
            return summary

    @_serialize_session_write
    def commit_recovery(
        self,
        session_id: str,
        *,
        expected_active_step_run_id: str,
        messages: Sequence[ModelMessage],
        run_outcome: RunOutcome,
        recovery_notice: str | None,
    ) -> SessionSummary | None:
        try:
            meta = self.load_meta(session_id, exact=True)
        except FileNotFoundError:
            return None
        if meta.active_step_run_id != expected_active_step_run_id:
            return None
        return self.save(
            session_id=session_id, workspace_dir=Path(meta.workspace_dir),
            agent_name=meta.agent_name, model=meta.model, reasoning_effort=meta.reasoning_effort,
            messages=messages, clear_active_step=True, recovery_notice=recovery_notice,
            lifecycle={"last_run_status": run_outcome, "last_run_completed_at": datetime.now(UTC)},
        )

    def load_model_surfaces(self, session_id: str) -> list[dict[str, Any]] | None:
        """Read the optional surface checkpoint without deserializing model history."""
        path = self._path_for(session_id)
        try:
            with path.open("rb") as fh:
                fh.readline()  # Metadata header
                fh.readline()  # Model history
                line = fh.readline()
            if line:
                return _SessionSurfaceRecord.model_validate_json(line).operations
        except (OSError, ValueError):
            pass
        return None

    def load_meta(self, session_id: str, *, exact: bool = False) -> SessionSummary:
        """Read only the O(1) metadata header line for `session_id` without parsing messages."""
        if exact:
            target = self._path_for(session_id)
            if not target.is_file():
                raise FileNotFoundError(f"Session not found: {session_id}")
        else:
            target = self._resolve_path(session_id)
        with target.open("rb") as fh:
            first_line = fh.readline().strip()
        if not first_line:
            raise ValueError(f"Session file is empty: {target}")
        return _SessionMetaRecord.model_validate_json(first_line).summary

    def load(
        self, session_id: str, *, sanitize: bool = True
    ) -> tuple[SessionSummary, list[ModelMessage]]:
        """Load one session by exact ID or unambiguous ID prefix.

        When `sanitize=True` (default), dangling open tool calls are closed with
        cancelled `ToolReturnPart`s. Pass `sanitize=False` when hydrating a
        paused run that is about to resume pending `DeferredToolRequests`.
        """
        with measure_operation("session.load", logger) as timing:
            started = time.monotonic() if timing is not None else 0.0
            from pydantic_ai.messages import ModelMessagesTypeAdapter

            target = self._resolve_path(session_id)
            with target.open("rb") as fh:
                lines = fh.read().splitlines()
                if timing is not None:
                    size = os.fstat(fh.fileno()).st_size
            if not lines:
                raise ValueError(f"Session file is empty: {target}")
            meta = _SessionMetaRecord.model_validate_json(lines[0]).summary
            messages: list[ModelMessage] = []
            if len(lines) >= 2 and (raw_line := lines[1].strip()):
                if raw_line.startswith(_MESSAGES_JSON_PREFIX) and raw_line.endswith(b"}"):
                    messages = list(
                        ModelMessagesTypeAdapter.validate_json(
                            raw_line[len(_MESSAGES_JSON_PREFIX) : -1]
                        )
                    )
                else:
                    payload = from_json(raw_line)
                    if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
                        messages = list(ModelMessagesTypeAdapter.validate_python(payload["messages"]))
            if sanitize:
                messages = sanitize_resumed_messages(messages)
            if timing is not None:
                duration = (time.monotonic() - started) * 1000
                timing.update(session_bytes=size, session_messages_count=len(messages), session_load_ms=duration)
                if (turn := current_turn()) is not None:
                    turn.add_session_load(duration, size, len(messages))
            return meta, messages

    @_serialize_session_write
    def update_meta(
        self,
        session_id: str,
        *,
        title: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        worktree_path: str | None = None,
        branch: str | None = None,
        lifecycle: Mapping[str, Any] | None = None,
        touch_updated_at: bool = False,
        exact: bool = True,
    ) -> SessionSummary:
        """Atomically update session metadata fields without touching messages.

        `lifecycle` sets thread lifecycle fields verbatim (`None` clears a field), unlike the
        keyword arguments where `None` means "leave unchanged".
        """
        target = self._path_for(session_id) if exact else self._resolve_path(session_id)
        if not target.is_file():
            raise FileNotFoundError(f"Session not found: {session_id}")
        with target.open("rb") as fh:
            header = fh.readline()
            body = fh.read()
        if not header:
            raise ValueError(f"Session file is empty: {target}")
        meta = _SessionMetaRecord.model_validate_json(header).summary
        updates: dict[str, Any] = {}
        if title is not None:
            updates["title"] = title.strip()
        if pinned is not None:
            updates["pinned"] = pinned
        if archived is not None:
            updates["archived"] = archived
        if worktree_path is not None:
            updates["worktree_path"] = worktree_path
        if branch is not None:
            updates["branch"] = branch
        for name, value in (lifecycle or {}).items():
            if name not in _LIFECYCLE_FIELDS:
                raise ValueError(f"Not a thread lifecycle field: {name}")
            if getattr(meta, name) != value:
                updates[name] = value
        if not updates:
            return meta
        if touch_updated_at:
            updates["updated_at"] = datetime.now(UTC)
        started = time.monotonic()
        updated = meta.model_copy(update=updates)
        meta_line = _SessionMetaRecord(summary=updated).model_dump_json().encode("utf-8")
        tmp_path = target.with_suffix(f".{uuid4().hex[:8]}.tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(meta_line)
                fh.write(b"\n")
                fh.write(body)
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        # A metadata rewrite during a turn (e.g. stamping the run's completion) is part of
        # that turn's persistence cost and leaves the file at a new size.
        if (turn := current_turn()) is not None:
            turn.add_session_save(
                (time.monotonic() - started) * 1000,
                len(meta_line) + 1 + len(body),
                updated.message_count,
            )
        return updated

    def list(
        self,
        *,
        workspace_dir: Path | None = None,
        query: str | None = None,
        include_archived: bool = True,
        limit: int = 50,
    ) -> list[SessionSummary]:
        """List saved sessions newest-first, optionally filtered by workspace or text query."""
        directory = self.sessions_dir
        if not directory.is_dir():
            return []

        want_workspace = str(workspace_dir.resolve()) if workspace_dir is not None else None
        needle = query.strip().lower() if query and query.strip() else None
        summaries: list[SessionSummary] = []
        for path in directory.glob("*.jsonl"):
            meta = self._read_meta(path)
            if meta is None:
                continue
            if not include_archived and meta.archived:
                continue
            if want_workspace is not None and meta.workspace_dir != want_workspace:
                continue
            if needle is not None:
                haystack = f"{meta.session_id} {meta.title} {meta.model} {meta.agent_name}".lower()
                if needle not in haystack:
                    continue
            summaries.append(meta)

        summaries.sort(key=lambda s: s.updated_at, reverse=True)
        return summaries[:limit]

    def fork(
        self,
        session_id: str,
        *,
        new_session_id: str | None = None,
        title: str | None = None,
        turn_index: int | None = None,
    ) -> tuple[SessionSummary, list[ModelMessage]]:
        """Duplicate an existing persisted session (and its Canvas sidecar) into a new session ID."""
        source_meta, messages = self.load(session_id)
        if turn_index is not None:
            messages = slice_messages_through_turn(messages, turn_index)
        fork_id = new_session_id or str(uuid4())
        fork_title = (
            title.strip()
            if title and title.strip()
            else (f"{source_meta.title} (fork)" if source_meta.title else "Forked session")
        )
        summary = self.save(
            session_id=fork_id,
            workspace_dir=Path(source_meta.workspace_dir),
            agent_name=source_meta.agent_name,
            model=source_meta.model,
            reasoning_effort=source_meta.reasoning_effort,
            messages=messages,
            title=fork_title,
            parent_session_id=source_meta.session_id,
            parent_turn_index=turn_index,
            project_id=source_meta.project_id,
            model_surfaces=self.load_model_surfaces(source_meta.session_id),
        )
        src_surfaces_path = self._surfaces_path_for(source_meta.session_id)
        if src_surfaces_path.is_file():
            src_surfaces = self.load_surfaces(source_meta.session_id)
            forked_surfaces = src_surfaces.fork_for_thread(fork_id, turn_index=turn_index)
            if forked_surfaces.surfaces or forked_surfaces.canvas_rev > 0:
                self.save_surfaces(forked_surfaces)
        return summary, messages

    def latest(self, *, workspace_dir: Path | None = None) -> SessionSummary | None:
        """Return the most recently updated session (for `ara -c`)."""
        found = self.list(workspace_dir=workspace_dir, limit=1)
        return found[0] if found else None

    @_serialize_session_write
    def delete(self, session_id: str, *, exact: bool = False) -> bool:
        """Delete a session (and any `.surfaces.json` sidecar) by exact ID or unambiguous prefix."""
        try:
            target = (
                self._path_for(session_id)
                if exact
                else self._resolve_path(session_id)
            )
        except (FileNotFoundError, ValueError):
            # Also allow deleting a surfaces-only orphan sidecar if exact ID matches
            if exact:
                return self.delete_surfaces(session_id)
            return False
        with self._surface_write_lock:
            existed = target.is_file()
            target.unlink(missing_ok=True)
            sidecar_existed = self.delete_surfaces(target.stem)
            return existed or sidecar_existed

    def _resolve_path(self, session_id: str) -> Path:
        cleaned = _validate_session_id(session_id)
        direct = self.sessions_dir / f"{cleaned}.jsonl"
        if direct.is_file():
            return direct
        directory = self.sessions_dir
        if directory.is_dir():
            matches = sorted(
                p for p in directory.iterdir()
                if p.is_file() and p.suffix == ".jsonl" and p.stem.startswith(cleaned)
            )
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                ids = ", ".join(p.stem[:12] for p in matches[:5])
                raise ValueError(f"Ambiguous session prefix {cleaned!r}; matches: {ids}")
        raise FileNotFoundError(f"Session not found: {cleaned}")

    def _read_meta(self, path: Path) -> SessionSummary | None:
        if not path.is_file():
            return None
        try:
            with path.open("r", encoding="utf-8") as fh:
                first_line = fh.readline().strip()
            if not first_line:
                return None
            return _SessionMetaRecord.model_validate_json(first_line).summary
        except Exception:
            return None


def sanitize_resumed_messages(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """Close unanswered calls throughout a saved history, preserving user turn boundaries."""
    from pydantic_ai.messages import (
        SYNTHESIZED_TOOL_RETURN_METADATA_KEY,
        ModelRequest,
        RetryPromptPart,
        ToolCallPart,
        ToolReturnPart,
    )

    # Match later answers to the nearest response with the same ID, as Pydantic AI
    # does. Its full repair also merges requests, which changes Ara fork indexes.
    available: Counter[str] = Counter()
    missing: dict[int, list[ToolReturnPart]] = {}
    for index in reversed(range(len(messages))):
        message = messages[index]
        if isinstance(message, ModelRequest):
            available.update(
                part.tool_call_id for part in message.parts
                if isinstance(part, ToolReturnPart)
                or (isinstance(part, RetryPromptPart) and part.tool_name is not None)
            )
            continue
        calls = [part for part in message.parts if isinstance(part, ToolCallPart)]
        for call in calls:
            if available[call.tool_call_id] > 0:
                available[call.tool_call_id] -= 1
                continue
            missing.setdefault(index, []).append(ToolReturnPart(
                tool_name=call.tool_name,
                content="Cancelled: prior session ended before this tool call completed.",
                tool_call_id=call.tool_call_id,
                tool_kind=call.tool_kind,
                ui_visibility=call.ui_visibility,
                metadata={SYNTHESIZED_TOOL_RETURN_METADATA_KEY: True},
                timestamp=message.timestamp,
                outcome="interrupted",
            ))
        for call in calls:
            available.pop(call.tool_call_id, None)

    if not missing:
        return list(messages)

    cleaned: list[ModelMessage] = []
    pending: list[ToolReturnPart] = []
    for index, message in enumerate(messages):
        if pending:
            if isinstance(message, ModelRequest):
                cleaned.append(replace(message, parts=[*pending, *message.parts]))
                pending = []
                continue
            cleaned.append(ModelRequest(parts=pending))
        cleaned.append(message)
        pending = missing.get(index, [])
    if pending:
        cleaned.append(ModelRequest(parts=pending))
    return cleaned


def derive_title_from_text(raw: str, *, max_chars: int = 80) -> str:
    """Collapse whitespace and truncate a user prompt into a concise single-line title."""
    text = " ".join(raw.split())
    if not text:
        return ""
    return text[: max_chars - 1] + "…" if len(text) > max_chars else text


def _derive_title(messages: Sequence[ModelMessage], *, max_chars: int = 80) -> str:
    """Extract a concise single-line title from the first user prompt."""
    from pydantic_ai.messages import BinaryContent, ModelRequest, UserPromptPart

    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    raw = part.content
                    if isinstance(raw, str):
                        text = derive_title_from_text(raw, max_chars=max_chars)
                    else:
                        text = derive_title_from_text(
                            " ".join(str(x) for x in raw if isinstance(x, str)),
                            max_chars=max_chars,
                        )
                        if not text:
                            media_types = [
                                getattr(x, "media_type", "")
                                for x in raw
                                if isinstance(x, BinaryContent) or hasattr(x, "media_type")
                            ]
                            if media_types:
                                kind = "Image" if any(str(m).startswith("image/") for m in media_types) else "File"
                                suffix = "attachments" if len(media_types) > 1 else "attachment"
                                text = f"{kind} {suffix}"
                    if text:
                        return text
    return "(untitled session)"


def messages_to_agui_snapshot(messages: Sequence[ModelMessage]) -> MessagesSnapshotEvent:
    """Convert Pydantic AI `ModelMessage` history into an AG-UI 1.0 `MessagesSnapshotEvent`."""
    from ag_ui.core import (
        AssistantMessage,
        FunctionCall,
        MessagesSnapshotEvent,
        TextInputContent,
        ToolCall,
        ToolMessage,
        UserMessage,
    )
    from pydantic_ai.messages import (
        AudioUrl,
        BinaryContent,
        DocumentUrl,
        ImageUrl,
        ModelRequest,
        ModelResponse,
        RetryPromptPart,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
        VideoUrl,
    )
    from pydantic_ai.ui.ag_ui._multimodal import media_url_to_multimodal

    from ara.core.attachments import binary_content_to_agui_part

    agui_messages: list[Any] = []
    for idx, msg in enumerate(messages):
        if isinstance(msg, ModelRequest):
            user_text_chunks: list[str] = []
            user_parts: list[Any] = []
            has_multimodal = False
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    if isinstance(part.content, str):
                        user_text_chunks.append(part.content)
                        user_parts.append(TextInputContent(text=part.content))
                    else:
                        for item in part.content:
                            if isinstance(item, str):
                                user_text_chunks.append(item)
                                user_parts.append(TextInputContent(text=item))
                            elif isinstance(item, BinaryContent):
                                has_multimodal = True
                                user_parts.append(binary_content_to_agui_part(item))
                            elif isinstance(item, (ImageUrl, AudioUrl, VideoUrl, DocumentUrl)):
                                has_multimodal = True
                                user_parts.append(media_url_to_multimodal(item))
                elif isinstance(part, ToolReturnPart):
                    content = (
                        part.content
                        if isinstance(part.content, str)
                        else to_json(part.content).decode("utf-8")
                    )
                    agui_messages.append(
                        ToolMessage(
                            id=f"resume-tool-{idx}-{part.tool_call_id}",
                            role="tool",
                            tool_call_id=part.tool_call_id,
                            content=content,
                        )
                    )
                elif isinstance(part, RetryPromptPart) and part.tool_name is not None:
                    content = (
                        part.content
                        if isinstance(part.content, str)
                        else to_json(part.content).decode("utf-8")
                    )
                    agui_messages.append(
                        ToolMessage(
                            id=f"resume-retry-{idx}-{part.tool_call_id}",
                            role="tool",
                            tool_call_id=part.tool_call_id,
                            content=f"Error: {content}",
                        )
                    )
            if has_multimodal and user_parts:
                agui_messages.append(
                    UserMessage(
                        id=f"resume-user-{idx}",
                        role="user",
                        content=user_parts,
                    )
                )
            elif user_text_chunks:
                agui_messages.append(
                    UserMessage(
                        id=f"resume-user-{idx}",
                        role="user",
                        content="\n".join(user_text_chunks),
                    )
                )
        elif isinstance(msg, ModelResponse):
            text_chunks: list[str] = []
            tool_calls: list[ToolCall] = []
            for part in msg.parts:
                if isinstance(part, TextPart) and part.content:
                    text_chunks.append(part.content)
                elif isinstance(part, ToolCallPart):
                    args_str = part.args_as_json_str()
                    tool_calls.append(
                        ToolCall(
                            id=part.tool_call_id,
                            type="function",
                            function=FunctionCall(name=part.tool_name, arguments=args_str),
                        )
                    )
            if text_chunks or tool_calls:
                agui_messages.append(
                    AssistantMessage(
                        id=f"resume-asst-{idx}",
                        role="assistant",
                        content="\n".join(text_chunks) if text_chunks else None,
                        tool_calls=tool_calls or None,
                    )
                )

    return MessagesSnapshotEvent(messages=agui_messages)


class TurnNode(BaseModel):
    """Summary of one user turn inside a conversation (for `/tree` and turn-level fork)."""

    turn_index: int
    message_index: int
    preview: str


def list_user_turns(messages: Sequence[ModelMessage]) -> list[TurnNode]:
    """Enumerate user prompt turns in `messages` for `/tree` navigation & branching."""
    from pydantic_ai.messages import BinaryContent, ModelRequest, UserPromptPart

    turns: list[TurnNode] = []
    for msg_idx, msg in enumerate(messages):
        if not isinstance(msg, ModelRequest):
            continue
        texts: list[str] = []
        media_labels: list[str] = []
        for part in msg.parts:
            if isinstance(part, UserPromptPart):
                if isinstance(part.content, str):
                    texts.append(part.content)
                else:
                    for x in part.content:
                        if isinstance(x, str):
                            texts.append(x)
                        elif isinstance(x, BinaryContent):
                            media_labels.append(x.media_type)
        joined = " ".join(" ".join(texts).split()).strip()
        if not joined and media_labels:
            joined = f"[{', '.join(media_labels[:3])} attachment]"
        if joined:
            turns.append(
                TurnNode(
                    turn_index=len(turns),
                    message_index=msg_idx,
                    preview=joined[:120],
                )
            )
    return turns


def slice_messages_through_turn(
    messages: Sequence[ModelMessage], turn_index: int
) -> list[ModelMessage]:
    """Return `messages` truncated cleanly through the end of `turn_index` (inclusive)."""
    from pydantic_ai.messages import ModelRequest, RetryPromptPart, ToolReturnPart

    turns = list_user_turns(messages)
    if not turns:
        return list(messages)
    if turn_index < 0 or turn_index >= len(turns):
        raise ValueError(f"Turn index {turn_index} out of range (0..{len(turns) - 1}).")
    if turn_index + 1 < len(turns):
        end_idx = turns[turn_index + 1].message_index
        sliced = list(messages[:end_idx])
        boundary = messages[end_idx]
        if isinstance(boundary, ModelRequest):
            # A request can carry both the previous turn's tool outputs and the
            # next user prompt. Keep the outputs when cutting at that boundary.
            results = [
                part for part in boundary.parts
                if isinstance(part, ToolReturnPart)
                or (isinstance(part, RetryPromptPart) and part.tool_name is not None)
            ]
            if results:
                sliced.append(ModelRequest(parts=results, timestamp=boundary.timestamp))
    else:
        sliced = list(messages)
    return sanitize_resumed_messages(sliced)


def export_session_html(summary: SessionSummary, messages: Sequence[ModelMessage]) -> str:
    """Render a self-contained HTML transcript (light/dark via `prefers-color-scheme`)."""
    import html as _html

    from pydantic_ai.messages import (
        BinaryContent,
        ModelRequest,
        ModelResponse,
        TextPart,
        ThinkingPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )
    from ara.core.attachments import MODEL_NATIVE_IMAGE_MIMES, format_byte_size

    blocks: list[str] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    if isinstance(part.content, str):
                        body_html_frag = f"<pre>{_html.escape(part.content)}</pre>"
                    else:
                        frags: list[str] = []
                        for item in part.content:
                            if isinstance(item, str):
                                if item.strip():
                                    frags.append(f"<pre>{_html.escape(item)}</pre>")
                            elif isinstance(item, BinaryContent):
                                if item.media_type in MODEL_NATIVE_IMAGE_MIMES:
                                    frags.append(
                                        f'<img class="attach-img" src="data:{item.media_type};base64,{item.base64}" '
                                        f'alt="Attached {item.media_type}" loading="lazy" />'
                                    )
                                else:
                                    frags.append(
                                        f'<span class="attach-badge">{_html.escape(item.media_type)} · '
                                        f"{_html.escape(format_byte_size(len(item.data)))}</span>"
                                    )
                            else:
                                frags.append(f"<pre>{_html.escape(str(item))}</pre>")
                        body_html_frag = "".join(frags)
                    blocks.append(
                        f'<article class="msg user"><header>User</header>{body_html_frag}</article>'
                    )
                elif isinstance(part, ToolReturnPart):
                    content = (
                        part.content
                        if isinstance(part.content, str)
                        else to_json(part.content).decode("utf-8")
                    )
                    blocks.append(
                        f'<details class="tool-return"><summary>Tool result · '
                        f"{_html.escape(part.tool_name)}</summary>"
                        f"<pre>{_html.escape(content[:8000])}</pre></details>"
                    )
        elif isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, ThinkingPart) and part.content:
                    blocks.append(
                        f'<details class="thinking"><summary>Reasoning</summary>'
                        f"<pre>{_html.escape(part.content)}</pre></details>"
                    )
                elif isinstance(part, ToolCallPart):
                    args_str = part.args_as_json_str()
                    blocks.append(
                        f'<details class="tool-call"><summary>Tool call · '
                        f"{_html.escape(part.tool_name)}</summary>"
                        f"<pre>{_html.escape(args_str[:4000])}</pre></details>"
                    )
                elif isinstance(part, TextPart) and part.content:
                    blocks.append(
                        f'<article class="msg assistant"><header>Assistant</header>'
                        f"<pre>{_html.escape(part.content)}</pre></article>"
                    )

    title = _html.escape(summary.title or f"Ara Session {summary.session_id[:8]}")
    meta_bits = " · ".join(
        bit
        for bit in (
            summary.model,
            summary.agent_name,
            summary.branch,
            f"{summary.message_count} messages",
        )
        if bit
    )
    body_html = "\n".join(blocks) or "<p>Empty session.</p>"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; --bg: #0f1115; --fg: #e7e9ee; --muted: #8b949e; --card: #171a21; --border: #2a2f3a; --user: #1e2636; }}
  @media (prefers-color-scheme: light) {{ :root {{ --bg: #f8f9fb; --fg: #14171f; --muted: #5c6472; --card: #ffffff; --border: #d8dee9; --user: #eef3ff; }} }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0 auto; max-width: 56rem; padding: 2rem 1.25rem; background: var(--bg); color: var(--fg); font: 14px/1.55 ui-sans-serif, system-ui, sans-serif; }}
  header.doc {{ border-bottom: 1px solid var(--border); padding-bottom: 1rem; margin-bottom: 1.5rem; }}
  header.doc h1 {{ margin: 0 0 .35rem; font-size: 1.25rem; }}
  header.doc p {{ margin: 0; color: var(--muted); font-size: 0.85rem; }}
  article.msg, details {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: .85rem 1rem; margin: .75rem 0; }}
  article.msg.user {{ background: var(--user); }}
  article.msg header {{ font-size: 0.72rem; font-weight: 600; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin-bottom: .4rem; }}
  summary {{ cursor: pointer; color: var(--muted); font-size: 0.82rem; font-weight: 600; }}
  pre {{ margin: .35rem 0 0; white-space: pre-wrap; word-break: break-word; font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; }}
  img.attach-img {{ display: block; max-width: min(100%, 32rem); max-height: 24rem; border-radius: 8px; margin: .5rem 0; border: 1px solid var(--border); }}
  .attach-badge {{ display: inline-block; padding: .2rem .55rem; margin: .3rem .3rem .3rem 0; border-radius: 999px; border: 1px solid var(--border); font: 12px/1.3 ui-monospace, SFMono-Regular, Menlo, monospace; color: var(--muted); }}
</style>
</head>
<body>
<header class="doc"><h1>{title}</h1><p>{_html.escape(meta_bits)}</p></header>
<main>{body_html}</main>
</body>
</html>
"""
