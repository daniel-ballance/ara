"""Shared provider helpers using only stdlib + core `pydantic_ai` (no optional extras).

Keeps tool-return serialization and stateless-to-stateful message flattening in
one place so `_mcp_bridge`, `claude`, `google_ai`, and future providers can reuse
them without pulling in optional provider dependencies (`fastmcp`, `acp`, etc.).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

lazy from pydantic_ai.messages import (
    BinaryContent,
    InstructionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    SystemPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
lazy from pydantic_ai.models import ModelRequestParameters
lazy from pydantic_ai.tools import ToolDefinition


def strip_env_vars(keys: Iterable[str]) -> dict[str, str]:
    """Return a copy of `os.environ` with every variable in `keys` removed."""
    env = dict(os.environ)
    for var in keys:
        env.pop(var, None)
    return env


@dataclass(frozen=True)
class ToolResultPayload:
    """Serialized tool return passed back through an MCP/agentic tool bridge."""

    tool_name: str
    content: str
    is_error: bool = False
    tool_call_id: str | None = None


def _is_legacy_retry_prompt(part: Any) -> bool:
    return getattr(part, "part_kind", None) == "retry-prompt"


def serialize_tool_return(part: Any) -> ToolResultPayload:
    """Convert a Pydantic AI `ToolReturnPart` or legacy `RetryPromptPart` into plain text."""
    if _is_legacy_retry_prompt(part):
        return ToolResultPayload(
            tool_name=getattr(part, "tool_name", None) or "",
            content=f"Tool call retry requested:\n{part.model_response()}",
            is_error=True,
            tool_call_id=getattr(part, "tool_call_id", None),
        )

    content = part.content
    if isinstance(content, str):
        text = content
    elif isinstance(content, (dict, list, int, float, bool)) or content is None:
        text = json.dumps(content, ensure_ascii=False, default=str)
    else:
        text = part.model_response_str()

    return ToolResultPayload(
        tool_name=part.tool_name,
        content=text,
        is_error=part.outcome != "success",
        tool_call_id=part.tool_call_id,
    )


def bridge_tool_definitions(
    model_request_parameters: ModelRequestParameters,
) -> list[ToolDefinition]:
    """Return active tool definitions for a bridged provider (`declared_function_tools + output_tools`)."""
    return [
        *model_request_parameters.declared_function_tools,
        *model_request_parameters.output_tools,
    ]


def extract_instructions(
    messages: Sequence[ModelMessage],
    instruction_parts: Sequence[InstructionPart] | None = None,
) -> str:
    """Collect and deduplicate Pydantic AI system instructions/prompts for a request.

    Prefers structured `instruction_parts` (from `Model._get_instruction_parts`,
    which includes dynamic/capability instructions and `prompted_output_instructions`)
    alongside any standing `SystemPromptPart`s in `messages`.
    """
    chunks: list[str] = []
    if instruction_parts is not None:
        for ipart in instruction_parts:
            if ipart.content:
                chunks.append(ipart.content)
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, SystemPromptPart) and part.content:
                        chunks.append(part.content)
    else:
        for msg in messages:
            if isinstance(msg, ModelRequest):
                if msg.instructions:
                    chunks.append(msg.instructions)
                for part in msg.parts:
                    if isinstance(part, SystemPromptPart) and part.content:
                        chunks.append(part.content)
    seen: set[str] = set()
    deduped: list[str] = []
    for chunk in chunks:
        if chunk not in seen:
            seen.add(chunk)
            deduped.append(chunk)
    return "\n\n".join(deduped)


def format_user_part(part: UserPromptPart) -> str:
    """Flatten a `UserPromptPart` into plain text for prompt-driven agentic backends."""
    content = part.content
    if isinstance(content, str):
        return content
    chunks: list[str] = []
    for item in content:
        if isinstance(item, str):
            chunks.append(item)
        elif isinstance(item, BinaryContent):
            chunks.append(f"[Attachment: {item.media_type}, {len(item.data)} bytes]")
        else:
            chunks.append(f"[{type(item).__name__}]")
    return "\n".join(chunks)


def extract_latest_user_attachments(messages: Sequence[ModelMessage]) -> list[BinaryContent]:
    """Return any `BinaryContent` attachments from the final `ModelRequest`."""
    if not messages or not isinstance(messages[-1], ModelRequest):
        return []
    attachments: list[BinaryContent] = []
    for part in messages[-1].parts:
        if isinstance(part, UserPromptPart) and not isinstance(part.content, str):
            for item in part.content:
                if isinstance(item, BinaryContent):
                    attachments.append(item)
    return attachments


def extract_latest_tool_returns(messages: Sequence[ModelMessage]) -> list[ToolResultPayload]:
    """Return serialized tool results from the final `ModelRequest`, if any."""
    if not messages or not isinstance(messages[-1], ModelRequest):
        return []
    payloads: list[ToolResultPayload] = []
    for part in messages[-1].parts:
        if (isinstance(part, ToolReturnPart) or _is_legacy_retry_prompt(part)) and getattr(part, "tool_name", None):
            payloads.append(serialize_tool_return(part))
    return payloads


def extract_latest_user_prompt(messages: Sequence[ModelMessage]) -> str:
    """Extract the latest user prompt text from the final `ModelRequest`."""
    if not messages or not isinstance(messages[-1], ModelRequest):
        return ""
    texts: list[str] = []
    for part in messages[-1].parts:
        if isinstance(part, UserPromptPart):
            texts.append(format_user_part(part))
        elif isinstance(part, RetryFeedbackPart):
            texts.append(part.model_response())
        elif _is_legacy_retry_prompt(part):
            model_resp = getattr(part, "model_response", None)
            if callable(model_resp):
                texts.append(str(model_resp()))
    return "\n\n".join(t for t in texts if t)


def serialize_history_seed(messages: Sequence[ModelMessage]) -> str:
    """Serialize prior turns into a compact transcript when seeding a fresh backend session.

    Used when starting a brand-new stateful subprocess session mid-conversation
    (for example after `FallbackCompaction`, `/rewind`, or resuming a saved Ara session).
    """
    if len(messages) <= 1:
        return extract_latest_user_prompt(messages)

    lines: list[str] = ["<conversation_history>"]
    for msg in messages[:-1]:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    lines.append(f"User: {format_user_part(part)}")
                elif isinstance(part, ToolReturnPart) or _is_legacy_retry_prompt(part):
                    payload = serialize_tool_return(part)
                    lines.append(f"ToolResult({payload.tool_name}): {payload.content}")
                elif isinstance(part, RetryFeedbackPart):
                    lines.append(f"Feedback: {part.model_response()}")
        elif isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, TextPart) and part.content:
                    lines.append(f"Assistant: {part.content}")
                elif isinstance(part, ToolCallPart):
                    lines.append(f"ToolCall({part.tool_name}): {part.args_as_json_str()}")
    lines.append("</conversation_history>")

    latest = extract_latest_user_prompt(messages)
    if latest:
        lines.append("")
        lines.append(latest)
    return "\n".join(lines)
