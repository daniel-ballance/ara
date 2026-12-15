"""Thread run orchestration: per-thread locks, detached runs, cancellation, and AG-UI streaming."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing, nullcontext
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from ag_ui.core import (
    BaseEvent,
    InputContent,
    ResumeEntry,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    UserMessage,
)
from pydantic_ai import CancellationToken
from pydantic_ai_harness.ask_user import AskUserResponse
from pydantic_ai_harness.permissions import PermissionMode

from ara.core.attachments import (
    UserMessageContent,
    content_has_payload,
    materialize_non_native_parts,
)
from ara.core.runtime.types import InterruptDecision, monotonic
from ara.telemetry import root_trace_context

if TYPE_CHECKING:
    from ara.core.runtime.codriver import CoDriverContext
    from ara.core.session import AraRuntime


def _build_ara_props(
    *,
    agent: str | None,
    model: str | None,
    reasoning_effort: str | None,
    permission_mode: PermissionMode | None,
    client_id: str | None,
) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if agent:
        props["agent"] = agent
    if model:
        props["model"] = model
    if reasoning_effort is not None:
        props["reasoningEffort"] = reasoning_effort
    if permission_mode is not None:
        props["permissionMode"] = permission_mode
    if client_id:
        props["clientId"] = client_id
    return props


class ThreadRuns:
    """Per-thread run locks, detached server-owned runs, cancellation, and `stream_run`."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def lock_for_thread(self, thread_id: str) -> asyncio.Lock:
        rt = self._rt
        lock = rt._thread_locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            rt._thread_locks[thread_id] = lock
        return lock

    def is_thread_running(self, thread_id: str) -> bool:
        rt = self._rt
        lock = rt._thread_locks.get(thread_id)
        return bool(lock is not None and lock.locked())

    def start_thread_run(
        self,
        thread_id: str,
        *,
        prompt: str | None = None,
        content: Sequence[InputContent] | None = None,
        run_id: str | None = None,
        message_id: str | None = None,
        resume: Sequence[ResumeEntry] | None = None,
        a2ui_action: dict[str, Any] | None = None,
        run_input: RunAgentInput | None = None,
        model: str | None = None,
        agent: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: PermissionMode | None = None,
        queue_mode: Literal["steer", "followUp"] | None = None,
        client_id: str | None = None,
    ) -> dict[str, Any]:
        """Launch a server-owned detached run for `thread_id` (survives client disconnect)."""
        rt = self._rt
        if rt._draining:
            raise RuntimeError("Worker is draining.")
        if run_id is not None:
            response = rt._detached_run_responses.get(thread_id)
            if response is not None and response["runId"] == run_id:
                return dict(response)
            if rt._thread_active_runs.get(thread_id) == run_id:
                return {
                    "threadId": thread_id, "runId": run_id, "seq": rt.last_seq,
                    "status": "running", "queued": False,
                }
        user_payload: UserMessageContent | None = (
            list(content) if content is not None else prompt
        )
        if self.is_thread_running(thread_id) or (
            thread_id in rt._detached_run_tasks
            and not rt._detached_run_tasks[thread_id].done()
        ):
            if content_has_payload(user_payload) and queue_mode in ("steer", "followUp"):
                entry = rt.enqueue_prompt(
                    thread_id,
                    prompt or "",
                    kind=queue_mode,
                    content=list(content) if content is not None else None,
                )
                return {
                    "threadId": thread_id,
                    "queued": True,
                    "entry": entry.model_dump(mode="json", by_alias=True),
                    "status": rt.thread_status(thread_id),
                }
            raise RuntimeError(f"Thread {thread_id} already has an active run.")

        run_id = run_input.run_id if run_input is not None else (run_id or str(uuid4()))
        ara_props = _build_ara_props(
            agent=agent, model=model, reasoning_effort=reasoning_effort,
            permission_mode=permission_mode, client_id=client_id,
        )

        if run_input is not None:
            initial_input = run_input
        else:
            resolved_payload = (
                materialize_non_native_parts(user_payload, thread_id=thread_id)
                if user_payload is not None
                else None
            )
            msgs = (
                [
                    UserMessage(
                        id=message_id or f"user-{uuid4().hex[:10]}",
                        role="user",
                        content=resolved_payload,
                    )
                ]
                if resolved_payload is not None
                else []
            )
            fwd_props: dict[str, Any] = {}
            if ara_props:
                fwd_props["ara"] = ara_props
            if a2ui_action is not None:
                fwd_props["a2uiAction"] = dict(a2ui_action)
            initial_input = RunAgentInput(
                thread_id=thread_id,
                run_id=run_id,
                protocol_version="1.0",
                state={},
                messages=msgs,
                tools=[],
                context=[],
                forwarded_props=fwd_props,
                resume=list(resume) if resume else None,
            )

        async def _driver() -> None:
            current_input: RunAgentInput | None = initial_input
            try:
                while current_input is not None:
                    saw_error = False
                    saw_cancelled = False
                    saw_interrupt = False
                    trace_context = nullcontext() if current_input is initial_input else root_trace_context()
                    with trace_context:
                        async with aclosing(rt.stream_run(run_input=current_input)) as events:
                            async for ev in events:
                                if isinstance(ev, RunErrorEvent):
                                    saw_error = True
                                elif isinstance(ev, RunFinishedEvent):
                                    if isinstance(ev.outcome, RunFinishedCancelledOutcome):
                                        saw_cancelled = True
                                    elif isinstance(ev.outcome, RunFinishedInterruptOutcome):
                                        saw_interrupt = True
                    if saw_error or saw_cancelled or saw_interrupt:
                        break
                    next_item = rt._pop_next_queued_prompt(thread_id)
                    if next_item is None:
                        break
                    next_run_id = str(uuid4())
                    next_content: UserMessageContent = (
                        materialize_non_native_parts(next_item.content, thread_id=thread_id)
                        if next_item.content
                        else next_item.text
                    )
                    current_input = RunAgentInput(
                        thread_id=thread_id,
                        run_id=next_run_id,
                        protocol_version="1.0",
                        state={},
                        messages=[
                            UserMessage(
                                id=f"user-{next_item.id}",
                                role="user",
                                content=next_content,
                            )
                        ],
                        tools=[],
                        context=[],
                        forwarded_props={"ara": ara_props} if ara_props else {},
                        resume=None,
                    )
            finally:
                if rt._detached_run_tasks.get(thread_id) is asyncio.current_task():
                    rt._detached_run_tasks.pop(thread_id, None)
                    rt._detached_run_responses.pop(thread_id, None)

        task = asyncio.create_task(_driver(), name=f"ara-detached-{thread_id[:8]}")
        rt._detached_run_tasks[thread_id] = task
        response = {
            "threadId": thread_id,
            "runId": run_id,
            "seq": rt.last_seq,
            "status": "running",
            "queued": False,
        }
        rt._detached_run_responses[thread_id] = response
        return dict(response)

    async def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        run_input: RunAgentInput | None = None,
        forwarded_props: dict[str, Any] | None = None,
        codriver: CoDriverContext | None = None,
    ) -> AsyncGenerator[BaseEvent]:
        """Run one turn through `AraAGUIAdapter` and yield AG-UI 1.0 `BaseEvent`s.

        Runs on distinct `thread_id`s execute concurrently; runs targeting the
        same `thread_id` are serialized via a per-thread lock.

        For HTTP / AG-UI callers (`run_input is not None`), Ara manages canonical
        Pydantic AI `ModelMessage` history on the server (`manage_message_history='server'`)
        unless `forwardedProps.ara.stateless` is True (or a brand-new thread receives
        a multi-turn stateless transcript). This preserves provider-native items
        (encrypted reasoning, tool call item IDs, capability-framed memory snapshots)
        across turns so prompt caching stays intact.
        """
        rt = self._rt
        run_id = run_input.run_id if run_input is not None else str(uuid4())
        thread_id = run_input.thread_id if run_input is not None else rt._thread_id
        thread_lock = self.lock_for_thread(thread_id)
        rt._thread_lock_users[thread_id] = rt._thread_lock_users.get(thread_id, 0) + 1
        measure = rt._perf.enabled
        waiting_since = monotonic() if measure else 0.0
        try:
            async with thread_lock:
                lock_wait_ms = (monotonic() - waiting_since) * 1000 if measure else 0.0
                token = CancellationToken()
                queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()

                producer_task = asyncio.create_task(
                    rt._produce_turn(
                        thread_id=thread_id, run_id=run_id, prompt=prompt, resume=resume,
                        run_input=run_input, forwarded_props=forwarded_props, codriver=codriver,
                        token=token, queue=queue, lock_wait_ms=lock_wait_ms,
                    ),
                    name=f"ara-core-run-{run_id[:8]}",
                )
                rt._producer_tasks.add(producer_task)

                def producer_done(task: asyncio.Task[None]) -> None:
                    rt._producer_tasks.discard(task)
                    queue.put_nowait(None)

                producer_task.add_done_callback(producer_done)
                try:
                    while (item := await queue.get()) is not None:
                        yield item
                finally:
                    if not producer_task.done():
                        token.cancel()
                        producer_task.cancel()
                    try:
                        await producer_task
                    except asyncio.CancelledError:
                        if rt._thread_status.get(thread_id) == "running":
                            rt._events.set_thread_status(thread_id, "idle", run_id=run_id)
        finally:
            users = rt._thread_lock_users[thread_id] - 1
            if users:
                rt._thread_lock_users[thread_id] = users
            else:
                del rt._thread_lock_users[thread_id]
                rt._thread_locks.pop(thread_id, None)

    def cancel(self, *, thread_id: str | None = None) -> None:
        rt = self._rt
        if thread_id is not None:
            tok = rt._active_tokens.get(thread_id)
            if tok is not None:
                tok.cancel()
            for req_id, (owner_tid, fut) in list(rt._pending_ask_futures.items()):
                if owner_tid == thread_id:
                    if not fut.done():
                        fut.set_result(AskUserResponse(cancelled=True))
                    rt._pending_ask_futures.pop(req_id, None)
            return

        for tok in list(rt._active_tokens.values()):
            tok.cancel()
        for req_id, (_owner_tid, fut) in list(rt._pending_ask_futures.items()):
            if not fut.done():
                fut.set_result(AskUserResponse(cancelled=True))
            rt._pending_ask_futures.pop(req_id, None)

    def is_active_run(self, thread_id: str, run_id: str) -> bool:
        rt = self._rt
        return rt._thread_active_runs.get(thread_id) == run_id

    def verify_and_consume_client_run(self, run_id: str, thread_id: str, trace_id: str) -> bool:
        rt = self._rt
        recorded = rt._client_perf_runs.get(run_id)
        if recorded is None or recorded[0] != thread_id:
            return False
        if recorded[1] is not None and recorded[1] != trace_id:
            return False
        del rt._client_perf_runs[run_id]
        return True

    async def wait_for_detached_runs(self, thread_id: str | None = None) -> None:
        """Await currently active detached run task(s) (used by shutdown and tests)."""
        rt = self._rt
        if thread_id is not None:
            task = rt._detached_run_tasks.get(thread_id)
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
            return
        tasks = list(rt._detached_run_tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self, current_task: asyncio.Task[Any] | None) -> None:
        """Cancel and await detached runs and in-flight turn producers (runtime `aclose`)."""
        rt = self._rt
        for task in list(rt._detached_run_tasks.values()):
            if not task.done():
                task.cancel()
        if rt._detached_run_tasks:
            await asyncio.gather(*rt._detached_run_tasks.values(), return_exceptions=True)
            rt._detached_run_tasks.clear()
            rt._detached_run_responses.clear()
        producers = rt._producer_tasks - {current_task}
        for task in producers:
            if not task.done():
                task.cancel()
        if producers:
            await asyncio.gather(*producers, return_exceptions=True)
