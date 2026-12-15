"""Data models for Ara's AG-UI Textual TUI.

Wire-level runtime types (`InterruptDecision`, `AskUser*`, `StatusChip`) come
from `ara.core`; internal reducer-to-app `UIAction` instructions use
lightweight slotted dataclasses.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field
from pydantic_core import from_json

from ara.core import (
    AskUserOption,
    AskUserPrompt,
    AskUserQuestion,
    InterruptDecision,
    StatusChip,
)
from ara.core.protocol import BASIC_CATALOG_ID

__all__ = [
    "A2UISurfaceItem",
    "AppendItemAction",
    "AskUserOption",
    "AskUserPrompt",
    "AskUserQuestion",
    "AskUserRequestedAction",
    "AskUserResolvedAction",
    "AssistantMessageItem",
    "CanvasUpdatedAction",
    "ClearTranscriptAction",
    "InterruptDecision",
    "InterruptPrompt",
    "InterruptRequestedAction",
    "McpAppItem",
    "NoticeItem",
    "ReasoningItem",
    "RemoveItemAction",
    "RunStateChangedAction",
    "StatusChip",
    "StatusChipsUpdatedAction",
    "ToolCallItem",
    "TranscriptItem",
    "UIAction",
    "UpdateItemAction",
    "UsageTotals",
    "UsageUpdatedAction",
    "UserAttachmentSummary",
    "UserPromptItem",
    "summarize_input_content",
]


class UsageTotals(BaseModel):
    """Cumulative session token usage and most recent prompt context footprint."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    last_input_tokens: int = 0


class UserAttachmentSummary(BaseModel):
    """Display metadata for one attached screenshot or file on a user turn."""

    kind: Literal["image", "text", "document", "audio", "video"] = "document"
    name: str
    mime_type: str = "application/octet-stream"
    size_bytes: int | None = None


class UserPromptItem(BaseModel):
    """One user prompt rendered in the transcript."""

    kind: Literal["user"] = "user"
    id: str
    text: str
    attachments: list[UserAttachmentSummary] = Field(default_factory=list)


class ReasoningItem(BaseModel):
    """A model reasoning / thinking block (collapsible by default)."""

    kind: Literal["reasoning"] = "reasoning"
    id: str
    text: str = ""
    done: bool = False
    started_at_ms: int | None = None
    ended_at_ms: int | None = None

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at_ms is None or self.ended_at_ms is None:
            return None
        return max(0, self.ended_at_ms - self.started_at_ms) / 1000.0


class AssistantMessageItem(BaseModel):
    """A streamed assistant markdown message."""

    kind: Literal["assistant"] = "assistant"
    id: str
    text: str = ""
    done: bool = False


class ToolCallItem(BaseModel):
    """One tool invocation and its streamed arguments and result."""

    kind: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    args_raw: str = ""
    args_complete: bool = False
    result: str = ""
    status: Literal["running", "done", "error"] = "running"
    parent_message_id: str | None = None
    subagent_run_id: str | None = None

    @property
    def parsed_args(self) -> dict[str, Any] | None:
        if not self.args_raw.strip():
            return None
        try:
            loaded = from_json(self.args_raw)
        except ValueError:
            return None
        return loaded if isinstance(loaded, dict) else None

    @property
    def summary(self) -> str:
        if self.args_complete:
            parsed = self.parsed_args
            if parsed is not None:
                for key in ("code", "command", "path", "pattern", "query", "url", "prompt"):
                    val = parsed.get(key)
                    if isinstance(val, str) and val.strip():
                        first_line = next(
                            (ln.strip() for ln in val.splitlines() if ln.strip()),
                            "",
                        )
                        return truncate_text(first_line, 72)
                compact = ", ".join(
                    f"{k}={truncate_text(str(v), 24)}" for k, v in list(parsed.items())[:3]
                )
                if compact:
                    return truncate_text(compact, 72)
        raw = self.args_raw.strip()
        if raw:
            return truncate_text(raw.splitlines()[0], 72)
        return ""


class McpAppItem(BaseModel):
    """Structured summary of an MCP Apps (SEP-1865) `mcp-apps` activity payload."""

    kind: Literal["mcp_app"] = "mcp_app"
    id: str
    resource_uri: str
    tool_input: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    server_id: str | None = None


class A2UISurfaceItem(BaseModel):
    """Canonical A2UI v1.0 surface carried over AG-UI `ACTIVITY_SNAPSHOT` or `ara.canvas.commit`."""

    kind: Literal["a2ui"] = "a2ui"
    id: str
    catalog_id: str = BASIC_CATALOG_ID
    operations: list[dict[str, Any]] = Field(default_factory=list)
    revision: int = 0
    surface_id: str | None = None
    instance_id: str | None = None
    placement: Literal["inline", "canvas", "removed"] = "inline"
    size: Literal["compact", "normal", "wide"] = "normal"
    stale: bool = False
    promoted: bool = False
    title: str | None = None
    last_interaction: dict[str, Any] | None = None


class NoticeItem(BaseModel):
    """Subtle inline status, warning, or error divider."""

    kind: Literal["notice"] = "notice"
    id: str
    text: str
    level: Literal["info", "warning", "error"] = "info"
    starts_turn: bool = False


TranscriptItem = Annotated[
    UserPromptItem
    | ReasoningItem
    | AssistantMessageItem
    | ToolCallItem
    | McpAppItem
    | A2UISurfaceItem
    | NoticeItem,
    Field(discriminator="kind"),
]


class InterruptPrompt(BaseModel):
    """Pending AG-UI 1.0 interrupt (e.g. tool approval) awaiting user input."""

    id: str
    reason: str | None = None
    message: str = ""
    tool_call_id: str | None = None
    response_schema: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None


# --- Internal Reducer -> App UI Actions (slotted dataclasses) ---


@dataclass(frozen=True, slots=True)
class AppendItemAction:
    item: TranscriptItem
    before_item_id: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateItemAction:
    item_id: str
    item: TranscriptItem
    delta: str | None = None
    done: bool = False
    render_body: bool = True


@dataclass(frozen=True, slots=True)
class RemoveItemAction:
    item_id: str


@dataclass(frozen=True, slots=True)
class RunStateChangedAction:
    running: bool
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class UsageUpdatedAction:
    usage: UsageTotals


@dataclass(frozen=True, slots=True)
class StatusChipsUpdatedAction:
    chips: tuple[StatusChip, ...]


@dataclass(frozen=True, slots=True)
class InterruptRequestedAction:
    interrupts: list[InterruptPrompt]


@dataclass(frozen=True, slots=True)
class AskUserResolvedAction:
    pass


@dataclass(frozen=True, slots=True)
class AskUserRequestedAction:
    prompt: AskUserPrompt


@dataclass(frozen=True, slots=True)
class ClearTranscriptAction:
    keep_active_card: bool = False


@dataclass(frozen=True, slots=True)
class CanvasUpdatedAction:
    tile_count: int
    reveal_hint: str = "none"
    needs_resync: bool = False
    actor: str = ""
    page_id: str | None = None
    instance_id: str | None = None


UIAction = (
    AppendItemAction
    | UpdateItemAction
    | RemoveItemAction
    | RunStateChangedAction
    | UsageUpdatedAction
    | StatusChipsUpdatedAction
    | InterruptRequestedAction
    | AskUserResolvedAction
    | AskUserRequestedAction
    | ClearTranscriptAction
    | CanvasUpdatedAction
)


def summarize_input_content(
    parts: Sequence[Any],
    *,
    estimate_data_size: bool = False,
) -> tuple[str, list[UserAttachmentSummary]]:
    """Extract joined display text and attachment summaries from AG-UI `InputContent` parts."""
    texts: list[str] = []
    summaries: list[UserAttachmentSummary] = []
    for part in parts:
        ptype = getattr(part, "type", None)
        if ptype == "text":
            t = getattr(part, "text", "")
            if isinstance(t, str) and t:
                texts.append(t)
            continue
        meta = getattr(part, "metadata", None)
        meta_dict = meta if isinstance(meta, dict) else {}
        src = getattr(part, "source", None)
        mime = str(
            getattr(src, "mime_type", None)
            or getattr(part, "mime_type", None)
            or "application/octet-stream"
        )
        kind: Literal["image", "audio", "video", "document"] = (
            ptype if ptype in ("image", "audio", "video", "document") else "document"
        )
        fname = (
            str(meta_dict.get("filename") or meta_dict.get("name") or "").strip()
            or f"{kind} ({mime})"
        )
        size_val = meta_dict.get("sizeBytes")
        size_bytes = int(size_val) if isinstance(size_val, int) else None
        if estimate_data_size and size_bytes is None and getattr(src, "type", None) == "data":
            val = getattr(src, "value", "")
            if isinstance(val, str) and val:
                size_bytes = max(0, (len(val.strip()) * 3) // 4)
        summaries.append(
            UserAttachmentSummary(
                kind=kind,
                name=fname,
                mime_type=mime,
                size_bytes=size_bytes,
            )
        )
    return "\n\n".join(texts), summaries


def truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1]}…"
