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

import os
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from pydantic_core import from_json, to_json

from ara.settings import get_settings

if TYPE_CHECKING:
    from ag_ui.core import MessagesSnapshotEvent
    from pydantic_ai.messages import ModelMessage

_VALID_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class SessionSummary(BaseModel):
    """Metadata header for one persisted Ara session."""

    session_id: str
    workspace_dir: str
    agent_name: str = "ara"
    model: str = "default"
    reasoning_effort: str | None = None
    title: str = ""
    message_count: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class _SessionMetaRecord(BaseModel):
    type: Literal["meta"] = "meta"
    summary: SessionSummary


def _validate_session_id(session_id: str) -> str:
    """Strictly validate a session ID or prefix (blocks glob & path traversal)."""
    cleaned = session_id.strip()
    if not cleaned or not _VALID_SESSION_ID_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid session id {session_id!r}; expected only letters, digits, '-' or '_'."
        )
    return cleaned


class SessionStore:
    """File-backed JSONL session store under `~/.config/ara/sessions/`."""

    def __init__(self, sessions_dir: Path | None = None) -> None:
        self._explicit_dir = sessions_dir

    @property
    def sessions_dir(self) -> Path:
        if self._explicit_dir is not None:
            return self._explicit_dir
        return get_settings().resolved_config_dir / "sessions"

    def _path_for(self, session_id: str) -> Path:
        safe_id = _validate_session_id(session_id)
        return self.sessions_dir / f"{safe_id}.jsonl"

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
    ) -> SessionSummary:
        """Atomically persist `messages` and return the updated `SessionSummary`."""
        from pydantic_ai.messages import ModelMessagesTypeAdapter

        directory = self.sessions_dir
        directory.mkdir(parents=True, exist_ok=True)
        target = self._path_for(session_id)

        existing = self._read_meta(target)
        now = datetime.now(UTC)
        created_at = existing.created_at if existing is not None else now
        # Preserve original workspace when resuming a session from another directory.
        resolved_workspace = (
            existing.workspace_dir if existing is not None else str(workspace_dir.resolve())
        )
        resolved_title = (
            title.strip()
            if title and title.strip()
            else (existing.title if existing and existing.title else _derive_title(messages))
        )

        summary = SessionSummary(
            session_id=session_id,
            workspace_dir=resolved_workspace,
            agent_name=agent_name,
            model=model,
            reasoning_effort=reasoning_effort,
            title=resolved_title,
            message_count=len(messages),
            created_at=created_at,
            updated_at=now,
        )

        meta_line = _SessionMetaRecord(summary=summary).model_dump_json()
        raw_messages = ModelMessagesTypeAdapter.dump_python(list(messages), mode="json")
        messages_line = to_json({"type": "messages", "messages": raw_messages}).decode("utf-8")

        tmp_path = target.with_suffix(f".{uuid4().hex[:8]}.tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(meta_line)
                fh.write("\n")
                fh.write(messages_line)
                fh.write("\n")
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return summary

    def load(self, session_id: str) -> tuple[SessionSummary, list[ModelMessage]]:
        """Load one session by exact ID or unambiguous ID prefix (sanitizing dangling tool calls)."""
        from pydantic_ai.messages import ModelMessagesTypeAdapter

        target = self._resolve_path(session_id)
        lines = target.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise ValueError(f"Session file is empty: {target}")
        meta = _SessionMetaRecord.model_validate_json(lines[0]).summary
        messages: list[ModelMessage] = []
        if len(lines) >= 2 and lines[1].strip():
            payload = from_json(lines[1])
            if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
                messages = list(ModelMessagesTypeAdapter.validate_python(payload["messages"]))
        return meta, sanitize_resumed_messages(messages)

    def list(
        self,
        *,
        workspace_dir: Path | None = None,
        query: str | None = None,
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
    ) -> tuple[SessionSummary, list[ModelMessage]]:
        """Duplicate an existing persisted session into a brand-new session ID."""
        source_meta, messages = self.load(session_id)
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
            messages=messages,
            title=fork_title,
        )
        return summary, messages

    def latest(self, *, workspace_dir: Path | None = None) -> SessionSummary | None:
        """Return the most recently updated session (for `ara -c`)."""
        found = self.list(workspace_dir=workspace_dir, limit=1)
        return found[0] if found else None

    def delete(self, session_id: str, *, exact: bool = False) -> bool:
        """Delete a session by exact ID (or unambiguous prefix when `exact=False`)."""
        try:
            target = (
                self._path_for(session_id)
                if exact
                else self._resolve_path(session_id)
            )
        except (FileNotFoundError, ValueError):
            return False
        if not target.is_file():
            return False
        target.unlink(missing_ok=True)
        return True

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
    """Repair trailing unprocessed tool calls so resumed sessions can accept new user prompts.

    When a run was cancelled mid-tool or exited on an unresolved approval
    (`DeferredToolRequests`), the saved history can end with a `ModelResponse`
    containing `ToolCallPart`s without matching `ToolReturnPart`s. Appending
    synthetic cancelled `ToolReturnPart`s satisfies Pydantic AI's history
    invariant while preserving the visible context of what was interrupted.
    """
    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart

    cleaned = list(messages)
    if not cleaned:
        return cleaned

    last = cleaned[-1]
    if isinstance(last, ModelResponse):
        pending_calls = [p for p in last.parts if isinstance(p, ToolCallPart)]
        if pending_calls:
            synthetic_returns = [
                ToolReturnPart(
                    tool_name=call.tool_name,
                    content="Cancelled: prior session ended before this tool call completed.",
                    tool_call_id=call.tool_call_id,
                )
                for call in pending_calls
            ]
            cleaned.append(ModelRequest(parts=synthetic_returns))
    return cleaned


def _derive_title(messages: Sequence[ModelMessage], *, max_chars: int = 80) -> str:
    """Extract a concise single-line title from the first user prompt."""
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    raw = part.content
                    if isinstance(raw, str):
                        text = " ".join(raw.split())
                    else:
                        text = " ".join(str(x) for x in raw if isinstance(x, str))
                        text = " ".join(text.split())
                    if text:
                        return text[: max_chars - 1] + "…" if len(text) > max_chars else text
    return "(untitled session)"


def messages_to_agui_snapshot(messages: Sequence[ModelMessage]) -> MessagesSnapshotEvent:
    """Convert Pydantic AI `ModelMessage` history into an AG-UI 1.0 `MessagesSnapshotEvent`."""
    from ag_ui.core import (
        AssistantMessage,
        FunctionCall,
        MessagesSnapshotEvent,
        ToolCall,
        ToolMessage,
        UserMessage,
    )
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        RetryPromptPart,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )

    agui_messages: list[Any] = []
    for idx, msg in enumerate(messages):
        if isinstance(msg, ModelRequest):
            user_chunks: list[str] = []
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    if isinstance(part.content, str):
                        user_chunks.append(part.content)
                    else:
                        user_chunks.extend(
                            str(item) for item in part.content if isinstance(item, str)
                        )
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
                elif isinstance(part, RetryPromptPart) and part.tool_call_id:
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
            if user_chunks:
                agui_messages.append(
                    UserMessage(
                        id=f"resume-user-{idx}",
                        role="user",
                        content="\n".join(user_chunks),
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
