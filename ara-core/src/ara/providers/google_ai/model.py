"""Pydantic AI `Model` driving Google Antigravity (`agy acp`) via ACP + FastMCP.

Mirrors the exact queue-suspended FastMCP bridge architecture used by `ClaudeModel`:
1. Starts an in-process `FastMCPToolBridge` exposing Ara's tools (e.g. `run_code`)
   over an ephemeral localhost Streamable HTTP endpoint guarded by a random Bearer token.
2. Spawns `agy acp --stdio --include-default-customizations=false` with minimal
   `ClientCapabilities()` (no `fs`/`terminal`) and overrides `system_prompt` with
   Ara's instructions.
3. Passes the FastMCP HTTP server in `session/new` (`mcp_servers`) and selects
   the requested Gemini/Antigravity model via `set_config_option`.
4. Streams `AgentThoughtChunk` and `AgentMessageChunk` notifications live into
   Pydantic AI's `StreamedResponse`.
5. In `request_permission`, approves ONLY tool calls targeting Ara's MCP tools
   and denies any non-MCP built-in Antigravity tool.
6. When Antigravity invokes an Ara MCP tool, emits `ToolCallPart` to Pydantic AI
   while `FastMCPToolBridge` suspends the HTTP call; when Pydantic AI executes
   `run_code` and returns the `ToolReturnPart`, the bridge resumes Antigravity
   inside its live ACP session.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import acp
from acp import Client, schema
from pydantic_ai.exceptions import ModelAPIError, UserError
from pydantic_ai.messages import ModelMessage, ModelResponseStreamEvent, NativeToolCallPart, NativeToolReturnPart
from pydantic_ai.models import ModelRequestParameters, StreamedResponse
from pydantic_ai.native_tools import AbstractNativeTool, WebSearchTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext

from ara.providers._bridged_model import BridgedAgentModel
from ara.providers.google_ai.acp_config import acp_command_args, extract_model_options
from ara.providers.google_ai.auth import subprocess_env
from ara.providers.google_ai.events import (
    NativeToolCallEvent,
    NativeToolReturnEvent,
    StepBoundary,
    TextChunkEvent,
    ThoughtChunkEvent,
    ToolCallEvent,
    UsageEvent,
)
from ara.providers.google_ai.provider import GoogleAIProvider
from ara.providers.google_ai.session import AntigravityACPSession

# Suggested Antigravity / Gemini model slugs shown as offline fallback.
DEFAULT_MODELS: tuple[str, ...] = (
    "gemini-4-neon",
    "gemini-3.1-pro",
    "gemini-3-flash-preview",
    "gemini-2.5-pro",
    "gemini-2.5-flash",
)


@dataclass
class _GoogleAIStreamedResponse(StreamedResponse):
    """Streams ACP `session_update` notifications into Pydantic AI response parts."""

    _model_name: str
    _provider_name: str
    _provider_url: str
    _session: AntigravityACPSession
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
        segment = 0
        while True:
            item = await self._session.next_event()

            if isinstance(item, Exception):
                raise ModelAPIError(model_name=self._model_name, message=str(item)) from item

            if isinstance(item, StepBoundary):
                if item.error:
                    raise ModelAPIError(model_name=self._model_name, message=item.error)
                self._step_complete = True
                self.finish_reason = item.finish_reason  # type: ignore[assignment]
                return

            if isinstance(item, ThoughtChunkEvent):
                for event in self._parts_manager.handle_thinking_delta(
                    vendor_part_id=("thought", segment), content=item.text
                ):
                    yield event
            elif isinstance(item, TextChunkEvent):
                for event in self._parts_manager.handle_text_delta(
                    vendor_part_id=("text", segment), content=item.text
                ):
                    yield event
            elif isinstance(item, NativeToolCallEvent):
                segment += 1
                yield self._parts_manager.handle_part(
                    vendor_part_id=f"native-call:{item.tool_call_id}",
                    part=NativeToolCallPart(
                        tool_name=item.tool_name,
                        args=item.args,
                        tool_call_id=item.tool_call_id,
                        provider_name=self._provider_name,
                    ),
                )
            elif isinstance(item, NativeToolReturnEvent):
                segment += 1
                yield self._parts_manager.handle_part(
                    vendor_part_id=f"native-ret:{item.tool_call_id}",
                    part=NativeToolReturnPart(
                        tool_name=item.tool_name,
                        content=item.content,
                        tool_call_id=item.tool_call_id,
                        outcome="failed" if item.failed else "success",
                        provider_name=self._provider_name,
                    ),
                )
            elif isinstance(item, ToolCallEvent):
                for event in self._parts_manager.handle_tool_call_delta_events(
                    vendor_part_id=item.tool_call_id,
                    tool_name=item.tool_name,
                    args=json.dumps(item.args, ensure_ascii=False),
                    tool_call_id=item.tool_call_id,
                ):
                    yield event
            elif isinstance(item, UsageEvent):
                self._usage += item.usage


class GoogleAIModel(BridgedAgentModel):
    """Pydantic AI `Model` backed by Google Antigravity over ACP (`google-ai:<model>`)."""

    @classmethod
    def supported_native_tools(cls) -> frozenset[type[AbstractNativeTool]]:
        # Live-probed against `agy acp`: Antigravity's built-in `search_web`
        # runs natively while all file/shell/browser built-ins remain denied.
        return frozenset({WebSearchTool})

    def __init__(
        self,
        model_name: str,
        *,
        provider: Literal["google-ai"] | GoogleAIProvider = "google-ai",
        profile: ModelProfileSpec | None = None,
        settings: ModelSettings | None = None,
    ) -> None:
        resolved_provider = GoogleAIProvider() if provider == "google-ai" else provider
        super().__init__(
            model_name,
            provider=resolved_provider,
            session=AntigravityACPSession(model_name=model_name, provider=resolved_provider),
            profile=profile,
            settings=settings,
        )
        self._step_lock = asyncio.Lock()
        self._prompt_owner: asyncio.Task[Any] | None = None
        self._prompt_run_id: str | None = None

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        owner = asyncio.current_task()
        run_id = run_context.run_id if run_context is not None else (messages[-1].run_id if messages else None)
        async with self._step_lock:
            # A stream can yield a tool call while ACP is still waiting for its return.
            previous = self._prompt_owner
            same_run = run_id is not None and run_id == self._prompt_run_id
            if (
                self._session.prompt_pending and previous is not None and previous is not owner
                and not previous.done() and not same_run
            ):
                raise UserError("Google Antigravity is waiting for tools from another run.")
            try:
                async with super().request_stream(messages, model_settings, model_request_parameters, run_context) as stream:
                    yield stream
            finally:
                self._prompt_owner = owner if self._session.prompt_pending else None
                self._prompt_run_id = run_id if self._session.prompt_pending else None

    async def __aexit__(self, *exc: object) -> None:
        async with self._step_lock:
            try:
                await super().__aexit__(*exc)
            finally:
                self._prompt_owner = None
                self._prompt_run_id = None

    def _build_streamed_response(
        self, model_request_parameters: ModelRequestParameters
    ) -> StreamedResponse:
        return _GoogleAIStreamedResponse(
            model_request_parameters=model_request_parameters,
            _model_name=self._model_name,
            _provider_name=self._provider.name,
            _provider_url=self._provider.base_url,
            _session=self._session,
        )


async def discover_models(provider: GoogleAIProvider | None = None) -> list[str]:
    """Discover available Antigravity models from `agy acp` `session/new` `config_options`.

    Falls back to `DEFAULT_MODELS` when `agy` isn't signed in or doesn't expose
    a model selector option.
    """
    prov = provider or GoogleAIProvider()
    try:
        binary = prov.binary
        async with acp.spawn_agent_process(
            Client(),
            str(binary.path),
            *acp_command_args(prov),
            env=subprocess_env(),
            cwd=str(Path.cwd()),
        ) as (conn, _proc):
            await conn.initialize(
                protocol_version=acp.PROTOCOL_VERSION,
                client_capabilities=schema.ClientCapabilities(),
                client_info=schema.Implementation(name="ara", version="0.1.0"),
            )
            session_resp = await conn.new_session(cwd=str(Path.cwd()), mcp_servers=[])
            _, models = extract_model_options(session_resp.config_options)
            return models or list(DEFAULT_MODELS)
    except Exception:
        return list(DEFAULT_MODELS)
