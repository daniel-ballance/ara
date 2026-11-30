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
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import acp
from acp import Client, schema

from pydantic_ai.exceptions import ModelAPIError, UserError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelResponseStreamEvent,
    NativeToolCallPart,
    NativeToolReturnPart,
    RetryPromptPart,
    SystemPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.native_tools import AbstractNativeTool, WebSearchTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RequestUsage

from ara.providers._mcp_bridge import (
    FastMCPToolBridge,
    ToolResultPayload,
    serialize_tool_return,
)
from ara.providers.google_ai.auth import PROVIDER_NAME, subprocess_env
from ara.providers.google_ai.provider import GoogleAIProvider

# Suggested Antigravity / Gemini model slugs shown as offline fallback.
DEFAULT_MODELS: tuple[str, ...] = (
    "gemini-4-neon",
    "gemini-3.1-pro",
    "gemini-3-flash-preview",
    "gemini-2.5-pro",
    "gemini-2.5-flash",
)


@dataclass(frozen=True)
class _TextChunkEvent:
    text: str


@dataclass(frozen=True)
class _ThoughtChunkEvent:
    text: str


@dataclass(frozen=True)
class _ToolCallEvent:
    tool_call_id: str
    tool_name: str
    args: dict[str, Any]


# Antigravity built-in web search tool names translated to Pydantic AI's `WebSearchTool`.
_AGY_WEB_SEARCH_TOOL_NAMES: frozenset[str] = frozenset({"search_web", "web_search"})


@dataclass(frozen=True)
class _NativeToolCallEvent:
    tool_call_id: str
    tool_name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class _NativeToolReturnEvent:
    tool_call_id: str
    tool_name: str
    content: Any
    failed: bool = False


@dataclass(frozen=True)
class _UsageEvent:
    usage: RequestUsage


@dataclass(frozen=True)
class _StepBoundary:
    turn_complete: bool
    finish_reason: Literal["stop", "tool_call", "length", "error"] = "stop"
    error: str | None = None


_QueueItem = (
    _TextChunkEvent
    | _ThoughtChunkEvent
    | _ToolCallEvent
    | _NativeToolCallEvent
    | _NativeToolReturnEvent
    | _UsageEvent
    | _StepBoundary
    | Exception
)


def _extract_instructions(messages: Sequence[ModelMessage]) -> str:
    chunks: list[str] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            if msg.instructions:
                chunks.append(msg.instructions)
            for part in msg.parts:
                if isinstance(part, SystemPromptPart) and part.content:
                    chunks.append(part.content)
    deduped: list[str] = []
    for chunk in chunks:
        if not deduped or deduped[-1] != chunk:
            deduped.append(chunk)
    return "\n\n".join(deduped)


def _format_user_part(part: UserPromptPart) -> str:
    content = part.content
    if isinstance(content, str):
        return content
    return "\n".join(
        item if isinstance(item, str) else f"[{type(item).__name__}]" for item in content
    )


def _extract_latest_tool_returns(messages: Sequence[ModelMessage]) -> list[ToolResultPayload]:
    if not messages or not isinstance(messages[-1], ModelRequest):
        return []
    payloads: list[ToolResultPayload] = []
    for part in messages[-1].parts:
        if isinstance(part, (ToolReturnPart, RetryPromptPart)) and part.tool_name:
            payloads.append(serialize_tool_return(part))
    return payloads


def _extract_latest_user_prompt(messages: Sequence[ModelMessage]) -> str:
    if not messages or not isinstance(messages[-1], ModelRequest):
        return ""
    texts: list[str] = []
    for part in messages[-1].parts:
        if isinstance(part, UserPromptPart):
            texts.append(_format_user_part(part))
        elif isinstance(part, RetryPromptPart):
            texts.append(part.model_response())
    return "\n\n".join(t for t in texts if t)


def _serialize_history_seed(messages: Sequence[ModelMessage]) -> str:
    if len(messages) <= 1:
        return _extract_latest_user_prompt(messages)

    lines: list[str] = ["<conversation_history>"]
    for msg in messages[:-1]:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart):
                    lines.append(f"User: {_format_user_part(part)}")
                elif isinstance(part, (ToolReturnPart, RetryPromptPart)):
                    payload = serialize_tool_return(part)
                    lines.append(f"ToolResult({payload.tool_name}): {payload.content}")
        elif isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, TextPart) and part.content:
                    lines.append(f"Assistant: {part.content}")
                elif isinstance(part, ToolCallPart):
                    lines.append(f"ToolCall({part.tool_name}): {part.args_as_json_str()}")
    lines.append("</conversation_history>")

    latest = _extract_latest_user_prompt(messages)
    if latest:
        lines.append("")
        lines.append(latest)
    return "\n".join(lines)


def _match_ara_tool_name(
    raw_name: str | None, *, server_name: str, registered: set[str]
) -> str | None:
    """Normalize MCP tool names across ACP prefixes (`mcp__ara__x`, `mcp_ara_x`, `ara__x`, `ara:x`, `ara/x`, `x`)."""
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


def _extract_model_options(config_options: Sequence[Any] | None) -> tuple[str | None, list[str]]:
    """Inspect `NewSessionResponse.config_options` for the model selector ID and model slugs."""
    if not config_options:
        return None, []
    for opt in config_options:
        opt_id = getattr(opt, "id", None) or getattr(opt, "config_id", None)
        category = getattr(opt, "category", None)
        if opt_id == "model" or category == "model":
            values: list[str] = []
            raw_opts = getattr(opt, "options", None) or []
            for item in raw_opts:
                # Handle both flat `SessionConfigSelectOption` and grouped options.
                sub_items = getattr(item, "options", None)
                if sub_items is not None:
                    for sub in sub_items:
                        val = getattr(sub, "value", None)
                        if isinstance(val, str) and val:
                            values.append(val)
                else:
                    val = getattr(item, "value", None)
                    if isinstance(val, str) and val:
                        values.append(val)
            return str(opt_id), list(dict.fromkeys(values))
    return None, []


def _usage_from_acp(usage: Any | None) -> RequestUsage:
    if usage is None:
        return RequestUsage()
    return RequestUsage(
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        cache_read_tokens=int(getattr(usage, "cached_read_tokens", 0) or 0),
        cache_write_tokens=int(getattr(usage, "cached_write_tokens", 0) or 0),
    )


class _AraACPClient(Client):
    """ACP `Client` translating Antigravity `session_update` & `request_permission` to Ara."""

    def __init__(self, *, session: _AntigravityACPSession) -> None:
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
        del session_id, kwargs
        if isinstance(update, schema.AgentThoughtChunk):
            text = getattr(update.content, "text", None)
            if isinstance(text, str) and text:
                await self._session.enqueue(_ThoughtChunkEvent(text=text))
            return

        if isinstance(update, schema.AgentMessageChunk):
            text = getattr(update.content, "text", None)
            if isinstance(text, str) and text:
                await self._session.enqueue(_TextChunkEvent(text=text))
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
                if self._is_allowed_native_web_search(update.name):
                    raw_input = update.raw_input
                    args = (
                        raw_input
                        if isinstance(raw_input, dict)
                        else ({"query": raw_input} if raw_input is not None else {})
                    )
                    if call_id not in self._emitted_native_calls:
                        self._emitted_native_calls.add(call_id)
                        await self._session.enqueue(
                            _NativeToolCallEvent(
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
                            _NativeToolReturnEvent(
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
            # Antigravity injects a synthetic `toolSummary` field into MCP tool calls
            # for its own UI; strip it when the Ara tool schema doesn't declare it.
            allowed_props = self._session.registered_tool_properties.get(ara_tool)
            if (
                isinstance(args, dict)
                and "toolSummary" in args
                and (allowed_props is None or "toolSummary" not in allowed_props)
            ):
                args.pop("toolSummary", None)
            self._emitted_tool_calls.add(call_id)
            await self._session.enqueue(
                _ToolCallEvent(tool_call_id=call_id, tool_name=ara_tool, args=args)
            )
            await self._session.enqueue(
                _StepBoundary(turn_complete=False, finish_reason="tool_call")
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
        if ara_tool is not None or self._is_allowed_native_web_search(
            getattr(tool_call, "name", None)
        ):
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


def _acp_command_args(provider: GoogleAIProvider) -> list[str]:
    args = ["acp", "--stdio", "--include-default-customizations=false"]
    if provider.disable_telemetry:
        args.append("--disable-telemetry")
    return args


class _AntigravityACPSession:
    """Manages one live `FastMCPToolBridge` + `agy acp` subprocess connection."""

    def __init__(self, *, model_name: str, provider: GoogleAIProvider) -> None:
        self._model_name = model_name
        self._provider = provider
        self.bridge = FastMCPToolBridge(server_name="ara")
        self.registered_tool_names: set[str] = set()
        self.registered_tool_properties: dict[str, set[str]] = {}
        self.allow_native_web_search: bool = False

        self._stack: AsyncExitStack | None = None
        self._conn: Any = None
        self._acp_session_id: str | None = None
        self._thinking_config_id: str | None = None
        self._client: _AraACPClient | None = None
        self._instructions: str | None = None
        self._conversation_id: str | None = None
        self._seen_message_count: int = 0

        self._queue: asyncio.Queue[_QueueItem] = asyncio.Queue()
        self._prompt_task: asyncio.Task[None] | None = None
        self._turn_in_progress: bool = False

    async def enqueue(self, item: _QueueItem) -> None:
        await self._queue.put(item)

    def needs_reset(self, messages: Sequence[ModelMessage], instructions: str) -> bool:
        if self._conn is None or self._acp_session_id is None:
            return True
        conv_id = next(
            (m.conversation_id for m in reversed(messages) if m.conversation_id), None
        )
        if conv_id != self._conversation_id:
            return True
        if len(messages) < self._seen_message_count:
            return True
        if instructions != self._instructions:
            return True
        return False

    def _drain_queue(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def reset(self) -> None:
        self.bridge.cancel_pending("Session reset.")
        if self._prompt_task is not None and not self._prompt_task.done():
            self._prompt_task.cancel()
            try:
                await self._prompt_task
            except (asyncio.CancelledError, Exception):
                pass
        self._prompt_task = None
        self._turn_in_progress = False
        self._drain_queue()

        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:
                pass
            self._stack = None
        self._conn = None
        self._acp_session_id = None
        self._client = None

        await self.bridge.stop()
        self._instructions = None
        self._conversation_id = None
        self._seen_message_count = 0

    async def _apply_model_settings(self, model_settings: ModelSettings | None) -> None:
        """Forward supported per-turn `ModelSettings` (e.g. `thinking`) via ACP config options."""
        if not model_settings or self._conn is None or self._acp_session_id is None:
            return
        thinking = model_settings.get("thinking")
        if thinking is None or self._thinking_config_id is None:
            return
        value: str | bool = thinking if isinstance(thinking, (str, bool)) else bool(thinking)
        try:
            await self._conn.set_config_option(
                config_id=self._thinking_config_id,
                session_id=self._acp_session_id,
                value=value,
            )
        except Exception:
            pass

    async def ensure_connected(
        self,
        *,
        messages: Sequence[ModelMessage],
        instructions: str,
        model_request_parameters: ModelRequestParameters,
    ) -> bool:
        self.registered_tool_names = {td.name for td in model_request_parameters.function_tools}
        self.registered_tool_properties = {
            td.name: set((td.parameters_json_schema or {}).get("properties", {}).keys())
            for td in model_request_parameters.function_tools
        }
        self.allow_native_web_search = any(
            isinstance(t, WebSearchTool) for t in model_request_parameters.native_tools
        )
        if not self.needs_reset(messages, instructions):
            self.bridge.sync_tools(model_request_parameters.function_tools)
            return False

        await self.reset()
        self.registered_tool_names = {td.name for td in model_request_parameters.function_tools}
        self.registered_tool_properties = {
            td.name: set((td.parameters_json_schema or {}).get("properties", {}).keys())
            for td in model_request_parameters.function_tools
        }
        self.allow_native_web_search = any(
            isinstance(t, WebSearchTool) for t in model_request_parameters.native_tools
        )
        self.bridge.sync_tools(model_request_parameters.function_tools)
        await self.bridge.start()

        binary = self._provider.binary
        stack = AsyncExitStack()
        client = _AraACPClient(session=self)
        try:
            conn, _proc = await stack.enter_async_context(
                acp.spawn_agent_process(
                    client,
                    str(binary.path),
                    *_acp_command_args(self._provider),
                    env=subprocess_env(),
                    cwd=str(Path.cwd()),
                )
            )
            await conn.initialize(
                protocol_version=acp.PROTOCOL_VERSION,
                client_capabilities=schema.ClientCapabilities(),
                client_info=schema.Implementation(name="ara", version="0.1.0"),
            )
            mcp_server = schema.HttpMcpServer(
                type="http",
                name=self.bridge.server_name,
                url=self.bridge.url,
                headers=[
                    schema.HttpHeader(name=k, value=v)
                    for k, v in self.bridge.headers.items()
                ],
            )
            sys_prompt = (
                schema.SystemPrompt(
                    mode="override",
                    content=[schema.TextContentBlock(type="text", text=instructions)],
                )
                if instructions
                else None
            )
            session_resp = await conn.new_session(
                cwd=str(Path.cwd()),
                mcp_servers=[mcp_server],
                system_prompt=sys_prompt,
            )
            model_cfg_id, _ = _extract_model_options(session_resp.config_options)
            self._thinking_config_id = next(
                (
                    str(getattr(opt, "id", None) or getattr(opt, "config_id", ""))
                    for opt in (session_resp.config_options or ())
                    if (getattr(opt, "id", None) or getattr(opt, "config_id", None))
                    in ("thinking", "thought_level", "reasoning_effort", "effort")
                ),
                None,
            )
            if model_cfg_id is not None:
                try:
                    await conn.set_config_option(
                        config_id=model_cfg_id,
                        session_id=session_resp.session_id,
                        value=self._model_name,
                    )
                except Exception:
                    # Leave Antigravity on its default if it rejects an alias; surface on prompt if needed.
                    pass
        except Exception as exc:
            await stack.aclose()
            await self.bridge.stop()
            raise UserError(
                f"Failed to start Google Antigravity ACP ({binary.path}): {exc}\n"
                "If not signed in, run `uv run ara login google-ai` or `/login google-ai`."
            ) from exc

        self._stack = stack
        self._conn = conn
        self._acp_session_id = session_resp.session_id
        self._client = client
        self._instructions = instructions
        self._conversation_id = next(
            (m.conversation_id for m in reversed(messages) if m.conversation_id), None
        )
        return True

    async def start_or_resume_step(
        self,
        *,
        messages: Sequence[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> None:
        instructions = _extract_instructions(messages)
        newly_started = await self.ensure_connected(
            messages=messages,
            instructions=instructions,
            model_request_parameters=model_request_parameters,
        )
        await self._apply_model_settings(model_settings)
        self._seen_message_count = len(messages)

        tool_returns = _extract_latest_tool_returns(messages)
        if self._turn_in_progress and tool_returns and not newly_started:
            self.bridge.deliver_tool_results(tool_returns)
            return

        if self._turn_in_progress:
            await self.reset()
            await self.ensure_connected(
                messages=messages,
                instructions=instructions,
                model_request_parameters=model_request_parameters,
            )
            newly_started = True
            self._seen_message_count = len(messages)

        prompt_text = (
            _serialize_history_seed(messages)
            if newly_started
            else _extract_latest_user_prompt(messages)
        )
        self._drain_queue()
        if self._client is not None:
            self._client.reset_turn()
        self._turn_in_progress = True
        self._prompt_task = asyncio.create_task(self._run_prompt(prompt_text))

    async def _run_prompt(self, prompt_text: str) -> None:
        assert self._conn is not None and self._acp_session_id is not None
        try:
            resp = await self._conn.prompt(
                session_id=self._acp_session_id,
                prompt=[schema.TextContentBlock(type="text", text=prompt_text)],
            )
            if getattr(resp, "usage", None) is not None:
                await self._queue.put(_UsageEvent(usage=_usage_from_acp(resp.usage)))
            self._turn_in_progress = False
            await self._queue.put(_StepBoundary(turn_complete=True, finish_reason="stop"))
        except asyncio.CancelledError:
            self._turn_in_progress = False
            raise
        except Exception as exc:
            self._turn_in_progress = False
            await self._queue.put(exc)

    async def next_event(self) -> _QueueItem:
        return await self._queue.get()


@dataclass
class _GoogleAIStreamedResponse(StreamedResponse):
    """Streams ACP `session_update` notifications into Pydantic AI response parts."""

    _model_name: str
    _provider_name: str
    _provider_url: str
    _session: _AntigravityACPSession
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

    async def _get_event_iterator(self) -> AsyncIterator[ModelResponseStreamEvent]:
        segment = 0
        while True:
            item = await self._session.next_event()

            if isinstance(item, Exception):
                raise ModelAPIError(model_name=self._model_name, message=str(item)) from item

            if isinstance(item, _StepBoundary):
                if item.error:
                    raise ModelAPIError(model_name=self._model_name, message=item.error)
                self.finish_reason = item.finish_reason  # type: ignore[assignment]
                return

            if isinstance(item, _ThoughtChunkEvent):
                for event in self._parts_manager.handle_thinking_delta(
                    vendor_part_id=("thought", segment), content=item.text
                ):
                    yield event
            elif isinstance(item, _TextChunkEvent):
                for event in self._parts_manager.handle_text_delta(
                    vendor_part_id=("text", segment), content=item.text
                ):
                    yield event
            elif isinstance(item, _NativeToolCallEvent):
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
            elif isinstance(item, _NativeToolReturnEvent):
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
            elif isinstance(item, _ToolCallEvent):
                for event in self._parts_manager.handle_tool_call_delta_events(
                    vendor_part_id=item.tool_call_id,
                    tool_name=item.tool_name,
                    args=json.dumps(item.args, ensure_ascii=False),
                    tool_call_id=item.tool_call_id,
                ):
                    yield event
            elif isinstance(item, _UsageEvent):
                self._usage += item.usage


class GoogleAIModel(Model):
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
        self._model_name = model_name
        self._provider = GoogleAIProvider() if provider == "google-ai" else provider
        super().__init__(
            settings=settings,
            profile=profile or self._provider.model_profile(model_name),
        )
        self._session = _AntigravityACPSession(
            model_name=model_name, provider=self._provider
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def system(self) -> str:
        # Distinct from `google` so telemetry/metrics separate Antigravity from API usage.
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
        response = _GoogleAIStreamedResponse(
            model_request_parameters=model_request_parameters,
            _model_name=self._model_name,
            _provider_name=self._provider.name,
            _provider_url=self._provider.base_url,
            _session=self._session,
        )
        response.canonical_system = self._provider.canonical_system
        yield response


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
            *_acp_command_args(prov),
            env=subprocess_env(),
            cwd=str(Path.cwd()),
        ) as (conn, _proc):
            await conn.initialize(
                protocol_version=acp.PROTOCOL_VERSION,
                client_capabilities=schema.ClientCapabilities(),
                client_info=schema.Implementation(name="ara", version="0.1.0"),
            )
            session_resp = await conn.new_session(cwd=str(Path.cwd()), mcp_servers=[])
            _, models = _extract_model_options(session_resp.config_options)
            return models or list(DEFAULT_MODELS)
    except Exception:
        return list(DEFAULT_MODELS)
