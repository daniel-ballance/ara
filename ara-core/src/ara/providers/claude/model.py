"""Pydantic AI `Model` driving stripped-down Claude Code via Claude Agent SDK + FastMCP.

How the queue-suspended FastMCP bridge works:
1. On the first turn, `ClaudeModel` starts an in-process `FastMCPToolBridge`
   exposing `model_request_parameters.function_tools` (for Ara, `run_code`) and
   connects a `ClaudeSDKClient` with Claude Code stripped down (`tools=[]`,
   `setting_sources=[]`, `skills=[]`, `plugins=[]`, `strict_mcp_config=True`,
   `verbatim_prompts=True`, `system_prompt=<ara instructions>`).
2. `ClaudeSDKClient` streams `StreamEvent` deltas (`thinking_delta`, `text_delta`,
   `input_json_delta`) directly into Pydantic AI's `StreamedResponse`, so Pax
   renders live output and `CodeMode(eager=True, speculate='declared')` runs
   concurrently while Claude writes code.
3. When Claude emits `ToolUseBlock`(s) for `mcp__ara__*`, `ClaudeModel` ends the
   current Pydantic AI step and returns `ToolCallPart`(s) while Claude Code's
   MCP HTTP call suspends inside `FastMCPToolBridge`.
4. Pydantic AI executes `run_code` (through `CodeMode`, `FileSystem`, `Shell`,
   `ToolOutputLimits`, `DetectLoops`, etc.) and invokes `ClaudeModel` again with
   the `ToolReturnPart`(s).
5. `ClaudeModel` delivers those tool results to the suspended FastMCP handler(s),
   resuming Claude Code inside its live session and prompt cache.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

# PEP 810 (Python 3.15): defer heavy `claude_agent_sdk` / `fastmcp` imports until a
# Claude session is actually opened (e.g. `ara.yaml` registers `claude:` in fallback/advisor
# specs that may never be invoked during a turn).
lazy from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    InMemorySessionStore,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from pydantic_ai.exceptions import ModelAPIError, UserError
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    ModelResponseStreamEvent,
    NativeToolCallPart,
    NativeToolReturnPart,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.native_tools import AbstractNativeTool, WebFetchTool, WebSearchTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RequestUsage

from ara.perf import measure_startup, measure_step
from ara.providers._common import (
    extract_instructions,
    extract_latest_tool_returns,
    extract_latest_user_attachments,
    extract_latest_user_prompt,
    serialize_history_seed,
)
lazy from ara.providers._mcp_bridge import FastMCPToolBridge
from ara.providers.claude.auth import PROVIDER_NAME, sdk_env
from ara.providers.claude.provider import ClaudeProvider

logger = logging.getLogger(__name__)

# Suggested Claude model slugs shown in Pax `/model add` and as offline fallback.
DEFAULT_MODELS: tuple[str, ...] = (
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-opus-4-8",
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
)


async def discover_models(provider: ClaudeProvider | None = None) -> list[str]:
    """Query the Claude Code CLI's live model catalog via `ClaudeSDKClient.get_server_info()`.

    Falls back to `DEFAULT_MODELS` when Claude Code isn't signed in or doesn't
    return a `models` list in `server_info`.
    """
    prov = provider or ClaudeProvider()
    options = ClaudeAgentOptions(
        cli_path=prov.binary.path,
        tools=[],
        setting_sources=[],
        skills=[],
        plugins=[],
        strict_mcp_config=True,
        session_store=InMemorySessionStore(),
        env=sdk_env(),
    )
    client = ClaudeSDKClient(options=options)
    try:
        await client.connect()
        info = await client.get_server_info()
    except Exception:
        return list(DEFAULT_MODELS)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass

    if not isinstance(info, dict):
        return list(DEFAULT_MODELS)

    raw_models = info.get("models")
    if not isinstance(raw_models, list):
        return list(DEFAULT_MODELS)

    names: list[str] = []
    pretty_map: dict[str, str] = {}
    for entry in raw_models:
        if isinstance(entry, str) and entry:
            names.append(entry)
        elif isinstance(entry, dict):
            # Prefer `resolvedModel` (e.g. `claude-sonnet-5-5`) over alias `value` (`sonnet`)
            # so Ara's `/model` menu and `anthropic_model_profile` get canonical model IDs.
            slug = (
                entry.get("resolvedModel")
                or entry.get("value")
                or entry.get("id")
                or entry.get("name")
            )
            if isinstance(slug, str) and slug:
                names.append(slug)
                disp = entry.get("displayName") or entry.get("label") or entry.get("name")
                if isinstance(disp, str) and disp.strip() and disp.strip() != slug:
                    pretty_map[slug] = disp.strip()
    if pretty_map:
        from ara.providers import register_model_display_names

        register_model_display_names("claude", pretty_map)
    return list(dict.fromkeys(names)) or list(DEFAULT_MODELS)


# Claude Code built-in tools we safely expose when requested via Pydantic AI
# `native_tools` (workspace/shell/agent built-ins stay stripped via `tools=[...]`).
_CLAUDE_NATIVE_TOOL_MAP: dict[type[AbstractNativeTool], str] = {
    WebSearchTool: "WebSearch",
    WebFetchTool: "WebFetch",
}
_CLAUDE_TOOL_TO_NATIVE_KIND: dict[str, str] = {
    "WebSearch": WebSearchTool.kind,
    "WebFetch": WebFetchTool.kind,
}


def _requested_claude_native_tools(
    model_request_parameters: ModelRequestParameters,
) -> tuple[str, ...]:
    names = {
        _CLAUDE_NATIVE_TOOL_MAP[type(tool)]
        for tool in model_request_parameters.native_tools
        if type(tool) in _CLAUDE_NATIVE_TOOL_MAP
    }
    return tuple(sorted(names))


@dataclass(frozen=True)
class _StepBoundary:
    """Sentinel placed on the turn queue when one Pydantic AI model step finishes."""

    turn_complete: bool  # True after ResultMessage; False when paused for ToolCallPart
    finish_reason: Literal["stop", "tool_call", "length", "error"] = "stop"
    error: str | None = None


def _usage_from_dict(usage: dict[str, Any] | None) -> RequestUsage:
    if not usage:
        return RequestUsage()
    return RequestUsage(
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
        cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
    )


def _resolve_claude_settings(
    model_settings: ModelSettings | None, *, default_effort: str | None
) -> tuple[str | None, dict[str, Any] | None]:
    """Map Pydantic AI / Pax `ModelSettings` into Claude Agent SDK `(effort, thinking)`."""
    if not model_settings:
        return default_effort, None

    effort = model_settings.get("anthropic_effort")
    if effort is None and isinstance(model_settings.get("thinking"), str):
        # Generic `thinking='high'` / `'medium'` etc.
        effort = str(model_settings["thinking"])
    resolved_effort = str(effort) if effort is not None else default_effort

    thinking_cfg: dict[str, Any] | None = None
    raw_thinking = model_settings.get("anthropic_thinking")
    if isinstance(raw_thinking, dict):
        ttype = raw_thinking.get("type")
        if ttype == "adaptive":
            thinking_cfg = {"type": "adaptive"}
            if raw_thinking.get("display") in ("summarized", "omitted"):
                thinking_cfg["display"] = raw_thinking["display"]
        elif ttype == "enabled":
            thinking_cfg = {
                "type": "enabled",
                "budget_tokens": int(raw_thinking.get("budget_tokens") or 10000),
            }
            if raw_thinking.get("display") in ("summarized", "omitted"):
                thinking_cfg["display"] = raw_thinking["display"]
        elif ttype in ("disabled", "between_tools"):
            thinking_cfg = {"type": "disabled"}
    elif model_settings.get("thinking") is False:
        thinking_cfg = {"type": "disabled"}
    elif model_settings.get("thinking") is True:
        thinking_cfg = {"type": "adaptive"}

    return resolved_effort, thinking_cfg


class _ClaudeSession:
    """Manages one live `FastMCPToolBridge` + stripped-down `ClaudeSDKClient` session."""

    def __init__(self, *, model_name: str, provider: ClaudeProvider) -> None:
        self._model_name = model_name
        self._provider = provider
        self._bridge: FastMCPToolBridge | None = None
        self._client: ClaudeSDKClient | None = None
        self._has_connected = False
        self._instructions: str | None = None
        self._conversation_id: str | None = None
        self._seen_message_count: int = 0
        self._active_effort: str | None = None
        self._active_thinking: dict[str, Any] | None = None
        self._active_native_tools: tuple[str, ...] = ()
        # Track active native tool calls (`tool_use_id -> native_kind`) across
        # multi-step turns where a native tool and an Ara MCP tool run together.
        self.native_call_ids: dict[str, str] = {}

        # Active Claude turn pump state (alive across multiple Pydantic AI tool steps).
        self._queue: asyncio.Queue[
            StreamEvent | AssistantMessage | UserMessage | ResultMessage | _StepBoundary | Exception
        ] = asyncio.Queue()
        self._pump_task: asyncio.Task[None] | None = None
        self._turn_in_progress: bool = False
        self._needs_reconnect = False

    @property
    def bridge(self) -> FastMCPToolBridge:
        """Lazily construct the FastMCP bridge on first use."""
        if self._bridge is None:
            self._bridge = FastMCPToolBridge(server_name="ara")
        return self._bridge

    def needs_reset(
        self,
        messages: Sequence[ModelMessage],
        instructions: str,
        *,
        effort: str | None,
        thinking: dict[str, Any] | None,
        native_tools: tuple[str, ...],
    ) -> bool:
        """Return True if the session cannot continue incrementally from `messages`."""
        if self._client is None or self._needs_reconnect:
            return True
        conv_id = next((m.conversation_id for m in reversed(messages) if m.conversation_id), None)
        if conv_id != self._conversation_id:
            return True
        # History shrank (compaction / rewind) or system instructions/settings changed.
        if len(messages) < self._seen_message_count:
            return True
        if instructions != self._instructions:
            return True
        if effort != self._active_effort or thinking != self._active_thinking:
            return True
        if native_tools != self._active_native_tools:
            return True
        return False

    async def reset(self) -> None:
        """Tear down the active Claude Code subprocess and FastMCP bridge cleanly."""
        if self._bridge is not None:
            self._bridge.cancel_pending("Session reset.")
        if self._pump_task is not None and not self._pump_task.done():
            self._pump_task.cancel()
            try:
                await self._pump_task
            except (asyncio.CancelledError, Exception):
                pass
        self._pump_task = None
        self._turn_in_progress = False
        self._drain_queue()

        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

        if self._bridge is not None:
            await self._bridge.stop()
        self._instructions = None
        self._conversation_id = None
        self._seen_message_count = 0
        self._needs_reconnect = False

    def _drain_queue(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def ensure_connected(
        self,
        *,
        messages: Sequence[ModelMessage],
        instructions: str,
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> bool:
        """Ensure bridge + stripped-down ClaudeSDKClient are up; return True if newly started."""
        effort, thinking = _resolve_claude_settings(
            model_settings, default_effort=self._provider.effort
        )
        native_tools = _requested_claude_native_tools(model_request_parameters)
        if not self.needs_reset(
            messages,
            instructions,
            effort=effort,
            thinking=thinking,
            native_tools=native_tools,
        ):
            self.bridge.sync_tools(model_request_parameters.function_tools)
            return False

        restart = self._has_connected
        with measure_startup(
            "provider.cold_start", logger,
            attributes={"ara.provider": PROVIDER_NAME, "ara.provider.restart": restart},
            provider=PROVIDER_NAME, restart=restart,
        ) as span:
            await self.reset()
            binary = self._provider.binary
            try:
                self.bridge.sync_tools(model_request_parameters.function_tools)
                with measure_step(span, "bridge_start", attribute="ara.bridge.start_ms"):
                    await self.bridge.start()

                options = ClaudeAgentOptions(
                    model=self._model_name,
                    cli_path=binary.path,
                    # Strip Claude Code down to a pure model + Ara MCP tool caller,
                    # selectively re-enabling only explicitly requested native web tools.
                    tools=list(native_tools),
                    setting_sources=[],
                    skills=[],
                    plugins=[],
                    strict_mcp_config=True,
                    verbatim_prompts=True,
                    system_prompt=instructions or "You are a helpful assistant.",
                    # Allow ONLY Ara's FastMCP tools plus explicitly enabled native tools.
                    permission_mode="bypassPermissions",
                    allowed_tools=[f"{self.bridge.mcp_tool_prefix()}*", *native_tools],
                    mcp_servers={self.bridge.server_name: self.bridge.mcp_http_config},  # type: ignore[dict-item]
                    include_partial_messages=True,
                    session_store=InMemorySessionStore(),
                    env=sdk_env(),
                    effort=effort,  # type: ignore[arg-type]
                    thinking=thinking,  # type: ignore[arg-type]
                )
                self._client = ClaudeSDKClient(options=options)
                with measure_step(span, "sdk_connect"):
                    await self._client.connect()
            except BaseException as exc:
                await self.reset()
                if not isinstance(exc, Exception):
                    raise
                raise UserError(
                    f"Failed to start Claude Code ({binary.path}): {exc}\n"
                    "If not signed in, run `uv run ara login claude` or `/login claude`."
                ) from exc

            self._instructions = instructions
            self._active_effort = effort
            self._active_thinking = thinking
            self._active_native_tools = native_tools
            self._conversation_id = next(
                (m.conversation_id for m in reversed(messages) if m.conversation_id), None
            )
            self._has_connected = True
            return True

    async def start_or_resume_step(
        self,
        *,
        messages: Sequence[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> None:
        """Begin a new prompt OR resume a suspended FastMCP tool call step."""
        instructions = extract_instructions(messages)
        newly_started = await self.ensure_connected(
            messages=messages,
            instructions=instructions,
            model_settings=model_settings,
            model_request_parameters=model_request_parameters,
        )
        self._seen_message_count = len(messages)

        tool_returns = extract_latest_tool_returns(messages)
        if self._turn_in_progress and tool_returns and not newly_started:
            # Resume the suspended FastMCP tool handler(s) inside the active Claude turn.
            if self.bridge.deliver_tool_results(tool_returns):
                return

        # Starting a fresh prompt turn: if a prior turn was abandoned mid-tool-call
        # (e.g. Ctrl+C or UsageLimits), cancel it first before sending the new prompt.
        if self._turn_in_progress:
            await self.reset()
            await self.ensure_connected(
                messages=messages,
                instructions=instructions,
                model_settings=model_settings,
                model_request_parameters=model_request_parameters,
            )
            newly_started = True
            self._seen_message_count = len(messages)

        prompt = (
            serialize_history_seed(messages)
            if newly_started
            else extract_latest_user_prompt(messages)
        )
        attachments = extract_latest_user_attachments(messages)
        self._drain_queue()
        self.native_call_ids.clear()
        assert self._client is not None
        self.bridge.begin_turn()
        self._turn_in_progress = True
        try:
            if attachments:
                blocks: list[dict[str, Any]] = []
                if prompt.strip():
                    blocks.append({"type": "text", "text": prompt})
                for att in attachments:
                    if att.media_type in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                        blocks.append(
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": att.media_type,
                                    "data": att.base64,
                                },
                            }
                        )
                    elif att.media_type == "application/pdf":
                        blocks.append(
                            {
                                "type": "document",
                                "source": {
                                    "type": "base64",
                                    "media_type": att.media_type,
                                    "data": att.base64,
                                },
                            }
                        )
                if blocks:
                    async def _multimodal_stream() -> AsyncIterator[dict[str, Any]]:
                        yield {
                            "type": "user",
                            "message": {"role": "user", "content": blocks},
                            "parent_tool_use_id": None,
                        }

                    await self._client.query(_multimodal_stream())
                else:
                    await self._client.query(prompt)
            else:
                await self._client.query(prompt)
        except BaseException:
            await self.reset()
            raise
        self._pump_task = asyncio.create_task(self._pump_response())

    async def _pump_response(self) -> None:
        """Background task reading `ClaudeSDKClient.receive_response()` into `self._queue`."""
        assert self._client is not None
        mcp_prefix = self.bridge.mcp_tool_prefix()
        try:
            async for message in self._client.receive_response():
                if isinstance(message, StreamEvent):
                    await self._queue.put(message)
                elif isinstance(message, AssistantMessage):
                    tool_calls = [
                        block for block in message.content
                        if isinstance(block, ToolUseBlock) and block.name.startswith(mcp_prefix)
                    ]
                    for call in tool_calls:
                        self.bridge.expect_call(call.id, self.bridge.strip_prefix(call.name), call.input)
                    await self._queue.put(message)
                    # Native tools execute inside Claude Code and keep the step open.
                    if tool_calls:
                        await self._queue.put(
                            _StepBoundary(turn_complete=False, finish_reason="tool_call")
                        )
                elif isinstance(message, UserMessage):
                    if isinstance(message.content, list) and any(
                        isinstance(b, ToolResultBlock) for b in message.content
                    ):
                        await self._queue.put(message)
                elif isinstance(message, ResultMessage):
                    await self._queue.put(message)
                    self._turn_in_progress = False
                    error = (
                        "; ".join(message.errors)
                        if message.is_error and message.errors
                        else (message.result if message.is_error else None)
                    )
                    if message.is_error:
                        self.bridge.cancel_pending("Claude prompt failed.")
                        self._needs_reconnect = True
                    else:
                        self._needs_reconnect = not self.bridge.finish_turn()
                    await self._queue.put(
                        _StepBoundary(
                            turn_complete=True,
                            finish_reason="error" if message.is_error else "stop",
                            error=error,
                        )
                    )
                    return
            raise RuntimeError("Claude response ended before a result message.")
        except asyncio.CancelledError:
            self._turn_in_progress = False
            self._needs_reconnect = True
            self.bridge.cancel_pending("Claude prompt cancelled.")
            raise
        except Exception as exc:
            self._turn_in_progress = False
            self._needs_reconnect = True
            self.bridge.cancel_pending("Claude prompt failed.")
            await self._queue.put(exc)

    async def next_event(
        self,
    ) -> StreamEvent | AssistantMessage | UserMessage | ResultMessage | _StepBoundary | Exception:
        return await self._queue.get()


@dataclass
class _ClaudeStreamedResponse(StreamedResponse):
    """Streams Anthropic SSE events from `ClaudeSDKClient` into Pydantic AI parts."""

    _model_name: str
    _provider_name: str
    _provider_url: str
    _session: _ClaudeSession
    _timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def provider_url(self) -> str:
        return self._provider_url

    @property
    def timestamp(self) -> datetime:
        return self._timestamp

    _step_complete: bool = field(default=False, init=False)

    async def _get_event_iterator(self) -> AsyncIterator[ModelResponseStreamEvent]:
        saw_stream_deltas = False
        step_idx = 0
        native_block_indices: set[tuple[int, int]] = set()
        native_call_ids = self._session.native_call_ids
        bridge = self._session.bridge

        while True:
            item = await self._session.next_event()

            if isinstance(item, Exception):
                raise ModelAPIError(model_name=self._model_name, message=str(item)) from item

            if isinstance(item, _StepBoundary):
                if item.error:
                    raise ModelAPIError(model_name=self._model_name, message=item.error)
                self._step_complete = True
                self.finish_reason = item.finish_reason  # type: ignore[assignment]
                return

            if isinstance(item, StreamEvent):
                ev = item.event
                ev_type = ev.get("type")

                if ev_type == "message_start":
                    step_idx += 1
                    msg_obj = ev.get("message") or {}
                    if isinstance(msg_obj, dict):
                        if msg_id := msg_obj.get("id"):
                            self.provider_response_id = str(msg_id)
                        self._usage += _usage_from_dict(msg_obj.get("usage"))

                elif ev_type == "content_block_start":
                    index = ev.get("index", 0)
                    part_key = (step_idx, index)
                    block = ev.get("content_block") or {}
                    btype = block.get("type")
                    if btype == "tool_use":
                        raw_name = str(block.get("name") or "")
                        if raw_name in _CLAUDE_TOOL_TO_NATIVE_KIND:
                            # Native tool (`WebSearch`/`WebFetch`): emit as `NativeToolCallPart`
                            # once the complete `ToolUseBlock` arrives on `AssistantMessage`.
                            native_block_indices.add(part_key)
                            continue
                        saw_stream_deltas = True
                        tool_name = bridge.strip_prefix(raw_name)
                        call_id = block.get("id")
                        for event in self._parts_manager.handle_tool_call_delta_events(
                            vendor_part_id=part_key,
                            tool_name=tool_name,
                            args=None,
                            tool_call_id=str(call_id) if call_id else None,
                        ):
                            yield event
                    elif btype == "text" and block.get("text"):
                        saw_stream_deltas = True
                        for event in self._parts_manager.handle_text_delta(
                            vendor_part_id=part_key, content=str(block["text"])
                        ):
                            yield event
                    elif btype == "thinking" and block.get("thinking"):
                        saw_stream_deltas = True
                        for event in self._parts_manager.handle_thinking_delta(
                            vendor_part_id=part_key, content=str(block["thinking"])
                        ):
                            yield event

                elif ev_type == "content_block_delta":
                    index = ev.get("index", 0)
                    part_key = (step_idx, index)
                    delta = ev.get("delta") or {}
                    dtype = delta.get("type")
                    if dtype == "text_delta" and delta.get("text"):
                        saw_stream_deltas = True
                        for event in self._parts_manager.handle_text_delta(
                            vendor_part_id=part_key, content=str(delta["text"])
                        ):
                            yield event
                    elif dtype == "thinking_delta" and delta.get("thinking"):
                        saw_stream_deltas = True
                        for event in self._parts_manager.handle_thinking_delta(
                            vendor_part_id=part_key, content=str(delta["thinking"])
                        ):
                            yield event
                    elif dtype == "signature_delta" and delta.get("signature"):
                        saw_stream_deltas = True
                        for event in self._parts_manager.handle_thinking_delta(
                            vendor_part_id=part_key, signature=str(delta["signature"])
                        ):
                            yield event
                    elif dtype == "input_json_delta" and delta.get("partial_json"):
                        if part_key in native_block_indices:
                            continue
                        saw_stream_deltas = True
                        for event in self._parts_manager.handle_tool_call_delta_events(
                            vendor_part_id=part_key,
                            args=str(delta["partial_json"]),
                        ):
                            yield event

                elif ev_type == "message_delta":
                    self._usage += _usage_from_dict(ev.get("usage"))

            elif isinstance(item, AssistantMessage):
                if item.message_id:
                    self.provider_response_id = item.message_id
                # Always emit native web tool calls (`WebSearch`/`WebFetch`) as
                # `NativeToolCallPart` with their complete parsed input dict.
                for block in item.content:
                    if isinstance(block, ToolUseBlock) and block.name in _CLAUDE_TOOL_TO_NATIVE_KIND:
                        native_kind = _CLAUDE_TOOL_TO_NATIVE_KIND[block.name]
                        native_call_ids[block.id] = native_kind
                        yield self._parts_manager.handle_part(
                            vendor_part_id=f"native-call:{block.id}",
                            part=NativeToolCallPart(
                                tool_name=native_kind,
                                args=block.input,
                                tool_call_id=block.id,
                                provider_name=self._provider_name,
                            ),
                        )
                # Fallback when `StreamEvent` partial deltas were not emitted:
                if not saw_stream_deltas:
                    for idx, block in enumerate(item.content):
                        part_key = (step_idx, idx)
                        if isinstance(block, ThinkingBlock):
                            for event in self._parts_manager.handle_thinking_delta(
                                vendor_part_id=part_key,
                                content=block.thinking,
                                signature=block.signature,
                            ):
                                yield event
                        elif isinstance(block, TextBlock):
                            for event in self._parts_manager.handle_text_delta(
                                vendor_part_id=part_key, content=block.text
                            ):
                                yield event
                        elif (
                            isinstance(block, ToolUseBlock)
                            and block.name not in _CLAUDE_TOOL_TO_NATIVE_KIND
                        ):
                            tool_name = bridge.strip_prefix(block.name)
                            for event in self._parts_manager.handle_tool_call_delta_events(
                                vendor_part_id=part_key,
                                tool_name=tool_name,
                                args=json.dumps(block.input, ensure_ascii=False),
                                tool_call_id=block.id,
                            ):
                                yield event

            elif isinstance(item, UserMessage):
                if isinstance(item.content, list):
                    for block in item.content:
                        if (
                            isinstance(block, ToolResultBlock)
                            and block.tool_use_id in native_call_ids
                        ):
                            native_kind = native_call_ids[block.tool_use_id]
                            yield self._parts_manager.handle_part(
                                vendor_part_id=f"native-ret:{block.tool_use_id}",
                                part=NativeToolReturnPart(
                                    tool_name=native_kind,
                                    content=block.content if block.content is not None else "",
                                    tool_call_id=block.tool_use_id,
                                    outcome="failed" if block.is_error else "success",
                                    provider_name=self._provider_name,
                                ),
                            )

            elif isinstance(item, ResultMessage):
                # Record final usage if we didn't receive streaming usage events.
                if self._usage.total_tokens == 0 and item.usage:
                    self._usage += _usage_from_dict(item.usage)


class ClaudeModel(Model):
    """Pydantic AI `Model` backed by a stripped-down Claude Code session (`claude:<model>`)."""

    @classmethod
    def supported_native_tools(cls) -> frozenset[type[AbstractNativeTool]]:
        # Live-probed via `ClaudeAgentOptions(tools=['WebSearch', 'WebFetch'])`:
        # both execute natively inside Claude Code while workspace tools stay stripped.
        return frozenset({WebSearchTool, WebFetchTool})

    def __init__(
        self,
        model_name: str,
        *,
        provider: Literal["claude"] | ClaudeProvider = "claude",
        profile: ModelProfileSpec | None = None,
        settings: ModelSettings | None = None,
    ) -> None:
        self._model_name = model_name
        self._provider = ClaudeProvider() if provider == "claude" else provider
        super().__init__(
            settings=settings,
            profile=profile or self._provider.model_profile(model_name),
        )
        self._session = _ClaudeSession(model_name=model_name, provider=self._provider)

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def system(self) -> str:
        # Distinct from `anthropic` so reporting/metrics separate subscription from API usage.
        return self._provider.name

    @property
    def base_url(self) -> str | None:
        return self._provider.base_url

    async def __aexit__(self, *_: object) -> None:
        await self._session.reset()

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        async with self.request_stream(
            messages, model_settings, model_request_parameters
        ) as stream:
            async for _ in stream:
                pass
            return stream.get()

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        model_settings, model_request_parameters = self.prepare_request(
            model_settings, model_request_parameters
        )
        await self._session.start_or_resume_step(
            messages=messages,
            model_settings=model_settings,
            model_request_parameters=model_request_parameters,
        )
        response = _ClaudeStreamedResponse(
            model_request_parameters=model_request_parameters,
            _model_name=self._model_name,
            _provider_name=self._provider.name,
            _provider_url=self._provider.base_url,
            _session=self._session,
        )
        response.canonical_system = self._provider.canonical_system
        completed = False
        try:
            yield response
            completed = response._step_complete
        finally:
            if not completed:
                await self._session.reset()
