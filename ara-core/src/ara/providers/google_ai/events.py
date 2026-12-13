"""ACP event translation and tool permission handling for Antigravity."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from acp import Client, schema
from pydantic_ai.messages import FinishReason
from pydantic_ai.native_tools import WebSearchTool
from pydantic_ai.usage import RequestUsage

if TYPE_CHECKING:
    from ara.providers.google_ai.session import AntigravityACPSession


@dataclass(frozen=True)
class TextChunkEvent:
    text: str


@dataclass(frozen=True)
class ThoughtChunkEvent:
    text: str


@dataclass(frozen=True)
class ToolCallEvent:
    tool_call_id: str
    tool_name: str
    args: dict[str, Any]


# Antigravity built-in web search tool names translated to Pydantic AI's `WebSearchTool`.
_AGY_WEB_SEARCH_TOOL_NAMES: frozenset[str] = frozenset({"search_web", "web_search"})


@dataclass(frozen=True)
class NativeToolCallEvent:
    tool_call_id: str
    tool_name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class NativeToolReturnEvent:
    tool_call_id: str
    tool_name: str
    content: Any
    failed: bool = False


@dataclass(frozen=True)
class UsageEvent:
    usage: RequestUsage


@dataclass(frozen=True)
class StepBoundary:
    turn_complete: bool
    finish_reason: FinishReason = "stop"
    error: str | None = None


@dataclass(frozen=True)
class StreamCancelled:
    """Sentinel enqueued by `close_stream()` to wake a cancelled stream iterator cleanly."""


QueueItem = (
    TextChunkEvent
    | ThoughtChunkEvent
    | ToolCallEvent
    | NativeToolCallEvent
    | NativeToolReturnEvent
    | UsageEvent
    | StepBoundary
    | StreamCancelled
    | Exception
)

_ACP_STOP_REASON_MAP: dict[str, FinishReason] = {
    "end_turn": "stop",
    "max_tokens": "length",
    "max_turn_requests": "length",
    "refusal": "content_filter",
    "cancelled": "stop",
}


def map_stop_reason(stop_reason: str | None) -> FinishReason:
    if not stop_reason:
        return "stop"
    return _ACP_STOP_REASON_MAP.get(str(stop_reason), "stop")


def _match_ara_tool_name(
    raw_name: str | None, *, server_name: str, registered: set[str]
) -> str | None:
    """Normalize MCP tool names across ACP prefixes (`mcp__ara__x`, `mcp_ara_x`, `ara__x`, `ara:x`, `ara/x`, `x`).

    SHIM(agy-acp): ACP `ToolCallStart`/`request_permission` may prefix MCP tool
    names differently across CLI releases and notification types. Keep the
    recognized prefixes gated on the registered tool names.
    Remove when: `agy acp` standardizes MCP tool naming in ACP updates.
    """
    if not raw_name:
        return None
    for prefix in (
        f"mcp__{server_name}__",
        f"mcp_{server_name}_",
        f"{server_name}__",
        f"{server_name}:",
        f"{server_name}/",
    ):
        if raw_name.startswith(prefix):
            stripped = raw_name.removeprefix(prefix)
            if stripped in registered:
                return stripped
    return raw_name if raw_name in registered else None


def usage_from_acp(usage: Any | None) -> RequestUsage:
    if usage is None:
        return RequestUsage()
    thought_tokens = int(getattr(usage, "thought_tokens", 0) or 0)
    details = {"thoughts_tokens": thought_tokens} if thought_tokens > 0 else {}
    return RequestUsage(
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        cache_read_tokens=int(getattr(usage, "cached_read_tokens", 0) or 0),
        cache_write_tokens=int(getattr(usage, "cached_write_tokens", 0) or 0),
        output_reasoning_tokens=thought_tokens,
        details=details,
    )


class AntigravityACPClient(Client):
    """ACP `Client` translating Antigravity `session_update` & `request_permission` to Ara."""

    def __init__(self, *, session: AntigravityACPSession) -> None:
        self._session = session
        self._emitted_tool_calls: set[str] = set()
        self._emitted_native_calls: set[str] = set()
        self._emitted_native_returns: set[str] = set()

    def reset_turn(self) -> None:
        self._emitted_tool_calls.clear()
        self._emitted_native_calls.clear()
        self._emitted_native_returns.clear()

    def _is_allowed_native_web_search(self, name: str | None) -> bool:
        return (
            self._session.allow_native_web_search
            and isinstance(name, str)
            and name.lower() in _AGY_WEB_SEARCH_TOOL_NAMES
        )

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        del kwargs
        if not self._session.accepts_updates(self, session_id):
            return
        if isinstance(update, schema.AgentThoughtChunk):
            text = getattr(update.content, "text", None)
            if isinstance(text, str) and text:
                await self._session.enqueue(ThoughtChunkEvent(text=text))
            return

        if isinstance(update, schema.AgentMessageChunk):
            text = getattr(update.content, "text", None)
            if isinstance(text, str) and text:
                await self._session.enqueue(TextChunkEvent(text=text))
            return

        if isinstance(update, (schema.ToolCallStart, schema.ToolCallProgress)):
            call_id = update.tool_call_id
            candidate_name = update.name or update.title
            ara_tool = _match_ara_tool_name(
                candidate_name,
                server_name=self._session.bridge.server_name,
                registered=self._session.registered_tool_names,
            )
            if ara_tool is None:
                # Translate Antigravity's native `search_web` updates into Pydantic AI
                # `NativeToolCallPart` / `NativeToolReturnPart` without pausing the turn.
                if self._is_allowed_native_web_search(update.name or update.title):
                    raw_input = update.raw_input
                    args = (
                        raw_input
                        if isinstance(raw_input, dict)
                        else ({"query": raw_input} if raw_input is not None else {})
                    )
                    if call_id not in self._emitted_native_calls:
                        self._emitted_native_calls.add(call_id)
                        await self._session.enqueue(
                            NativeToolCallEvent(
                                tool_call_id=call_id,
                                tool_name=WebSearchTool.kind,
                                args=args,
                            )
                        )
                    status = str(getattr(update, "status", "") or "").lower()
                    if status in ("completed", "failed") and call_id not in self._emitted_native_returns:
                        self._emitted_native_returns.add(call_id)
                        raw_output = getattr(update, "raw_output", None)
                        content = (
                            raw_output
                            if raw_output is not None
                            else (update.title or "")
                        )
                        await self._session.enqueue(
                            NativeToolReturnEvent(
                                tool_call_id=call_id,
                                tool_name=WebSearchTool.kind,
                                content=content,
                                failed=(status == "failed"),
                            )
                        )
                return

            if call_id in self._emitted_tool_calls:
                return
            raw_input = update.raw_input
            if raw_input is None:
                return
            args = dict(raw_input) if isinstance(raw_input, dict) else {"input": raw_input}
            # SHIM(agy-acp): Antigravity injects a synthetic `toolSummary` field
            # into ACP tool notifications for its UI. Preserve it when the MCP
            # tool declares a parameter with that name.
            # Remove when: `agy acp` stops adding extra keys to MCP tool arguments.
            allowed_props = self._session.registered_tool_properties.get(ara_tool)
            if (
                isinstance(args, dict)
                and "toolSummary" in args
                and (allowed_props is None or "toolSummary" not in allowed_props)
            ):
                args.pop("toolSummary", None)
            try:
                self._session.bridge.expect_call(call_id, ara_tool, args)
            except RuntimeError as exc:
                await self._session.enqueue(exc)
                return
            self._emitted_tool_calls.add(call_id)
            await self._session.enqueue(
                ToolCallEvent(tool_call_id=call_id, tool_name=ara_tool, args=args)
            )
            await self._session.enqueue(
                StepBoundary(turn_complete=False, finish_reason="tool_call")
            )

    async def request_permission(
        self,
        options: list[schema.PermissionOption],
        session_id: str,
        tool_call: schema.ToolCallUpdate,
        **kwargs: Any,
    ) -> schema.RequestPermissionResponse:
        """Allow ONLY Ara's bridged MCP tools (plus native `search_web` when requested)."""
        del session_id, kwargs
        candidate = getattr(tool_call, "name", None) or getattr(tool_call, "title", None)
        ara_tool = _match_ara_tool_name(
            candidate,
            server_name=self._session.bridge.server_name,
            registered=self._session.registered_tool_names,
        )
        if ara_tool is not None or self._is_allowed_native_web_search(candidate):
            allow_opt = next(
                (o for o in options if getattr(o, "kind", "") in ("allow_once", "allow_always")),
                options[0] if options else None,
            )
            if allow_opt is not None:
                return schema.RequestPermissionResponse(
                    outcome=schema.AllowedOutcome(
                        outcome="selected", option_id=allow_opt.option_id
                    )
                )
        return schema.RequestPermissionResponse(
            outcome=schema.DeniedOutcome(outcome="cancelled")
        )
