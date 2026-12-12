"""Leaf runtime data types: queued prompts, journal records, AskUser payloads, model choices,
reasoning-effort normalization, agent profiles, and the active side-stream context var.

Imports no other `ara.core.runtime` module so every collaborator can depend on it.
"""

from __future__ import annotations

import asyncio
import contextvars
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ag_ui.core import BaseEvent, InputContent
from pydantic import BaseModel, Field
from pydantic_ai import Agent

from ara.core.protocol import REASONING_EFFORT_LEVELS


def monotonic() -> float:
    """Turn, lock-wait, and approval clock for the runtime.

    Reads `ara.core.session.time` at call time so the documented test seam
    `monkeypatch.setattr("ara.core.session.time", ...)` keeps driving every
    collaborator after the `AraRuntime` decomposition.
    """
    from ara.core import session

    return session.time.monotonic()


# Active live command/action stream: `(thread_id_or_None, queue)`.
_ACTIVE_STREAM_VAR: contextvars.ContextVar[
    tuple[str | None, asyncio.Queue[BaseEvent | None]] | None
] = contextvars.ContextVar("ara_active_stream", default=None)


class QueuedPrompt(BaseModel):
    """One user prompt queued on a busy thread (either mid-run steer or post-turn follow-up)."""

    id: str = Field(default_factory=lambda: f"q-{uuid4().hex[:10]}")
    text: str
    kind: Literal["steer", "followUp"] = "followUp"
    attachments: list[str] = Field(default_factory=list)
    content: list[InputContent] | None = None
    created_at: float = Field(default_factory=time.time)


class JournalRecord(BaseModel):
    """One monotonically sequenced event recorded in `AraRuntime`'s replay journal."""

    seq: int
    thread_id: str
    run_id: str | None = None
    ts: float = Field(default_factory=time.time)
    event: dict[str, Any]


class CompactResult(BaseModel):
    """Summary returned by `AraRuntime.compact_thread` (`/compact`)."""

    thread_id: str
    before_messages: int
    after_messages: int
    before_tokens: int
    after_tokens: int
    compacted: bool


class WorktreeInfo(BaseModel):
    """Git worktree metadata attached to an isolated thread."""

    thread_id: str
    worktree_path: str
    branch: str


REASONING_EFFORT_LABELS: dict[str, str] = {
    "none": "None",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra",
    "max": "Max",
    "adaptive": "Adaptive",
}


def format_reasoning_effort(effort: str | None) -> str:
    """Format a canonical wire reasoning effort level for display (`None` -> `Default`)."""
    if not effort:
        return "Default"
    return REASONING_EFFORT_LABELS.get(effort, effort.capitalize())


def normalize_reasoning_effort(raw: str | bool | None) -> str | None:
    """Normalize user/API reasoning effort values into canonical wire levels (or `None` for default)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None if raw else "none"
    cleaned = raw.strip().lower()
    if not cleaned or cleaned in ("default", "auto"):
        return None
    aliases = {
        "off": "none",
        "disabled": "none",
        "extra": "xhigh",
        "extra-high": "xhigh",
        "extra_high": "xhigh",
    }
    normalized = aliases.get(cleaned, cleaned)
    if normalized not in REASONING_EFFORT_LEVELS:
        allowed = ", ".join(REASONING_EFFORT_LEVELS)
        raise ValueError(f"Unsupported reasoning effort {raw!r}; expected one of: default, {allowed}")
    return normalized


class ModelChoice(BaseModel):
    """One selectable model entry surfaced by `/model` and `GET /models`."""

    model_ref: str
    provider: str
    source: str = "subscription"
    context_window: int | None = None
    display_name: str | None = None


class InterruptDecision(BaseModel):
    """User's resolution of one AG-UI 1.0 interrupt."""

    interrupt_id: str
    approved: bool
    reason: str | None = None
    edited_args: dict[str, Any] | None = None
    cancelled: bool = False


class AskUserOption(BaseModel):
    """Single option in an `AskUser` question."""

    label: str
    description: str | None = None


class AskUserQuestion(BaseModel):
    """Single multiple-choice question from `AskUser`."""

    header: str
    question: str
    options: list[AskUserOption] = Field(default_factory=list)
    multi_select: bool = False


class AskUserPrompt(BaseModel):
    """Interactive question prompt raised mid-run via `CustomEvent(name='ara.ask_user')`."""

    request_id: str
    approval_tool: str | None = None
    questions: list[AskUserQuestion] = Field(default_factory=list)


USER_CANCELLED_TOOL_RETURN_CONTENT = (
    "Cancelled by the user before it finished; any partial effects may remain. "
    "Do not run this call again unless the user asks for it."
)


@dataclass(frozen=True, slots=True)
class AgentProfile:
    name: str
    spec_path: Path | None
    agent: Agent[Any, Any]
    is_read_only: bool
    allow_extensions: bool
    base_tool_names: frozenset[str]
    default_model_label: str | None
    default_reasoning_effort: str | None
