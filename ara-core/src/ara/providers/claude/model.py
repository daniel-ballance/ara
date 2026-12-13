"""Pydantic AI `Model` driving stripped-down Claude Code via Claude Agent SDK + FastMCP.

How the queue-suspended FastMCP bridge works:
1. On the first turn, `ClaudeModel` starts an in-process `FastMCPToolBridge`
   exposing Ara's active tool definitions (`declared_function_tools + output_tools`)
   and connects a `ClaudeSDKClient` with Claude Code stripped down (`tools=[]`,
   `setting_sources=[]`, `skills=[]`, `plugins=[]`, `strict_mcp_config=True`,
   `verbatim_prompts=True`, `system_prompt=<ara instructions>`).
2. `ClaudeSDKClient` streams `StreamEvent` deltas (`thinking_delta`, `text_delta`,
   `input_json_delta`) directly into Pydantic AI's `StreamedResponse`, so Ara
   renders live output and `CodeMode(eager=True, speculate='declared')` runs
   concurrently while Claude writes code.
3. When Claude emits `ToolUseBlock`(s) for `mcp__ara__*`, `ClaudeModel` ends the
   current Pydantic AI step and returns `ToolCallPart`(s) while Claude Code's
   MCP HTTP call suspends inside `FastMCPToolBridge`.
4. Pydantic AI executes the tool (through `CodeMode`, `FileSystem`, `Shell`,
   `ToolOutputLimits`, `DetectLoops`, etc.) and invokes `ClaudeModel` again with
   the `ToolReturnPart`(s).
5. `ClaudeModel` delivers those tool results to the suspended FastMCP handler(s),
   resuming Claude Code inside its live session and prompt cache.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

# PEP 810 (Python 3.15): defer heavy `claude_agent_sdk` imports until a Claude
# session or model catalog query actually runs.
lazy from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import ModelResponseStreamEvent
from pydantic_ai.models import ModelRequestParameters, StreamedResponse
from pydantic_ai.native_tools import AbstractNativeTool, WebFetchTool, WebSearchTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.settings import ModelSettings

from ara.providers._bridged_model import BridgedAgentModel
from ara.providers.claude.auth import sdk_env
from ara.providers.claude.events import (
    ClaudeUsageTracker,
    StepBoundary,
    StreamCancelled,
    emit_assistant_fallback_parts,
    emit_content_block_delta,
    emit_content_block_start,
    emit_native_tool_returns,
    usage_from_dict,
)
from ara.providers.claude.provider import ClaudeProvider
from ara.providers.claude.session import ClaudeSession

# Suggested Claude model slugs shown in Ara `/model` and as offline fallback.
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


async def discover_models(
    provider: ClaudeProvider | None = None,
    *,
    timeout: float = 20.0,
) -> list[str]:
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
        extra_args={"no-session-persistence": None},
        env=sdk_env(),
    )
    client = ClaudeSDKClient(options=options)
    try:
        async with asyncio.timeout(timeout):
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


@dataclass
class _ClaudeStreamedResponse(StreamedResponse):
    """Streams Anthropic SSE events from `ClaudeSDKClient` into Pydantic AI parts."""

    _model_name: str
    _provider_name: str
    _provider_url: str
    _session: ClaudeSession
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

    async def close_stream(self) -> None:
        await self._session.cancel_stream()

    async def _get_event_iterator(self) -> AsyncIterator[ModelResponseStreamEvent]:
        saw_stream_deltas = False
        step_idx = 0
        native_block_indices: set[tuple[int, int]] = set()
        usage_tracker = ClaudeUsageTracker()
        native_call_ids = self._session.native_call_ids
        strip_prefix = self._session.bridge.strip_prefix

        while True:
            item = await self._session.next_event()

            if isinstance(item, StreamCancelled):
                return

            if isinstance(item, Exception):
                raise ModelAPIError(model_name=self._model_name, message=str(item)) from item

            if isinstance(item, StepBoundary):
                if self.cancelled:
                    return
                if item.error:
                    if item.api_error_status is not None:
                        raise ModelHTTPError(
                            status_code=item.api_error_status,
                            model_name=self._model_name,
                            body=item.error,
                        )
                    raise ModelAPIError(model_name=self._model_name, message=item.error)
                self._step_complete = True
                self.finish_reason = item.finish_reason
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
                        self._usage = usage_tracker.update(step_idx, msg_obj.get("usage"))
                elif ev_type == "content_block_start":
                    emitted, events = emit_content_block_start(
                        parts_manager=self._parts_manager,
                        strip_prefix=strip_prefix,
                        step_idx=step_idx,
                        ev=ev,
                        native_block_indices=native_block_indices,
                    )
                    saw_stream_deltas = saw_stream_deltas or emitted
                    for event in events:
                        yield event
                elif ev_type == "content_block_delta":
                    emitted, events = emit_content_block_delta(
                        parts_manager=self._parts_manager,
                        step_idx=step_idx,
                        ev=ev,
                        native_block_indices=native_block_indices,
                    )
                    saw_stream_deltas = saw_stream_deltas or emitted
                    for event in events:
                        yield event
                elif ev_type == "message_delta":
                    self._usage = usage_tracker.update(step_idx, ev.get("usage"))

            elif isinstance(item, AssistantMessage):
                if item.message_id:
                    self.provider_response_id = item.message_id
                for event in emit_assistant_fallback_parts(
                    parts_manager=self._parts_manager,
                    strip_prefix=strip_prefix,
                    provider_name=self._provider_name,
                    step_idx=step_idx,
                    content=item.content,
                    saw_stream_deltas=saw_stream_deltas,
                    native_call_ids=native_call_ids,
                    thinking_cls=ThinkingBlock,
                    text_cls=TextBlock,
                    tool_use_cls=ToolUseBlock,
                ):
                    yield event

            elif isinstance(item, UserMessage):
                for event in emit_native_tool_returns(
                    parts_manager=self._parts_manager,
                    provider_name=self._provider_name,
                    content=item.content,
                    native_call_ids=native_call_ids,
                    tool_result_cls=ToolResultBlock,
                ):
                    yield event

            elif isinstance(item, ResultMessage) and not usage_tracker.has_data and item.usage:
                # Record final usage if streaming SSE usage events were absent.
                self._usage = usage_from_dict(item.usage)


class ClaudeModel(BridgedAgentModel):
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
        resolved_provider = ClaudeProvider() if provider == "claude" else provider
        super().__init__(
            model_name,
            provider=resolved_provider,
            session=None,
            profile=profile,
            settings=settings,
        )
        self._session = ClaudeSession(
            model_name=model_name,
            provider=resolved_provider,
            profile=self.profile,
        )

    def _build_streamed_response(
        self, model_request_parameters: ModelRequestParameters
    ) -> StreamedResponse:
        return _ClaudeStreamedResponse(
            model_request_parameters=model_request_parameters,
            _model_name=self._model_name,
            _provider_name=self._provider.name,
            _provider_url=self._provider.base_url,
            _session=self._session,
        )
