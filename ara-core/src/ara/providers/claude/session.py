"""Connection and prompt lifecycle for a queue-suspended Claude Agent SDK session."""

import asyncio
import logging
import tempfile
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import anyio
# PEP 810 (Python 3.15): defer heavy `claude_agent_sdk` / `fastmcp` imports until a
# Claude session is actually opened (e.g. `ara.yaml` registers `claude:` in fallback/advisor
# specs that may never be invoked during a turn).
lazy from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    StreamEvent,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import FinishReason, ModelMessage
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.settings import ModelSettings

from ara.perf import measure_startup, measure_step
from ara.providers._common import (
    bridge_tool_definitions,
    extract_instructions,
    extract_latest_tool_returns,
    extract_latest_user_attachments,
    extract_latest_user_prompt,
    serialize_history_seed,
)
lazy from ara.providers._mcp_bridge import FastMCPToolBridge
from ara.providers.claude.auth import PROVIDER_NAME, sdk_env
from ara.providers.claude.events import (
    StepBoundary,
    StreamCancelled,
    map_stop_reason,
    requested_claude_native_tools,
    resolve_claude_settings,
)
from ara.providers.claude.provider import ClaudeProvider

logger = logging.getLogger(__name__)

# Beyond this size, pass Ara's system instructions via `--system-prompt-file`
# to stay safely below OS `ARG_MAX` limits on large workspaces.
_INLINE_SYSTEM_PROMPT_MAX_BYTES = 32_768

type ClaudeQueueItem = (
    StreamEvent
    | AssistantMessage
    | UserMessage
    | ResultMessage
    | StepBoundary
    | StreamCancelled
    | Exception
)


class ClaudeSession:
    """Manages one live `FastMCPToolBridge` + stripped-down `ClaudeSDKClient` session."""

    def __init__(
        self,
        *,
        model_name: str,
        provider: ClaudeProvider,
        profile: Mapping[str, Any] | None = None,
    ) -> None:
        self._model_name = model_name
        self._provider = provider
        self._profile = profile
        self._bridge: FastMCPToolBridge | None = None
        self._client: ClaudeSDKClient | None = None
        self._prompt_dir: tempfile.TemporaryDirectory[str] | None = None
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
        self._queue: asyncio.Queue[ClaudeQueueItem] = asyncio.Queue()
        self._pump_task: asyncio.Task[None] | None = None
        self._turn_in_progress: bool = False
        self._needs_reconnect = False

    @property
    def bridge(self) -> FastMCPToolBridge:
        """Lazily construct the FastMCP bridge on first use."""
        if self._bridge is None:
            self._bridge = FastMCPToolBridge(server_name="ara")
        return self._bridge

    @property
    def prompt_pending(self) -> bool:
        return self._turn_in_progress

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
        # A tool return resumes the same SDK prompt. Changing effort here would
        # tear down its waiting FastMCP handler. A fresh prompt resets below.
        if not self._turn_in_progress and (
            effort != self._active_effort or thinking != self._active_thinking
        ):
            return True
        return native_tools != self._active_native_tools

    def _drain_queue(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def reset(self) -> None:
        """Finish teardown before propagating cancellation of the caller."""
        cleanup = asyncio.create_task(self._reset())
        cancelled: asyncio.CancelledError | None = None
        with anyio.CancelScope(shield=True):
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError as exc:
                    cancelled = exc
            cleanup.result()
        if cancelled is not None:
            raise cancelled

    async def _reset(self) -> None:
        if self._bridge is not None:
            self._bridge.cancel_pending("Session reset.")
        if self._pump_task is not None and not self._pump_task.done():
            self._pump_task.cancel()
            await asyncio.gather(self._pump_task, return_exceptions=True)
        self._pump_task = None
        self._turn_in_progress = False
        self._drain_queue()

        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

        if self._prompt_dir is not None:
            try:
                self._prompt_dir.cleanup()
            except Exception:
                pass
            self._prompt_dir = None

        if self._bridge is not None:
            await self._bridge.stop()
        self._instructions = None
        self._conversation_id = None
        self._seen_message_count = 0
        self._needs_reconnect = False

    async def cancel_stream(self) -> None:
        """Cooperatively interrupt the active turn and wake any waiting stream consumer."""
        self._needs_reconnect = True
        if self._bridge is not None:
            self._bridge.cancel_pending("Claude stream cancelled.")
        client = self._client
        try:
            if client is not None:
                try:
                    async with asyncio.timeout(1.0):
                        await client.interrupt()
                except Exception:
                    pass
        finally:
            self._queue.put_nowait(StreamCancelled())

    def _system_prompt_option(self, instructions: str) -> str | dict[str, str]:
        text = instructions or "You are a helpful assistant."
        if len(text.encode("utf-8")) <= _INLINE_SYSTEM_PROMPT_MAX_BYTES:
            return text
        self._prompt_dir = tempfile.TemporaryDirectory(prefix="ara-claude-prompt-")
        prompt_path = Path(self._prompt_dir.name) / "system_prompt.txt"
        prompt_path.write_text(text, encoding="utf-8")
        return {"type": "file", "path": str(prompt_path)}

    async def ensure_connected(
        self,
        *,
        messages: Sequence[ModelMessage],
        instructions: str,
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> bool:
        """Ensure bridge + stripped-down ClaudeSDKClient are up; return True if newly started."""
        effort, thinking = resolve_claude_settings(
            model_settings,
            default_effort=self._provider.effort,
            profile=self._profile,
        )
        native_tools = requested_claude_native_tools(model_request_parameters)
        active_tools = bridge_tool_definitions(model_request_parameters)
        if not self.needs_reset(
            messages,
            instructions,
            effort=effort,
            thinking=thinking,
            native_tools=native_tools,
        ):
            self.bridge.sync_tools(active_tools)
            return False

        restart = self._has_connected
        with measure_startup(
            "provider.cold_start",
            logger,
            attributes={"ara.provider": PROVIDER_NAME, "ara.provider.restart": restart},
            provider=PROVIDER_NAME,
            restart=restart,
        ) as span:
            await self.reset()
            binary = self._provider.binary
            try:
                self.bridge.sync_tools(active_tools)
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
                    system_prompt=self._system_prompt_option(instructions),  # type: ignore[arg-type]
                    # Allow ONLY Ara's FastMCP tools plus explicitly enabled native tools.
                    permission_mode="bypassPermissions",
                    allowed_tools=[f"{self.bridge.mcp_tool_prefix()}*", *native_tools],
                    mcp_servers={self.bridge.server_name: self.bridge.mcp_http_config},  # type: ignore[dict-item]
                    include_partial_messages=True,
                    # Disable Claude Code's on-disk session files instead of attaching
                    # `InMemorySessionStore()` (which mirrors sessions in RAM indefinitely).
                    extra_args={"no-session-persistence": None},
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
        instructions: str | None = None,
    ) -> None:
        """Begin a new prompt OR resume a suspended FastMCP tool call step."""
        resolved_instructions = (
            extract_instructions(messages) if instructions is None else instructions
        )
        newly_started = await self.ensure_connected(
            messages=messages,
            instructions=resolved_instructions,
            model_settings=model_settings,
            model_request_parameters=model_request_parameters,
        )
        self._seen_message_count = len(messages)

        tool_returns = extract_latest_tool_returns(messages)
        # Resume the suspended FastMCP tool handler(s) inside the active Claude turn.
        resuming = self._turn_in_progress and tool_returns and not newly_started
        if resuming and self.bridge.deliver_tool_results(tool_returns):
            return

        # Starting a fresh prompt turn: if a prior turn was abandoned mid-tool-call
        # (e.g. Ctrl+C or UsageLimits), cancel it first before sending the new prompt.
        if self._turn_in_progress:
            await self.reset()
            await self.ensure_connected(
                messages=messages,
                instructions=resolved_instructions,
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
            await self._send_query(prompt, attachments)
        except BaseException:
            await self.reset()
            raise
        self._pump_task = asyncio.create_task(self._pump_response())

    async def _send_query(self, prompt: str, attachments: Sequence[Any]) -> None:
        assert self._client is not None
        if not attachments:
            await self._client.query(prompt)
            return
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
        if not blocks:
            await self._client.query(prompt)
            return

        async def _multimodal_stream() -> AsyncIterator[dict[str, Any]]:
            yield {
                "type": "user",
                "message": {"role": "user", "content": blocks},
                "parent_tool_use_id": None,
            }

        await self._client.query(_multimodal_stream())

    async def _pump_response(self) -> None:
        """Background task reading `ClaudeSDKClient.receive_response()` into `self._queue`."""
        assert self._client is not None
        mcp_prefix = self.bridge.mcp_tool_prefix()
        last_stop_reason: str | None = None
        try:
            async for message in self._client.receive_response():
                if isinstance(message, StreamEvent):
                    if message.event.get("type") == "message_delta":
                        delta = message.event.get("delta")
                        if isinstance(delta, dict) and isinstance(delta.get("stop_reason"), str):
                            last_stop_reason = delta["stop_reason"]
                    await self._queue.put(message)
                elif isinstance(message, AssistantMessage):
                    if message.stop_reason:
                        last_stop_reason = message.stop_reason
                    tool_calls = [
                        block
                        for block in message.content
                        if isinstance(block, ToolUseBlock) and block.name.startswith(mcp_prefix)
                    ]
                    for call in tool_calls:
                        self.bridge.expect_call(
                            call.id, self.bridge.strip_prefix(call.name), call.input
                        )
                    await self._queue.put(message)
                    # Native tools execute inside Claude Code and keep the step open.
                    if tool_calls:
                        await self._queue.put(
                            StepBoundary(turn_complete=False, finish_reason="tool_call")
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
                        finish_reason: FinishReason = "error"
                    else:
                        self._needs_reconnect = not self.bridge.finish_turn()
                        finish_reason = map_stop_reason(
                            message.stop_reason or last_stop_reason, default="stop"
                        )
                    await self._queue.put(
                        StepBoundary(
                            turn_complete=True,
                            finish_reason=finish_reason,
                            error=error,
                            api_error_status=message.api_error_status if message.is_error else None,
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

    async def next_event(self) -> ClaudeQueueItem:
        return await self._queue.get()
