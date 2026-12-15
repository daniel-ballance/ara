"""Connection and prompt lifecycle for a queue-suspended Antigravity ACP session."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, cast

import acp
import anyio
from acp import Client, schema
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.native_tools import WebSearchTool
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
from ara.providers._mcp_bridge import FastMCPToolBridge
from ara.providers.google_ai.acp_config import (
    ACPThinkingOption,
    acp_command_args,
    extract_model_options,
    extract_thinking_option,
    resolve_acp_thinking_value,
)
from ara.providers.google_ai.auth import PROVIDER_NAME, subprocess_env
from ara.providers.google_ai.events import (
    AntigravityACPClient,
    QueueItem,
    StepBoundary,
    StreamCancelled,
    UsageEvent,
    map_stop_reason,
    usage_from_acp,
)
from ara.providers.google_ai.provider import GoogleAIProvider

logger = logging.getLogger("ara.providers.google_ai.model")


class AntigravityACPSession:
    """Manages one live `FastMCPToolBridge` + `agy acp` subprocess connection."""

    def __init__(self, *, model_name: str, provider: GoogleAIProvider) -> None:
        self._model_name = model_name
        self._provider = provider
        self.bridge = FastMCPToolBridge(server_name="ara", ignore_tool_summary=True)
        self.registered_tool_names: set[str] = set()
        self.registered_tool_properties: dict[str, set[str]] = {}
        self.allow_native_web_search: bool = False

        self._stack: AsyncExitStack | None = None
        self._sandbox_dir: tempfile.TemporaryDirectory[str] | None = None
        self._conn: Any = None
        self._has_connected = False
        self._acp_session_id: str | None = None
        self._thinking_option: ACPThinkingOption | None = None
        self._client: AntigravityACPClient | None = None
        self._instructions: str | None = None
        self._effective_instructions: str = ""
        self._conversation_id: str | None = None
        self._seen_message_count: int = 0

        self._queue: asyncio.Queue[QueueItem] = asyncio.Queue()
        self._prompt_task: asyncio.Task[None] | None = None
        self._turn_in_progress: bool = False
        self._needs_reconnect = False

    def accepts_updates(self, client: AntigravityACPClient, session_id: str) -> bool:
        return self._client is client and self._acp_session_id == session_id and self._turn_in_progress

    async def enqueue(self, item: QueueItem) -> None:
        await self._queue.put(item)

    @property
    def prompt_pending(self) -> bool:
        return self._turn_in_progress

    def needs_reset(self, messages: Sequence[ModelMessage], instructions: str) -> bool:
        if self._conn is None or self._acp_session_id is None or self._needs_reconnect:
            return True
        conv_id = next(
            (m.conversation_id for m in reversed(messages) if m.conversation_id), None
        )
        if conv_id != self._conversation_id:
            return True
        if len(messages) < self._seen_message_count:
            return True
        return instructions != self._instructions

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
        self.bridge.cancel_pending("Session reset.")
        self._client = None
        if self._prompt_task is not None:
            self._prompt_task.cancel()
            await asyncio.gather(self._prompt_task, return_exceptions=True)
        self._prompt_task = None
        self._turn_in_progress = False
        self._drain_queue()

        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:
                pass
            self._stack = None
        if self._sandbox_dir is not None:
            try:
                self._sandbox_dir.cleanup()
            except Exception:
                pass
            self._sandbox_dir = None
        self._conn = None
        self._acp_session_id = None
        self._thinking_option = None

        await self.bridge.stop()
        self._instructions = None
        self._effective_instructions = ""
        self._conversation_id = None
        self._seen_message_count = 0
        self._needs_reconnect = False

    async def cancel_stream(self) -> None:
        """Cooperatively cancel the active ACP prompt and wake any waiting stream consumer."""
        self._needs_reconnect = True
        self.bridge.cancel_pending("Antigravity stream cancelled.")
        conn = self._conn
        session_id = self._acp_session_id
        try:
            if conn is not None and session_id is not None:
                cancel_fn = getattr(conn, "cancel", None)
                if callable(cancel_fn):
                    try:
                        async with asyncio.timeout(1.0):
                            await cancel_fn(session_id=session_id)
                    except Exception:
                        pass
        finally:
            self._queue.put_nowait(StreamCancelled())

    async def _apply_model_settings(self, model_settings: ModelSettings | None) -> None:
        """Forward supported per-turn `ModelSettings` (e.g. `thinking`) via ACP config options."""
        if not model_settings or self._conn is None or self._acp_session_id is None:
            return
        thinking = model_settings.get("thinking")
        if thinking is None or self._thinking_option is None:
            return
        value = resolve_acp_thinking_value(thinking, self._thinking_option)
        if value is None:
            return
        try:
            await self._conn.set_config_option(
                config_id=self._thinking_option.config_id,
                session_id=self._acp_session_id,
                value=value,
            )
        except Exception as exc:
            logger.debug(
                "Antigravity rejected config option %s=%r: %s",
                self._thinking_option.config_id,
                value,
                exc,
            )

    def _set_request_tools(self, model_request_parameters: ModelRequestParameters) -> list[Any]:
        active_tools = bridge_tool_definitions(model_request_parameters)
        self.registered_tool_names = {td.name for td in active_tools}
        self.registered_tool_properties = {
            td.name: set((td.parameters_json_schema or {}).get("properties", {}).keys())
            for td in active_tools
        }
        self.allow_native_web_search = any(
            isinstance(t, WebSearchTool) for t in model_request_parameters.native_tools
        )
        return active_tools

    def _instructions_for_acp(self, instructions: str) -> str:
        if not self.registered_tool_names:
            return instructions
        server = self.bridge.server_name
        mcp_names = ", ".join(
            f"mcp_{server}_{name}" for name in sorted(self.registered_tool_names)
        )
        code_mode_hint = (
            f" Inside `mcp_{server}_run_code`, call the async helper functions "
            "documented in its description (such as `await read_file(...)`, "
            "`await write_file(...)`, `await edit_file(...)`, `await shell(...)`) "
            "instead of Python `open()` or `pathlib`."
            if "run_code" in self.registered_tool_names
            else ""
        )
        directive = (
            f"\n\nIMPORTANT: Exclusively use Ara's bridged MCP tools ({mcp_names}) "
            "for ALL file, search, and shell operations. NEVER call built-in "
            "host/IDE tools (`read_file`, `write_file`, `edit_file`, `run_command`, "
            "etc.) — they run in an empty blocked sandbox and cannot access the "
            f"project workspace.{code_mode_hint}"
        )
        return f"{instructions}{directive}" if instructions else directive.strip()

    async def ensure_connected(
        self,
        *,
        messages: Sequence[ModelMessage],
        instructions: str,
        model_request_parameters: ModelRequestParameters,
    ) -> bool:
        active_tools = self._set_request_tools(model_request_parameters)
        if not self.needs_reset(messages, instructions):
            self.bridge.sync_tools(active_tools)
            return False

        restart = self._has_connected
        with measure_startup(
            "provider.cold_start", logger,
            attributes={"ara.provider": PROVIDER_NAME, "ara.provider.restart": restart},
            provider=PROVIDER_NAME, restart=restart,
        ) as span:
            await self.reset()
            active_tools = self._set_request_tools(model_request_parameters)
            binary = self._provider.binary
            stack = self._stack = AsyncExitStack()
            client = AntigravityACPClient(session=self)
            try:
                self.bridge.sync_tools(active_tools)
                with measure_step(span, "bridge_start", attribute="ara.bridge.start_ms"):
                    await self.bridge.start()
                # Keep bridged workspace tools under the control of Pydantic AI.
                if self.registered_tool_names:
                    self._sandbox_dir = tempfile.TemporaryDirectory(prefix="ara-acp-cwd-")
                    acp_cwd = self._sandbox_dir.name
                else:
                    acp_cwd = str(Path.cwd())
                with measure_step(span, "process_spawn"):
                    conn, _proc = await stack.enter_async_context(
                        acp.spawn_agent_process(
                            cast(Client, client),
                            str(binary.path),
                            *acp_command_args(self._provider),
                            env=subprocess_env(),
                            cwd=acp_cwd,
                            # Discard stderr rather than leaving `PIPE` undrained (which can
                            # deadlock `agy acp` once the 64 KiB OS pipe buffer fills).
                            transport_kwargs={"stderr": asyncio.subprocess.DEVNULL},
                        )
                    )
                with measure_step(span, "initialize"):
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
                effective_instructions = self._instructions_for_acp(instructions)
                sys_prompt = (
                    schema.SystemPrompt(
                        mode="override",
                        content=[schema.TextContentBlock(type="text", text=effective_instructions)],
                    )
                    if effective_instructions
                    else None
                )
                with measure_step(span, "new_session"):
                    session_resp = await conn.new_session(
                        cwd=acp_cwd,
                        mcp_servers=[mcp_server],
                        system_prompt=sys_prompt,
                    )
                model_cfg_id, _ = extract_model_options(session_resp.config_options)
                self._thinking_option = extract_thinking_option(session_resp.config_options)
                if model_cfg_id is not None:
                    try:
                        await conn.set_config_option(
                            config_id=model_cfg_id,
                            session_id=session_resp.session_id,
                            value=self._model_name,
                        )
                    except Exception as exc:
                        # Leave Antigravity on its default if it rejects an alias; log clearly.
                        logger.warning(
                            "Antigravity rejected model %r via %s (falling back to default): %s",
                            self._model_name,
                            model_cfg_id,
                            exc,
                        )
            except BaseException as exc:
                await self.reset()
                if not isinstance(exc, Exception):
                    raise
                raise UserError(
                    f"Failed to start Google Antigravity ACP ({binary.path}): {exc}\n"
                    "If not signed in, run `uv run ara login google-ai` or `/login google-ai`."
                ) from exc

            self._conn = conn
            self._acp_session_id = session_resp.session_id
            self._client = client
            self._instructions = instructions
            self._effective_instructions = effective_instructions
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
        resolved_instructions = (
            extract_instructions(messages) if instructions is None else instructions
        )
        newly_started = await self.ensure_connected(
            messages=messages,
            instructions=resolved_instructions,
            model_request_parameters=model_request_parameters,
        )
        self._seen_message_count = len(messages)

        tool_returns = extract_latest_tool_returns(messages)
        resuming = self._turn_in_progress and tool_returns and not newly_started
        if resuming and self.bridge.deliver_tool_results(tool_returns):
            return

        if self._turn_in_progress:
            await self.reset()
            await self.ensure_connected(
                messages=messages,
                instructions=resolved_instructions,
                model_request_parameters=model_request_parameters,
            )
            newly_started = True
            self._seen_message_count = len(messages)

        # Apply effort only to a new ACP prompt, never to a suspended tool call.
        await self._apply_model_settings(model_settings)
        prompt_text = (
            serialize_history_seed(messages)
            if newly_started
            else extract_latest_user_prompt(messages)
        )
        attachments = extract_latest_user_attachments(messages)
        # Never send an empty prompt (e.g. when a tool return arrives after ACP
        # already closed the prior prompt turn without triggering a full reset).
        if not prompt_text.strip() and not attachments:
            prompt_text = serialize_history_seed(messages) or "Continue."
        # SHIM(agy-acp): 1.5.20 does not apply `new_session(system_prompt=...)`,
        # dropping Ara's agent/capability instructions (including Code Mode helper
        # signatures). Inject them once at session start inside the initial prompt.
        # Remove when: `agy acp` honors `NewSessionRequest.system_prompt`.
        if newly_started and self._effective_instructions.strip():
            prompt_text = (
                "<ara_instructions>\n"
                f"{self._effective_instructions.strip()}\n"
                "</ara_instructions>\n\n"
                f"{prompt_text}"
            )
        prompt_blocks: list[Any] = []
        if prompt_text.strip():
            prompt_blocks.append(schema.TextContentBlock(type="text", text=prompt_text))
        for idx, att in enumerate(attachments):
            if att.media_type.startswith("image/"):
                prompt_blocks.append(
                    schema.ImageContentBlock(
                        type="image",
                        data=att.base64,
                        mime_type=att.media_type,
                    )
                )
            elif att.media_type.startswith("audio/"):
                prompt_blocks.append(
                    schema.AudioContentBlock(
                        type="audio",
                        data=att.base64,
                        mime_type=att.media_type,
                    )
                )
            else:
                prompt_blocks.append(
                    schema.EmbeddedResourceContentBlock(
                        type="resource",
                        resource=schema.BlobResourceContents(
                            blob=att.base64,
                            mime_type=att.media_type,
                            uri=f"attachment://item-{idx}",
                        ),
                    )
                )
        if not prompt_blocks:
            prompt_blocks.append(schema.TextContentBlock(type="text", text="Continue."))
        self._drain_queue()
        if self._client is not None:
            self._client.reset_turn()
        self.bridge.begin_turn()
        self._turn_in_progress = True
        self._prompt_task = asyncio.create_task(self._run_prompt(prompt_blocks))

    async def _run_prompt(self, prompt_blocks: list[Any]) -> None:
        assert self._conn is not None and self._acp_session_id is not None
        try:
            resp = await self._conn.prompt(
                session_id=self._acp_session_id,
                prompt=prompt_blocks,
            )
            if getattr(resp, "usage", None) is not None:
                await self._queue.put(UsageEvent(usage=usage_from_acp(resp.usage)))
            self._turn_in_progress = False
            self._needs_reconnect = not self.bridge.finish_turn()
            finish_reason = map_stop_reason(getattr(resp, "stop_reason", None))
            await self._queue.put(StepBoundary(turn_complete=True, finish_reason=finish_reason))
        except asyncio.CancelledError:
            self._turn_in_progress = False
            self._needs_reconnect = True
            self.bridge.cancel_pending("Antigravity prompt cancelled.")
            raise
        except Exception as exc:
            self._turn_in_progress = False
            self._needs_reconnect = True
            self.bridge.cancel_pending("Antigravity prompt failed.")
            await self._queue.put(exc)

    async def next_event(self) -> QueueItem:
        return await self._queue.get()
