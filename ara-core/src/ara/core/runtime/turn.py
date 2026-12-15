"""Single-turn production (`_produce_turn`) and per-run capability assembly."""

from __future__ import annotations

import asyncio
import logging
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

import anyio
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    ToolCallChunkEvent,
    ToolCallStartEvent,
    UserMessage,
)
from pydantic_ai import CancellationToken, DeferredToolRequests
from pydantic_ai.exceptions import RunCancelled
from pydantic_ai.messages import ModelMessage
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.permissions import PermissionMode

from ara.core.a2ui import JournaledCustomEvent, active_surface_store
from ara.core.attachments import (
    UserMessageContent,
    agui_content_to_user_content,
    content_has_payload,
    extract_text_from_content,
    materialize_non_native_parts,
)
from ara.core.a2ui.client_catalog import active_client_ui_capabilities
from ara.core.a2ui.custom_components import active_custom_ui_components
from ara.core.plugins import bind_active_hosts
from ara.core.protocol import USER_SUBMITTED_EVENT_NAME, ThreadStatus
from ara.core.runtime.agui import (
    TURN_NON_PROGRESS_EVENTS,
    AraAGUIAdapter,
    classify_run_error,
    finish_turn,
    build_resume_entries,
    cancelled_run_history,
)
from ara.core.mcp_toolset import mcp_confirm_defaults
from ara.core.runtime.codriver import CoDriverContext, codriver_activity
from ara.core.runtime.turn_state import (
    TurnState,
    inject_a2ui_action,
    observe_text,
    report_run_error,
)
from ara.core.runtime.types import InterruptDecision, monotonic, normalize_reasoning_effort
from ara.core.sessions import RunOutcome, list_user_turns
from ara.perf import Outcome
from ara.telemetry import (
    client_perf_enabled,
    content_enabled,
    current_trace_id,
    log_event,
    record_span_error,
    record_span_input,
    record_span_output,
    reset_thread_id_context,
    set_thread_id_context,
    start_active_span,
)

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


logger = logging.getLogger("ara.core.session")


class TurnRunner:
    """Produces one AG-UI turn and assembles its per-run capabilities."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    # ── Turn production ──────────────────────────────────────────────────────
    #
    # `produce_turn` runs one AG-UI turn in phases over a shared `TurnState` record:
    #   _admit_turn          -> recover, resolve profile, lease the extension generation
    #   _resolve_run_options -> per-run model / reasoning effort / permission mode
    #   _build_run_input     -> `RunAgentInput` + server/client-managed history
    #   _inject_a2ui_action  -> `forwardedProps.a2uiAction` as a user message
    #   _record_submitted_prompt / _pump_events -> journal, persistence, streaming
    #   _finalize_turn       -> release, persist/reconcile, thread status, telemetry

    async def produce_turn(
        self, *, thread_id: str, run_id: str, prompt: UserMessageContent | None,
        resume: list[InterruptDecision] | None, run_input: RunAgentInput | None,
        forwarded_props: dict[str, Any] | None = None,
        codriver: CoDriverContext | None = None,
        token: CancellationToken, queue: asyncio.Queue[BaseEvent | None], lock_wait_ms: float,
    ) -> None:
        rt = self._rt
        with ExitStack() as contexts:
            thread_ctx_token = set_thread_id_context(thread_id)
            contexts.callback(reset_thread_id_context, thread_ctx_token)
            t = TurnState(
                thread_id=thread_id, run_id=run_id, prompt=prompt, resume=resume,
                run_input=run_input, forwarded_props=forwarded_props, token=token, queue=queue,
                codriver=codriver, started_at=monotonic(), agent_name=rt._default_profile.name,
                run_model_label=rt._model_label,
            )
            t.span = contexts.enter_context(start_active_span(
                "ara.core.turn",
                tracer_name="ara.core.session",
                kind="internal",
                attributes={
                    "ara.thread_id": thread_id,
                    "ara.run_id": run_id,
                    "ara.agent": t.agent_name,
                    "ara.model": t.run_model_label,
                    "session.id": thread_id,
                    "gen_ai.conversation.id": thread_id,
                },
            ))
            t.timing = rt._perf.start_turn(
                thread_id, run_id, t.agent_name, t.run_model_label, lock_wait_ms=lock_wait_ms,
            ) if rt._perf.enabled else None
            t.output_chunks = [] if content_enabled() else None
            t.text_roles = {} if t.timing is not None or t.output_chunks is not None else None
            if t.timing is not None:
                contexts.enter_context(t.timing.activate())
            try:
                await self._run_turn(t, contexts)
            except asyncio.CancelledError:
                t.cancelled = True
                cancel_ev = RunFinishedEvent(
                    thread_id=thread_id, run_id=run_id,
                    outcome=RunFinishedCancelledOutcome(),
                )
                rt._record_journal_event(thread_id, cancel_ev, run_id=run_id)
                queue.put_nowait(cancel_ev)
            except Exception as exc:
                self._report_exception(t, exc)
            finally:
                await self._finalize_turn(t)

    async def _run_turn(self, t: TurnState, contexts: ExitStack) -> None:
        rt = self._rt
        ara_props = await self._admit_turn(t, contexts)
        self._resolve_run_options(t, ara_props)
        effective_input, manage_history = self._build_run_input(t)
        effective_input = inject_a2ui_action(effective_input)

        if t.timing is not None and t.history_arg is not None:
            t.timing.set_session_messages_count(len(t.history_arg))
        assert t.profile is not None
        adapter = AraAGUIAdapter(
            agent=t.profile.agent,
            run_input=effective_input,
            include_usage=True,
            ag_ui_version="1.0",
            manage_message_history=manage_history,
        )
        capabilities = rt.runtime_capabilities(
            thread_id=t.thread_id,
            permission_mode=t.run_permission_mode,
            generation=t.active_gen,
            allow_extensions=t.profile.allow_extensions and rt._allow_extensions,
        )
        contexts.enter_context(
            mcp_confirm_defaults(rt._enable_permissions and t.run_permission_mode != "full")
        )
        if t.codriver is not None:
            capabilities.append(t.codriver)
            contexts.enter_context(codriver_activity(t.thread_id, t.codriver.scope_id))
        run_workspace_dir = rt.workspace_for(t.thread_id)
        if rt.project_mode == "chat":
            from ara.core.context_store import sync_uploads_mirror

            await asyncio.to_thread(
                sync_uploads_mirror, rt._profiles.state_for(t.thread_id).canonical_uploads_dir,
                run_workspace_dir / "uploads",
            )
        if rt._step_durability and rt._session_store is not None:
            from pydantic_ai_harness.step_persistence import StepPersistence

            t.run_lock_fd = await asyncio.to_thread(rt._recovery.try_acquire_session_run_lock, t.thread_id)
            t.step_run_id = f"step-{uuid4().hex}"
            capabilities.append(StepPersistence(
                store=rt._new_step_store(t.thread_id), run_id=t.step_run_id, capture_frontier=True,
            ))
        workspace = LocalWorkspaceBackend(run_workspace_dir) if rt._enable_workspace else None

        async def _on_complete(result: Any) -> None:
            # A run that stops to ask for approval has not ended: no outcome to stamp.
            paused = isinstance(getattr(result, "output", None), DeferredToolRequests)
            await self._save_history(t, list(result.all_messages()), None if paused else "completed")

        async def _on_cancel(cancelled: RunCancelled) -> None:
            await self._save_history(
                t,
                cancelled_run_history(
                    cancelled, prompt_id=t.input_msg_id if not effective_input.resume else None,
                ),
                "cancelled",
            )

        input_prompt_text = await self._record_submitted_prompt(t, effective_input)
        record_span_input(t.span, input_prompt_text)
        log_event(
            logger, logging.INFO, "Core turn started", event="turn.start",
            agent=t.agent_name, model=t.run_model_label,
            permission_mode=t.run_permission_mode,
        )
        async for agui_event in adapter.run_stream(
            output_type=[str, DeferredToolRequests],
            message_history=t.history_arg,
            conversation_id=t.thread_id,
            model=t.run_model,
            model_settings=cast(Any, rt._build_run_model_settings(t.run_effort, use_default=False)),
            cancellation_token=t.token,
            capabilities=capabilities or None,
            workspace=workspace,
            on_complete=_on_complete,
            on_cancel=_on_cancel,
        ):
            self._observe_event(t, agui_event)
            if not isinstance(agui_event, JournaledCustomEvent):
                rt._record_journal_event(t.thread_id, agui_event, run_id=t.run_id)
            t.queue.put_nowait(agui_event)
        if t.output_chunks:
            record_span_output(t.span, "".join(t.output_chunks))
        if rt.status_chips():
            chip_ev = rt.status_snapshot_event()
            rt._record_journal_event(t.thread_id, chip_ev, run_id=t.run_id)
            t.queue.put_nowait(chip_ev)

    async def _admit_turn(self, t: TurnState, contexts: ExitStack) -> dict[str, Any]:
        """Recover, resolve the thread profile, lease the generation, and register the active run."""
        rt = self._rt
        if rt._draining:
            raise RuntimeError("Worker is draining.")
        await rt._recovery.reconcile_thread_locked(t.thread_id)
        props = t.run_input.forwarded_props if t.run_input is not None else t.forwarded_props
        if t.codriver is None:
            t.codriver = rt.codriver.resolve(props)
        ara_props = props.get("ara", {}) if isinstance(props, dict) else {}
        ara_props = ara_props if isinstance(ara_props, dict) else {}
        requested_agent = ara_props.get("agent")
        profile = rt._resolve_thread_profile(t.thread_id, requested_agent=requested_agent)
        t.agent_name = profile.name
        if t.span is not None:
            t.span.set_attribute("ara.agent", t.agent_name)
        if t.timing is not None:
            t.timing.agent = t.agent_name
        if rt.is_chats_worker and rt.owned_session(t.thread_id) is None:
            rt.create_session(t.thread_id, agent=t.agent_name)
            profile = rt._resolve_thread_profile(t.thread_id, requested_agent=t.agent_name)
            t.agent_name = profile.name
        t.profile = profile
        await rt.start()
        t.active_gen = rt.plugins.current
        t.active_gen.acquire()
        contexts.enter_context(bind_active_hosts(t.active_gen.hosts_map()))
        contexts.enter_context(active_custom_ui_components(t.active_gen.custom_ui_components))
        raw_client_id = ara_props.get("clientId")
        turn_client_caps = rt.ui_capabilities.resolve_for_turn(
            raw_client_id.strip() if isinstance(raw_client_id, str) and raw_client_id.strip() else None,
            peer_client_ids=[peer.client_id for peer in rt._canvas_presence.peers(t.thread_id)],
        )
        contexts.enter_context(active_client_ui_capabilities(turn_client_caps))
        contexts.enter_context(active_surface_store(rt._canvas.surface_store(t.thread_id)))

        thread_id, run_id = t.thread_id, t.run_id
        rt._active_tokens[thread_id] = t.token
        rt._active_queues[thread_id] = t.queue
        rt._thread_active_runs[thread_id] = run_id
        rt._thread_run_started_at[thread_id] = datetime.now(UTC)
        if client_perf_enabled():
            rt._client_perf_runs[run_id] = (thread_id, current_trace_id())
            rt._client_perf_runs.move_to_end(run_id)
            if len(rt._client_perf_runs) > 256:
                rt._client_perf_runs.popitem(last=False)
        rt._thread_live_events[thread_id] = []
        rt._events.set_thread_status(thread_id, "running", run_id=run_id)
        rt._sessions.record_run_lifecycle(thread_id, None)
        t.resume_entries = (
            t.run_input.resume if t.run_input is not None
            else build_resume_entries(t.resume) if t.resume else None
        )
        pending = rt._thread_interrupt_ended_at.pop(thread_id, None)
        if t.timing is not None and pending is not None:
            ids, ended_at = pending
            if any(entry.interrupt_id in ids for entry in t.resume_entries or ()):
                t.timing.deferred_approval_wait_ms = max(0.0, t.started_at - ended_at) * 1000
        rt._thread_pending_interrupts.pop(thread_id, None)
        return ara_props

    def _resolve_run_options(self, t: TurnState, ara_props: dict[str, Any]) -> None:
        """Per-run model, reasoning effort, and permission mode (`forwardedProps.ara` overrides)."""
        rt = self._rt
        assert t.profile is not None
        raw_model_override = ara_props.get("model")
        t.run_model, t.run_model_label = rt._resolve_run_model(
            str(raw_model_override).strip()
            if isinstance(raw_model_override, str) and raw_model_override.strip()
            else None
        )
        if not raw_model_override and t.run_model is None and t.profile.default_model_label:
            t.run_model_label = t.profile.default_model_label
        t.has_effort_override = "reasoningEffort" in ara_props
        if t.has_effort_override:
            t.run_effort = normalize_reasoning_effort(ara_props.get("reasoningEffort"))
        else:
            t.run_effort = (rt._reasoning_effort if t.profile is rt._default_profile
                            else t.profile.default_reasoning_effort)
        raw_perm = ara_props.get("permissionMode")
        t.run_permission_mode = (
            cast(PermissionMode, raw_perm)
            if raw_perm in ("auto", "full", "read-only")
            else rt._permission_mode
        )
        t.explicit_stateless = bool(ara_props.get("stateless"))

        if t.timing is not None:
            t.timing.model = t.run_model_label
        if t.span is not None:
            t.span.set_attributes({
                "ara.model": t.run_model_label,
                "ara.permission_mode": t.run_permission_mode,
            })

    def _build_run_input(self, t: TurnState) -> tuple[RunAgentInput, Literal["client", "server"]]:
        """Build the effective `RunAgentInput` and choose server- vs client-managed history."""
        rt = self._rt
        thread_id = t.thread_id
        if t.run_input is None:
            resolved_prompt = (
                materialize_non_native_parts(t.prompt, thread_id=thread_id)
                if t.prompt is not None
                else None
            )
            input_messages = (
                [UserMessage(id=f"user-{uuid4().hex[:10]}", role="user", content=resolved_prompt)]
                if resolved_prompt is not None
                else []
            )
            effective_input = RunAgentInput(
                thread_id=thread_id,
                run_id=t.run_id,
                protocol_version="1.0",
                state={},
                messages=input_messages,
                tools=[],
                context=[],
                forwarded_props=dict(t.forwarded_props or {}),
                resume=t.resume_entries,
            )
            t.history_arg = rt.message_history
            return effective_input, "client"
        # Materialize non-model-native binary attachments on the latest user turn
        # (e.g. direct `POST /ag-ui` callers sending `.xlsx` / `.zip`).
        effective_input = t.run_input
        if effective_input.messages:
            msgs_copy = list(effective_input.messages)
            for idx in range(len(msgs_copy) - 1, -1, -1):
                msg = msgs_copy[idx]
                if isinstance(msg, UserMessage):
                    if isinstance(msg.content, list):
                        resolved = materialize_non_native_parts(msg.content, thread_id=thread_id)
                        if resolved != msg.content:
                            msgs_copy[idx] = msg.model_copy(update={"content": resolved})
                            effective_input = effective_input.model_copy(update={"messages": msgs_copy})
                    break
        if t.explicit_stateless:
            t.history_arg = None
            return effective_input, "client"
        canonical = rt._sessions.get_canonical_history(
            thread_id,
            include_pending_calls=bool(effective_input.resume),
        )
        if canonical:
            t.history_arg = canonical
            return effective_input, "server"
        if len(effective_input.messages) <= 1:
            t.history_arg = []
            return effective_input, "server"
        # Brand-new thread carrying a pre-built multi-turn transcript
        # from a stateless external AG-UI caller.
        t.history_arg = None
        return effective_input, "client"

    async def _save_history(self, t: TurnState, msgs: list[ModelMessage], run_outcome: RunOutcome | None) -> None:
        """`on_complete` / `on_cancel`: cache, checkpoint Canvas, and persist the turn's history."""
        rt = self._rt
        thread_id = t.thread_id
        if t.timing is not None:
            t.timing.set_session_messages_count(len(msgs))
        rt._thread_histories[thread_id] = msgs
        if t.run_input is None and rt._thread_id == thread_id:
            rt.message_history = msgs
        if thread_id in rt._thread_surfaces:
            turns = list_user_turns(msgs)
            turn_idx = max(0, len(turns) - 1) if turns else 0
            async with rt._canvas.surface_lock(thread_id):
                cur_s = rt._thread_surfaces.get(thread_id)
                if cur_s is not None and (cur_s.surfaces or cur_s.canvas_rev > 0):
                    cp_state = cur_s.record_turn_checkpoint(turn_idx)
                    await rt._commit_surface_state(thread_id, cp_state)
        if rt._session_store is not None:
            await asyncio.to_thread(
                rt.save_session,
                messages=msgs,
                thread_id=thread_id,
                model=t.run_model_label,
                reasoning_effort=t.run_effort,
                use_default_effort=not t.has_effort_override,
                run_outcome=run_outcome,
                agent_name=t.agent_name,
                clear_active_step=True,
            )
            t.stamped_outcome = run_outcome
        t.saved_during_run = True

    async def _record_submitted_prompt(self, t: TurnState, effective_input: RunAgentInput) -> str:
        """Journal `ara.user.submitted` and persist the prompt before streaming starts."""
        rt = self._rt
        thread_id, run_id = t.thread_id, t.run_id
        input_content: UserMessageContent | None = t.prompt
        if effective_input.messages:
            for msg in reversed(effective_input.messages):
                if getattr(msg, "role", None) == "user":
                    msg_content = getattr(msg, "content", None)
                    if content_has_payload(msg_content):
                        input_content = msg_content
                        t.input_msg_id = str(getattr(msg, "id", "") or "") or None
                        break
        input_prompt_text = extract_text_from_content(input_content, include_attachment_fallback=True)
        if content_has_payload(input_content) and not effective_input.resume:
            wire_content: Any = (
                [p.model_dump(mode="json", by_alias=True, exclude_none=True) for p in input_content]
                if isinstance(input_content, list)
                else input_content
            )
            rt._record_journal_event(
                thread_id,
                CustomEvent(
                    name=USER_SUBMITTED_EVENT_NAME,
                    value={
                        "threadId": thread_id,
                        "runId": run_id,
                        "messageId": t.input_msg_id,
                        "content": wire_content,
                    },
                ),
                run_id=run_id,
            )
            # Keep in-memory thread history pinned to committed pre-turn messages during the
            # active run (so mid-run snapshots never duplicate `ara.user.submitted`), while
            # writing the submitted prompt to disk so mid-turn errors or restarts never lose it.
            committed_before_turn = list(t.history_arg or ())
            rt._thread_histories.setdefault(thread_id, list(committed_before_turn))
            from pydantic_ai.messages import ModelRequest, UserPromptPart

            accepted_content = (
                agui_content_to_user_content(input_content)
                if isinstance(input_content, list) else input_content
            )
            if accepted_content:
                t.pending_turn_messages = [
                    *committed_before_turn,
                    ModelRequest(parts=[UserPromptPart(content=accepted_content)]),
                ]
        if rt._session_store is not None and (t.step_run_id or t.pending_turn_messages is not None):
            started_summary = await asyncio.to_thread(
                rt._sessions.ensure_session_persisted_for_prompt, thread_id, input_prompt_text,
                model=t.run_model_label, reasoning_effort=t.run_effort, use_default_effort=False,
                existing_messages=list(t.history_arg or ()), pending_messages=t.pending_turn_messages,
                agent_name=t.agent_name,
                active_step=(t.step_run_id, rt._runtime_id, datetime.now(UTC)) if t.step_run_id else None,
            )
            if started_summary is not None:
                rt._sessions.broadcast_session_updated(started_summary)
        return input_prompt_text

    def _observe_event(self, t: TurnState, agui_event: BaseEvent) -> None:
        """Per-event bookkeeping: first event/token timing, output capture, tool calls, outcomes."""
        timing, span = t.timing, t.span
        if timing is not None and timing.first_event_ms is None and not isinstance(
            agui_event, TURN_NON_PROGRESS_EVENTS
        ):
            elapsed = timing.mark_first_event()
            if span is not None:
                span.add_event("first_event", {"ara.elapsed_ms": elapsed})
        if t.text_roles is not None:
            observe_text(t, agui_event)
        if (
            timing is not None
            and isinstance(agui_event, (ToolCallStartEvent, ToolCallChunkEvent))
            and agui_event.subagent_run_id is None
        ):
            timing.record_tool_call(agui_event.tool_call_id)
        if isinstance(agui_event, RunErrorEvent):
            t.error = True
            report_run_error(t, agui_event)
        elif isinstance(agui_event, RunFinishedEvent):
            if isinstance(agui_event.outcome, RunFinishedCancelledOutcome):
                t.cancelled = True
            elif isinstance(agui_event.outcome, RunFinishedInterruptOutcome):
                t.interrupted = True
                t.interrupts = agui_event.outcome.interrupts

    def _report_exception(self, t: TurnState, exc: Exception) -> None:
        rt = self._rt
        t.error = True
        err_type, err_code, http_status = classify_run_error(str(exc), exc=exc)
        record_span_error(t.span, str(exc), error_type=err_type or type(exc).__name__)
        err_detail = f"Core turn raised {type(exc).__name__}"
        if http_status is not None and not content_enabled():
            err_detail += f" (HTTP {http_status})"
        if content_enabled():
            err_detail += f": {exc}"
        log_event(
            logger,
            logging.ERROR,
            err_detail,
            event="turn.exception",
            model=t.run_model_label,
            error_type=type(exc).__name__,
            error_code=err_code,
            http_status=http_status,
            outcome="error",
        )
        err_ev = RunErrorEvent(message=str(exc))
        rt._record_journal_event(t.thread_id, err_ev, run_id=t.run_id)
        t.queue.put_nowait(err_ev)

    async def _finalize_turn(self, t: TurnState) -> None:
        """Release the generation, settle durable state, publish final status, and finish telemetry."""
        rt = self._rt
        thread_id, run_id = t.thread_id, t.run_id
        if t.active_gen is not None:
            with anyio.CancelScope(shield=True):
                t.active_gen.release()
        outcome: Outcome = (
            "error" if t.error else "cancelled" if t.cancelled
            else "interrupt" if t.interrupted else "ok"
        )
        if t.step_run_id is not None and not t.saved_during_run:
            try:
                with anyio.CancelScope(shield=True):
                    if t.cancelled:
                        rt.save_session(
                            messages=t.pending_turn_messages or list(t.history_arg or ()),
                            thread_id=thread_id, model=t.run_model_label, agent_name=t.agent_name,
                            run_outcome="cancelled", clear_active_step=True,
                        )
                    elif t.error:
                        await rt._recovery.reconcile_thread_locked(thread_id, live_failure=True)
            except Exception:
                logger.exception("Could not finalize step history for %s", thread_id)
        rt._recovery.release_session_run_lock(t.run_lock_fd)
        if (
            not (t.step_run_id is not None and not t.saved_during_run)
            and outcome == "error"
            and not t.saved_during_run
            and t.pending_turn_messages is not None
        ):
            rt._thread_histories[thread_id] = list(t.pending_turn_messages)
            if t.run_input is None and rt._thread_id == thread_id:
                rt.message_history = list(t.pending_turn_messages)
        final_status: ThreadStatus = "idle"
        if outcome == "error":
            final_status = "error"
        elif outcome == "interrupt":
            final_status = "needs_approval"
            rt._thread_pending_interrupts[thread_id] = [
                item.model_dump(mode="json", by_alias=True)
                if hasattr(item, "model_dump")
                else dict(item)
                for item in t.interrupts
            ]
            rt._thread_interrupt_ended_at[thread_id] = (
                {item.id for item in t.interrupts}, monotonic(),
            )
        if rt._active_tokens.get(thread_id) is t.token:
            rt._active_tokens.pop(thread_id, None)
        if rt._active_queues.get(thread_id) is t.queue:
            rt._active_queues.pop(thread_id, None)
        if rt._thread_active_runs.get(thread_id) == run_id:
            rt._thread_active_runs.pop(thread_id, None)
            rt._thread_run_started_at.pop(thread_id, None)
            rt._thread_live_events.pop(thread_id, None)
            rt._events.set_thread_status(thread_id, final_status, run_id=run_id)
            run_outcome: RunOutcome = (
                "completed" if outcome == "ok"
                else "failed" if outcome == "error" else "cancelled"
            )
            # Paused for approval: the run has not ended. Otherwise stamp it here only
            # when the turn's save did not (errors, or nothing was saved).
            if outcome != "interrupt" and t.stamped_outcome != run_outcome:
                rt._sessions.record_run_lifecycle(thread_id, run_outcome)
        finish_turn(
            rt._perf, t.timing, t.span, outcome,
            started_at=t.started_at, run_id=run_id, model=t.run_model_label,
        )
