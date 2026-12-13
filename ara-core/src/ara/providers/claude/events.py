"""Anthropic SSE event translation, usage tracking, and settings resolution for `claude:`."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from pydantic_ai.messages import (
    FinishReason,
    ModelResponseStreamEvent,
    NativeToolCallPart,
    NativeToolReturnPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.native_tools import AbstractNativeTool, WebFetchTool, WebSearchTool
from pydantic_ai.profiles.anthropic import (
    AnthropicModelProfile,
    AnthropicThinkingDisplay,
    resolve_anthropic_effort,
    resolve_anthropic_thinking_display,
)
from pydantic_ai.settings import ModelSettings, ThinkingEffort, ThinkingLevel
from pydantic_ai.usage import RequestUsage

# Claude Code built-in tools we safely expose when requested via Pydantic AI
# `native_tools` (workspace/shell/agent built-ins stay stripped via `tools=[...]`).
CLAUDE_NATIVE_TOOL_MAP: dict[type[AbstractNativeTool], str] = {
    WebSearchTool: "WebSearch",
    WebFetchTool: "WebFetch",
}
CLAUDE_TOOL_TO_NATIVE_KIND: dict[str, str] = {
    "WebSearch": WebSearchTool.kind,
    "WebFetch": WebFetchTool.kind,
}

_STOP_REASON_MAP: dict[str, FinishReason] = {
    "compaction": "stop",
    "end_turn": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "stop_sequence": "stop",
    "tool_use": "tool_call",
    "refusal": "content_filter",
}

_LEGACY_THINKING_BUDGET_MAP: dict[ThinkingLevel, int] = {
    True: 10_000,
    "minimal": 1_024,
    "low": 2_048,
    "medium": 10_000,
    "high": 16_384,
    "xhigh": 32_768,
    "max": 32_768,
}

_VALID_EFFORTS: frozenset[str] = frozenset({"low", "medium", "high", "xhigh", "max"})


@dataclass(frozen=True)
class StepBoundary:
    """Sentinel placed on the turn queue when one Pydantic AI model step finishes."""

    turn_complete: bool  # True after ResultMessage; False when paused for ToolCallPart
    finish_reason: FinishReason = "stop"
    error: str | None = None
    api_error_status: int | None = None


@dataclass(frozen=True)
class StreamCancelled:
    """Sentinel enqueued by `close_stream()` to wake a cancelled stream iterator cleanly."""


def requested_claude_native_tools(
    model_request_parameters: ModelRequestParameters,
) -> tuple[str, ...]:
    names = {
        CLAUDE_NATIVE_TOOL_MAP[type(tool)]
        for tool in model_request_parameters.native_tools
        if type(tool) in CLAUDE_NATIVE_TOOL_MAP
    }
    return tuple(sorted(names))


def map_stop_reason(
    stop_reason: str | None, *, default: FinishReason = "stop"
) -> FinishReason:
    if not stop_reason:
        return default
    return _STOP_REASON_MAP.get(stop_reason, default)


def usage_from_dict(usage: Mapping[str, Any] | None) -> RequestUsage:
    """Build a `RequestUsage` from one Anthropic usage payload, preserving thinking & search details."""
    if not usage:
        return RequestUsage()
    details: dict[str, int] = {}
    output_details = usage.get("output_tokens_details")
    thinking_tokens = 0
    if isinstance(output_details, Mapping):
        raw_thinking = output_details.get("thinking_tokens")
        if isinstance(raw_thinking, int) and raw_thinking > 0:
            thinking_tokens = raw_thinking
            details["thinking_tokens"] = thinking_tokens
    server_tool_use = usage.get("server_tool_use")
    if isinstance(server_tool_use, Mapping):
        raw_searches = server_tool_use.get("web_search_requests")
        if isinstance(raw_searches, int) and raw_searches > 0:
            details["web_search_requests"] = raw_searches
    return RequestUsage(
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
        cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
        output_reasoning_tokens=thinking_tokens,
        details=details,
    )


@dataclass
class ClaudeUsageTracker:
    """Merge cumulative Anthropic SSE usage per API pass without double-counting.

    In Anthropic's Messages SSE stream, `message_start.message.usage` carries
    initial counts and `message_delta.usage` carries cumulative totals for that
    same API call. A single bridged step can span multiple API calls (e.g. when
    native `WebSearch` runs inside Claude Code), so each pass merges cumulatively
    by `pass_index` and the step total is the sum of all passes.
    """

    _passes: dict[int, dict[str, Any]] = field(default_factory=dict)

    def update(self, pass_index: int, raw_usage: Any) -> RequestUsage:
        if isinstance(raw_usage, Mapping):
            merged = self._passes.setdefault(pass_index, {})
            for key, value in raw_usage.items():
                if value is not None:
                    merged[key] = value
        return self.total()

    def total(self) -> RequestUsage:
        combined = RequestUsage()
        for raw in self._passes.values():
            combined += usage_from_dict(raw)
        return combined

    @property
    def has_data(self) -> bool:
        return bool(self._passes)


def _normalize_explicit_effort(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if text == "minimal":
        return "low"
    return text if text in _VALID_EFFORTS else None


def resolve_claude_settings(
    model_settings: ModelSettings | None,
    *,
    default_effort: str | None,
    profile: Mapping[str, Any] | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Map Pydantic AI / Ara `ModelSettings` into Claude Agent SDK `(effort, thinking)`.

    Honors `AnthropicModelProfile` flags (`anthropic_supports_adaptive_thinking`,
    `anthropic_supports_effort`, `anthropic_supports_xhigh_effort`,
    `anthropic_supports_max_effort`, `thinking_always_enabled`) and defaults
    unified thinking display to `'summarized'` so Claude Opus 4.7+/5+ models
    return readable thinking text instead of omitting it.
    """
    if not model_settings:
        return _normalize_explicit_effort(default_effort), None

    prof = cast(AnthropicModelProfile, profile or {})
    supports_adaptive = bool(prof.get("anthropic_supports_adaptive_thinking", True))
    supports_effort = bool(prof.get("anthropic_supports_effort", True))
    supports_xhigh = bool(prof.get("anthropic_supports_xhigh_effort", False))
    supports_max = bool(prof.get("anthropic_supports_max_effort", True))
    always_thinks = bool(prof.get("thinking_always_enabled", False))

    raw_display = model_settings.get("anthropic_thinking_display")
    typed_display: AnthropicThinkingDisplay | None = (
        raw_display if raw_display in ("summarized", "omitted") else None
    )
    thinking_summary = model_settings.get("thinking_summary")
    display = resolve_anthropic_thinking_display(
        typed_display,
        thinking_summary if isinstance(thinking_summary, bool) else None,
    )

    unified_thinking = model_settings.get("thinking")
    explicit_effort = model_settings.get("anthropic_effort")
    resolved_effort: str | None
    if explicit_effort is not None:
        resolved_effort = _normalize_explicit_effort(explicit_effort)
    elif isinstance(unified_thinking, str) and supports_effort:
        resolved_effort = resolve_anthropic_effort(
            cast(ThinkingEffort, unified_thinking),
            supports_xhigh=supports_xhigh,
            supports_max=supports_max,
        )
    elif unified_thinking is False and always_thinks and supports_effort:
        resolved_effort = "low"
    else:
        resolved_effort = _normalize_explicit_effort(default_effort)

    thinking_cfg: dict[str, Any] | None = None
    raw_thinking = model_settings.get("anthropic_thinking")
    if isinstance(raw_thinking, Mapping):
        ttype = raw_thinking.get("type")
        if ttype == "adaptive":
            thinking_cfg = {"type": "adaptive"}
            if raw_thinking.get("display") in ("summarized", "omitted"):
                thinking_cfg["display"] = raw_thinking["display"]
            elif display is not None:
                thinking_cfg["display"] = display
        elif ttype == "enabled":
            thinking_cfg = {
                "type": "enabled",
                "budget_tokens": int(raw_thinking.get("budget_tokens") or 10_000),
            }
            if raw_thinking.get("display") in ("summarized", "omitted"):
                thinking_cfg["display"] = raw_thinking["display"]
            elif display is not None:
                thinking_cfg["display"] = display
        elif ttype in ("disabled", "between_tools") and not always_thinks:
            thinking_cfg = {"type": "disabled"}
    elif unified_thinking is False:
        if always_thinks:
            thinking_cfg = {"type": "adaptive"}
            if display is not None:
                thinking_cfg["display"] = display
        else:
            thinking_cfg = {"type": "disabled"}
    elif unified_thinking is True or isinstance(unified_thinking, str):
        if supports_adaptive:
            thinking_cfg = {"type": "adaptive", "display": display or "summarized"}
        else:
            budget = _LEGACY_THINKING_BUDGET_MAP.get(cast(ThinkingLevel, unified_thinking), 10_000)
            thinking_cfg = {
                "type": "enabled",
                "budget_tokens": budget,
                "display": display or "summarized",
            }
    elif display is not None and prof.get("thinking_enabled_by_default", False):
        thinking_cfg = {"type": "adaptive", "display": display}

    return resolved_effort, thinking_cfg


def emit_content_block_start(
    *,
    parts_manager: Any,
    strip_prefix: Any,
    step_idx: int,
    ev: Mapping[str, Any],
    native_block_indices: set[tuple[int, int]],
) -> tuple[bool, list[ModelResponseStreamEvent]]:
    """Translate an Anthropic `content_block_start` SSE dict into Pydantic AI events."""
    index = ev.get("index", 0)
    part_key = (step_idx, index)
    block = ev.get("content_block") or {}
    btype = block.get("type")
    if btype == "tool_use":
        raw_name = str(block.get("name") or "")
        if raw_name in CLAUDE_TOOL_TO_NATIVE_KIND:
            native_block_indices.add(part_key)
            return False, []
        tool_name = strip_prefix(raw_name)
        call_id = block.get("id")
        events = list(
            parts_manager.handle_tool_call_delta_events(
                vendor_part_id=part_key,
                tool_name=tool_name,
                args=None,
                tool_call_id=str(call_id) if call_id else None,
            )
        )
        return True, events
    if btype == "text" and block.get("text"):
        return True, list(
            parts_manager.handle_text_delta(vendor_part_id=part_key, content=str(block["text"]))
        )
    if btype == "thinking" and block.get("thinking"):
        return True, list(
            parts_manager.handle_thinking_delta(
                vendor_part_id=part_key, content=str(block["thinking"])
            )
        )
    return False, []


def emit_content_block_delta(
    *,
    parts_manager: Any,
    step_idx: int,
    ev: Mapping[str, Any],
    native_block_indices: set[tuple[int, int]],
) -> tuple[bool, list[ModelResponseStreamEvent]]:
    """Translate an Anthropic `content_block_delta` SSE dict into Pydantic AI events."""
    index = ev.get("index", 0)
    part_key = (step_idx, index)
    delta = ev.get("delta") or {}
    dtype = delta.get("type")
    if dtype == "text_delta" and delta.get("text"):
        return True, list(
            parts_manager.handle_text_delta(vendor_part_id=part_key, content=str(delta["text"]))
        )
    if dtype == "thinking_delta" and delta.get("thinking"):
        return True, list(
            parts_manager.handle_thinking_delta(
                vendor_part_id=part_key, content=str(delta["thinking"])
            )
        )
    if dtype == "signature_delta" and delta.get("signature"):
        return True, list(
            parts_manager.handle_thinking_delta(
                vendor_part_id=part_key, signature=str(delta["signature"])
            )
        )
    if dtype == "input_json_delta" and delta.get("partial_json"):
        if part_key in native_block_indices:
            return False, []
        return True, list(
            parts_manager.handle_tool_call_delta_events(
                vendor_part_id=part_key, args=str(delta["partial_json"])
            )
        )
    return False, []


def emit_assistant_fallback_parts(
    *,
    parts_manager: Any,
    strip_prefix: Any,
    provider_name: str,
    step_idx: int,
    content: list[Any],
    saw_stream_deltas: bool,
    native_call_ids: dict[str, str],
    thinking_cls: type[Any],
    text_cls: type[Any],
    tool_use_cls: type[Any],
) -> Iterator[ModelResponseStreamEvent]:
    """Emit native tool calls from `AssistantMessage` plus non-streamed fallback parts."""
    for block in content:
        if isinstance(block, tool_use_cls) and block.name in CLAUDE_TOOL_TO_NATIVE_KIND:
            native_kind = CLAUDE_TOOL_TO_NATIVE_KIND[block.name]
            native_call_ids[block.id] = native_kind
            yield parts_manager.handle_part(
                vendor_part_id=f"native-call:{block.id}",
                part=NativeToolCallPart(
                    tool_name=native_kind,
                    args=block.input,
                    tool_call_id=block.id,
                    provider_name=provider_name,
                ),
            )
    if saw_stream_deltas:
        return
    for idx, block in enumerate(content):
        part_key = (step_idx, idx)
        if isinstance(block, thinking_cls):
            yield from parts_manager.handle_thinking_delta(
                vendor_part_id=part_key, content=block.thinking, signature=block.signature
            )
        elif isinstance(block, text_cls):
            yield from parts_manager.handle_text_delta(vendor_part_id=part_key, content=block.text)
        elif isinstance(block, tool_use_cls) and block.name not in CLAUDE_TOOL_TO_NATIVE_KIND:
            yield from parts_manager.handle_tool_call_delta_events(
                vendor_part_id=part_key,
                tool_name=strip_prefix(block.name),
                args=json.dumps(block.input, ensure_ascii=False),
                tool_call_id=block.id,
            )


def emit_native_tool_returns(
    *,
    parts_manager: Any,
    provider_name: str,
    content: Any,
    native_call_ids: dict[str, str],
    tool_result_cls: type[Any],
) -> Iterator[ModelResponseStreamEvent]:
    """Emit `NativeToolReturnPart`s for Claude Code native web tool results."""
    if not isinstance(content, list):
        return
    for block in content:
        if isinstance(block, tool_result_cls) and block.tool_use_id in native_call_ids:
            native_kind = native_call_ids[block.tool_use_id]
            yield parts_manager.handle_part(
                vendor_part_id=f"native-ret:{block.tool_use_id}",
                part=NativeToolReturnPart(
                    tool_name=native_kind,
                    content=block.content if block.content is not None else "",
                    tool_call_id=block.tool_use_id,
                    outcome="failed" if block.is_error else "success",
                    provider_name=provider_name,
                ),
            )
