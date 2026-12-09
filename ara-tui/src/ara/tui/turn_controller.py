"""Turn execution, interrupt submission, queue drain, inline shell escape, and `$EDITOR`."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import signal
import subprocess
import tempfile
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from textual.app import SuspendNotSupported
from textual.containers import VerticalScroll

from ara.core.attachments import UserMessageContent, extract_text_from_content
from ara.telemetry import (
    current_trace_id, log_event, perf_enabled, record_span_cancelled,
    record_span_error, record_span_input, record_span_ok, record_span_output,
    reset_thread_id_context, set_thread_id_context, start_active_span,
)
from ara.tui.clipboard import ClipboardAttachment, build_tui_prompt_payload
from ara.tui.models import A2UISurfaceItem, InterruptDecision, UserAttachmentSummary, summarize_input_content
from ara.tui.perf_probe import TurnPerfProbe, TurnRenderPerf
from ara.tui.widgets import ApprovalSubmitted, AskUserCard, AskUserSubmitted, AssistantMarkdownBlock, Composer

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp

logger = logging.getLogger("ara.tui.app")


@dataclass(slots=True)
class QueuedEntry:
    """One follow-up prompt queued locally while a turn or inline shell command is busy."""

    text: str
    attachments: list[ClipboardAttachment] = field(default_factory=list)
    submitted: float | None = None


class TurnController:
    """Owns active AG-UI turns, interrupt submissions, queued follow-ups, inline `!cmd`, and `$EDITOR`."""

    def __init__(self, app: AraTuiApp) -> None:
        self._app = app
        self.perf = TurnPerfProbe(app)
        self.queued_prompts: deque[QueuedEntry] = deque()
        self.pending_shell_context: list[str] = []
        self.inline_shell_task: asyncio.Task[None] | None = None
        self.active_run_task: asyncio.Task[None] | None = None
        self.ext_stream_tasks: set[asyncio.Task[None]] = set()
        self.last_trace_id: str | None = None
        self.active_streaming_markdown: set[AssistantMarkdownBlock] = set()

    @property
    def turn_render_perf(self) -> TurnRenderPerf | None: return self.perf.active
    @property
    def run_active(self) -> bool: return self.active_run_task is not None and not self.active_run_task.done()
    @property
    def inline_shell_running(self) -> bool: return self.inline_shell_task is not None and not self.inline_shell_task.done()
    def track_markdown(self, widget: AssistantMarkdownBlock) -> None: self.active_streaming_markdown.add(widget)
    def untrack_markdown(self, widget: AssistantMarkdownBlock) -> None: self.active_streaming_markdown.discard(widget)
    def clear_tracked_markdown(self) -> None: self.active_streaming_markdown.clear()

    async def finalize_streaming_markdown(self) -> None:
        for widget in list(self.active_streaming_markdown):
            await widget.finish()
        self.active_streaming_markdown.clear()

    async def cancel_extension_streams(self) -> None:
        for task in list(self.ext_stream_tasks):
            if not task.done():
                task.cancel()
        if self.ext_stream_tasks:
            await asyncio.gather(*list(self.ext_stream_tasks), return_exceptions=True)
            self.ext_stream_tasks.clear()

    def spawn_extension_stream(self, stream_factory: Callable[[], Any], *, label: str) -> None:
        """Consume a command or A2UI action AG-UI stream in a background task."""
        async def _runner() -> None:
            try:
                await self._app._dismiss_welcome()
                async for ev in stream_factory():
                    actions = self._app.state.apply(ev)
                    await self._app._apply_actions(actions)
                    if label in ("Command /plugins", "Command /mcp"):
                        for action in actions:
                            item = getattr(action, "item", None)
                            if isinstance(item, A2UISurfaceItem):
                                widget = self._app._widgets_by_id.get(item.id)
                                if widget is not None:
                                    self._app.query_one("#transcript", VerticalScroll).scroll_to_widget(
                                        widget, animate=False
                                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._app._apply_actions(
                    self._app.state.add_notice(f"{label} failed: {exc}", level="error")
                )

        def _start() -> None:
            if self._app._unmounting:
                return
            task = asyncio.create_task(_runner(), name=f"ara-tui-ext-{label}")
            self.ext_stream_tasks.add(task)
            task.add_done_callback(self.ext_stream_tasks.discard)

        self._app.call_later(_start)

    # --- Queue & External Editor ---

    async def withdraw_queued(self) -> None:
        if not self.queued_prompts:
            return
        entry = self.queued_prompts.pop()
        composer = self._app.query_one(Composer)
        composer.set_queue_count(len(self.queued_prompts))
        if entry.attachments:
            composer.add_attachments(entry.attachments)
        existing = composer.editor.text
        combined = f"{entry.text}\n{existing}".strip() if existing.strip() else entry.text
        composer.editor.load_text(combined)
        composer.editor.focus()

    async def open_external_editor(self) -> None:
        composer = self._app.query_one(Composer)
        initial = composer.editor.expand_text()
        editor_cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        argv = shlex.split(editor_cmd)
        if not argv:
            return
        with tempfile.NamedTemporaryFile(
            mode="w+", suffix=".md", prefix="ara-prompt-", delete=False, encoding="utf-8"
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(initial)
        try:
            try:
                with self._app.suspend():
                    subprocess.run([*argv, str(tmp_path)], check=False)
            except SuspendNotSupported:  # Headless / web drivers: run the editor without suspending.
                subprocess.run([*argv, str(tmp_path)], check=False, stdin=subprocess.DEVNULL)
            edited = tmp_path.read_text(encoding="utf-8")
            composer.editor.clear_pasted_blocks()
            composer.editor.load_text(edited.rstrip("\n"))
            composer.editor.focus()
        except Exception as exc:
            await self._app._apply_actions(
                self._app.state.add_notice(f"External editor failed: {exc}", level="error")
            )
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    # --- Inline Shell Escape (`!cmd` / `!!cmd`) ---

    async def cancel_inline_shell(self) -> None:
        task = self.inline_shell_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.inline_shell_task = None

    async def start_inline_shell(self, raw_cmd: str, *, inject_context: bool) -> None:
        if self._app._is_busy:
            await self._app._apply_actions(
                self._app.state.add_notice(
                    "Wait for the active operation before running a shell command.", level="warning"
                )
            )
            return

        async def _run() -> None:
            try:
                await self._app._run_inline_shell(raw_cmd, inject_context=inject_context)
            finally:
                self.inline_shell_task = None
            await self._app._drain_queue_if_ready()

        self.inline_shell_task = asyncio.create_task(_run(), name="ara-tui-inline-shell")

    async def run_inline_shell(self, raw_cmd: str, *, inject_context: bool) -> None:
        await self._app._dismiss_welcome()
        cmd = raw_cmd.strip()
        if not cmd:
            return
        if self._app.transport.is_read_only_agent or self._app._permission_mode == "read-only":
            await self._app._apply_actions(
                self._app.state.add_notice(
                    "Shell escape (!cmd) is disabled in read-only mode / read-only agents.",
                    level="warning",
                )
            )
            return
        prefix = "! " if inject_context else "!! "
        await self._app._apply_actions(self._app.state.add_notice(f"Running {prefix}{cmd}…"))
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                cwd=str(self._app.workspace_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=os.name == "posix",
            )
            try:
                out_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=60.0)
            except (TimeoutError, asyncio.CancelledError) as exc:
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                await self._app._apply_actions(
                    self._app.state.add_notice(f"Command timed out after 60s: {cmd}", level="error")
                )
                return
            output = out_bytes.decode("utf-8", errors="replace").strip()
            rc = proc.returncode or 0
            preview = output[:3000] + ("\n… (truncated)" if len(output) > 3000 else "")
            header = f"$ {cmd} (exit {rc})"
            body = f"{header}\n{preview}" if preview else header
            await self._app._apply_actions(
                self._app.state.add_notice(body, level="error" if rc != 0 else "info")
            )
            if inject_context:
                ctx_snippet = f"[Shell output for `{cmd}` (exit {rc})]:\n```\n{output[:6000]}\n```"
                self.pending_shell_context.append(ctx_snippet)
        except Exception as exc:
            await self._app._apply_actions(
                self._app.state.add_notice(f"Shell command failed: {exc}", level="error")
            )

    # --- Interrupt / AskUser Submission ---

    async def handle_approval_submitted(self, message: ApprovalSubmitted) -> None:
        await self._app._remove_active_card()
        self._app.state.clear_pending_interrupts()
        if message.receipt:
            await self._app._apply_actions(self._app.state.add_notice(message.receipt))
        self._app.query_one(Composer).editor.focus()
        await self.start_run(prompt=None, resume=message.decisions)

    async def handle_ask_user_submitted(self, message: AskUserSubmitted) -> None:
        pending = self._app.state.pending_ask_user
        if pending is None or pending.request_id != message.request_id:
            return
        try:
            ok, status, detail = await self._app.transport.submit_ask_user_answer(
                message.request_id, message.answers, message.custom_answers, cancelled=message.cancelled
            )
        except Exception as exc:
            if isinstance(self._app._active_interrupt_card, AskUserCard):
                self._app._active_interrupt_card.allow_retry()
            await self._app._apply_actions(
                self._app.state.add_notice(
                    f"Failed to send answer ({type(exc).__name__}); retry or press Esc to cancel.", level="error"
                )
            )
            return
        if not ok:
            if status == 404:
                if self._app.state.pending_ask_user is not pending:
                    return
                self._app.state.clear_pending_ask_user()
                await self._app._remove_active_card()
                await self._app._apply_actions(self._app.state.add_notice("Question expired on server.", level="warning"))
                self._app.query_one(Composer).editor.focus()
                return
            if isinstance(self._app._active_interrupt_card, AskUserCard):
                self._app._active_interrupt_card.allow_retry()
            await self._app._apply_actions(
                self._app.state.add_notice(
                    f"Server rejected answer (HTTP {status}: {detail or 'error'}); retry or press Esc to cancel.",
                    level="error",
                )
            )
            return
        if self._app.state.pending_ask_user is pending:
            self._app.state.clear_pending_ask_user()
            await self._app._remove_active_card()
        if message.receipt:
            await self._app._apply_actions(self._app.state.add_notice(message.receipt))
        if self._app._active_interrupt_card is None:
            self._app.query_one(Composer).editor.focus()
        await self._app._drain_queue_if_ready()

    # --- User Input, Turn Execution & Cancellation ---

    async def submit_user_input(
        self,
        text: str,
        *,
        mode: Literal["steer", "followUp"] = "followUp",
        attachments: list[ClipboardAttachment] | None = None,
        submitted: float | None = None,
    ) -> None:
        staged = list(attachments or ())
        if not staged and text.startswith("/"):
            await self._app.execute_slash_command(text)
            return
        if not staged and text.startswith("!!") and len(text) > 2:
            await self.start_inline_shell(text[2:], inject_context=False)
            return
        if not staged and text.startswith("!") and len(text) > 1:
            await self.start_inline_shell(text[1:], inject_context=True)
            return

        await self._app._dismiss_welcome()

        if self._app._is_busy:
            if mode == "steer" and self.inline_shell_task is None:
                try:
                    wire_payload, display_text = build_tui_prompt_payload(text, staged)
                    if isinstance(wire_payload, list):
                        await self._app.transport.enqueue_prompt(
                            display_text, kind="steer", content=wire_payload
                        )
                    else:
                        await self._app.transport.enqueue_prompt(wire_payload, kind="steer")
                    preview = display_text[:120] or (
                        f"[{len(staged)} attachment{'s' if len(staged) != 1 else ''}]"
                    )
                    await self._app._apply_actions(
                        self._app.state.add_notice(f"⚡ Steering mid-run: {preview}")
                    )
                    return
                except Exception:
                    pass
            self.queued_prompts.append(QueuedEntry(text=text, attachments=staged, submitted=submitted))
            self._app.query_one(Composer).set_queue_count(len(self.queued_prompts))
            return

        await self.start_run(prompt=self._add_shell_context(text), attachments=staged, submitted=submitted)

    def _add_shell_context(self, prompt: str) -> str:
        if not self.pending_shell_context:
            return prompt
        context = "\n\n".join(self.pending_shell_context)
        self.pending_shell_context.clear()
        return f"{context}\n\n{prompt}".strip()

    async def submit_a2ui_action(self, action_envelope: dict[str, Any], *, summary: str) -> None:
        """Submit a model-authored A2UI v1.0 action directly via `forwarded_props`, never through `/` or `!`."""
        if self._app._is_busy:
            await self._app._apply_actions(
                self._app.state.add_notice(
                    "Wait for the current turn before triggering this action.", level="warning"
                )
            )
            return
        self._app.query_one(Composer).editor.focus()
        await self._app._dismiss_welcome()
        await self.start_run(
            prompt=None,
            forwarded_props={"a2uiAction": action_envelope},
            display_label=summary,
        )

    def _with_client_props(self, forwarded_props: dict[str, Any] | None) -> dict[str, Any]:
        merged = dict(forwarded_props or {})
        ara_raw = merged.get("ara")
        ara_props = dict(ara_raw) if isinstance(ara_raw, dict) else {}
        ara_props.setdefault("clientId", self._app._canvas.presence.client_id)
        merged["ara"] = ara_props
        return merged

    async def start_run(
        self, *, prompt: UserMessageContent | None = None, attachments: list[ClipboardAttachment] | None = None,
        resume: list[InterruptDecision] | None = None, forwarded_props: dict[str, Any] | None = None,
        display_label: str | None = None, submitted: float | None = None, queued: bool = False,
    ) -> None:
        turn_perf: TurnRenderPerf | None = None
        if perf_enabled():
            dequeued_at = time.monotonic()
            submit_time = dequeued_at if submitted is None else submitted
            turn_perf = TurnRenderPerf(
                submitted=submit_time, queue_wait_ms=(dequeued_at - submit_time) * 1000 if queued else 0.0
            )

        wire_prompt: UserMessageContent | None = prompt
        display_text: str | None = None
        display_attachments: list[UserAttachmentSummary] = []

        if attachments:
            raw_text = prompt if isinstance(prompt, str) else extract_text_from_content(prompt)
            wire_prompt, display_text = build_tui_prompt_payload(raw_text, attachments)
            display_attachments = [
                UserAttachmentSummary(kind=att.kind, name=att.name, mime_type=att.mime_type, size_bytes=att.size_bytes)
                for att in attachments
                if att.kind != "text"
            ]
        elif isinstance(prompt, str):
            display_text = display_label if display_label is not None else prompt
        elif display_label is not None:
            display_text = display_label
        elif isinstance(prompt, list):
            display_text, display_attachments = summarize_input_content(prompt)

        if display_text is not None or display_attachments:
            await self._app._apply_actions(
                self._app.state.add_user_prompt(display_text or "", attachments=display_attachments)
            )
        span_input_text = (
            extract_text_from_content(wire_prompt, include_attachment_fallback=True) if wire_prompt is not None else None
        )

        async def _consume() -> None:
            thread_token = set_thread_id_context(self._app.transport.thread_id)
            started_at = time.monotonic()
            output_chunks: list[str] = []
            self.perf.active = turn_perf
            try:
                with start_active_span(
                    "ara.tui.turn",
                    tracer_name="ara.tui.app",
                    kind="client",
                    attributes={
                        "ara.interface": "tui",
                        "ara.thread_id": self._app.transport.thread_id,
                        "session.id": self._app.transport.thread_id,
                        "gen_ai.conversation.id": self._app.transport.thread_id,
                        "ara.model": self._app.transport.model_label,
                        "ara.permission_mode": self._app._permission_mode,
                        "ara.resume": bool(resume),
                    },
                ) as span:
                    record_span_input(span, span_input_text)
                    if trace_id := current_trace_id():
                        self.last_trace_id = trace_id
                    log_event(
                        logger, logging.INFO, "TUI turn started",
                        event="tui.turn.start", interface="tui",
                        model=self._app.transport.model_label, permission_mode=self._app._permission_mode,
                    )
                    tui_outcome = "ok"
                    try:
                        stream_iter = self._app.transport.stream_run(
                            wire_prompt, resume=resume, forwarded_props=self._with_client_props(forwarded_props)
                        )
                        async for event in stream_iter:
                            if turn_perf is not None:
                                turn_perf.record_event(event)
                            ev_type = getattr(event, "type", None)
                            if ev_type in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CHUNK"):
                                delta = getattr(event, "delta", None)
                                if isinstance(delta, str) and delta:
                                    output_chunks.append(delta)
                            if ev_type == "RUN_ERROR":
                                tui_outcome = "error"
                                record_span_error(
                                    span, str(getattr(event, "message", "Run error")), error_type="RunError"
                                )
                            elif ev_type == "RUN_FINISHED":
                                outcome_type = getattr(getattr(event, "outcome", None), "type", None)
                                if outcome_type == "cancelled":
                                    tui_outcome = "cancelled"
                                    record_span_cancelled(span)
                                elif outcome_type == "interrupt":
                                    tui_outcome = "interrupted"
                            action_start = time.monotonic() if turn_perf is not None else 0.0
                            actions = self._app.state.apply(event)
                            await self._app._apply_actions(actions)
                            if turn_perf is not None and actions:
                                turn_perf.action_batch_max_ms = max(
                                    turn_perf.action_batch_max_ms,
                                    (time.monotonic() - action_start) * 1000,
                                )
                                self.perf.probe_refresh(turn_perf)
                    except asyncio.CancelledError:
                        tui_outcome = "cancelled"
                        record_span_cancelled(span)
                        log_event(
                            logger, logging.INFO, "TUI turn cancelled",
                            event="tui.turn.cancelled", interface="tui",
                            model=self._app.transport.model_label,
                            duration_ms=int((time.monotonic() - started_at) * 1000), outcome="cancelled",
                        )
                    except Exception as exc:
                        tui_outcome = "error"
                        record_span_error(span, str(exc), error_type=type(exc).__name__)
                        log_event(
                            logger, logging.ERROR, f"TUI stream error ({type(exc).__name__})",
                            event="tui.turn.error", interface="tui",
                            model=self._app.transport.model_label,
                            duration_ms=int((time.monotonic() - started_at) * 1000),
                            error_type=type(exc).__name__, outcome="error",
                        )
                        await self._app._apply_actions(
                            self._app.state.add_notice(f"Stream error: {exc}", level="error")
                        )
                        self._app.state.is_running = False
                        self._app._set_running_chrome(False)
                    else:
                        if output_chunks:
                            record_span_output(span, "".join(output_chunks))
                        if turn_perf is not None and turn_perf.cancel_requested and tui_outcome == "ok":
                            tui_outcome = "cancelled"
                            record_span_cancelled(span)
                        if tui_outcome in ("ok", "interrupted"):
                            record_span_ok(span)
                        if turn_perf is None:
                            self._log_turn_finish(started_at, tui_outcome)
                    finally:
                        if turn_perf is not None:
                            turn_duration_ms = int((time.monotonic() - started_at) * 1000)
                            try:
                                await self.finalize_streaming_markdown()
                                if not self._app._unmounting and tui_outcome in ("ok", "interrupted"):
                                    await self.perf.wait_for_refresh(turn_perf)
                            finally:
                                fields = turn_perf.fields()
                                if span is not None:
                                    span.set_attributes(
                                        {f"ara.tui.{key}": value for key, value in fields.items()}
                                    )
                                    if turn_perf.run_id:
                                        span.set_attribute("ara.run_id", turn_perf.run_id)
                                self._log_turn_finish(
                                    started_at, tui_outcome, duration_ms=turn_duration_ms,
                                    run_id=turn_perf.run_id, perf_schema_version=1, **fields,
                                )
                                self.perf.active = None
            finally:
                # Close the turn span & reset thread context BEFORE draining the queue
                # so the next queued turn starts a fresh root trace instead of nesting.
                reset_thread_id_context(thread_token)
                self.active_run_task = None
                if turn_perf is None:
                    await self.finalize_streaming_markdown()
                if not self._app.state.pending_interrupts and self._app.state.pending_ask_user is None:
                    await self._app.remove_turn_card()
                self._app._sync_composer_mode()
                await self._app._drain_queue_if_ready()

        self.active_run_task = asyncio.create_task(_consume(), name="ara-tui-consumer")

    async def cancel_active_run(self) -> None:
        if pending := self._app.state.pending_ask_user:
            self._app.transport.answer_ask_user(pending.request_id, {}, {}, cancelled=True)
        self._app.state.clear_pending_ask_user()
        self._app.state.clear_pending_interrupts()
        await self._app.remove_turn_card()

        task = self.active_run_task
        if task is not None and not task.done():
            if self.perf.active is not None:
                self.perf.active.cancel_requested = True
            self._app.transport.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                if self._app.transport.is_remote:
                    await self._app._apply_actions(
                        self._app.state.add_notice(
                            "The server did not confirm cancellation.", level="warning"
                        )
                    )
        await self._app._apply_actions(self._app.state.settle_tools("Cancelled by the user"))
        self._app.state.is_running = False
        self._app._set_running_chrome(False)

    async def drain_queue_if_ready(self) -> None:
        if self._app._unmounting or self._app._is_busy or self._app.state.pending_interrupts:
            return
        if self.queued_prompts:
            entry = self.queued_prompts.popleft()
            self._app.query_one(Composer).set_queue_count(len(self.queued_prompts))
            await self.start_run(
                prompt=self._add_shell_context(entry.text),
                attachments=entry.attachments,
                submitted=entry.submitted,
                queued=True,
            )
            return
        leftover = self._app.transport.pop_next_queued()
        if (isinstance(leftover, str) and leftover.strip()) or (isinstance(leftover, list) and leftover):
            await self.start_run(prompt=leftover)

    def _log_turn_finish(
        self, started_at: float, outcome: str, *, duration_ms: int | None = None,
        **fields: str | int | float | None,
    ) -> None:
        elapsed_ms = duration_ms if duration_ms is not None else int((time.monotonic() - started_at) * 1000)
        elapsed_label = f"{elapsed_ms / 1000:.1f}s" if elapsed_ms >= 1000 else f"{elapsed_ms}ms"
        model = self._app.transport.model_label
        log_event(
            logger, logging.INFO, f"TUI turn finished ({outcome}, {model}, {elapsed_label})",
            event="tui.turn.finish", interface="tui", model=model,
            duration_ms=elapsed_ms, outcome=outcome, **fields,
        )
