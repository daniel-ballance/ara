"""AskUser questions and nested tool approvals routed to interactive clients."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ag_ui.core import BaseEvent, CustomEvent
from pydantic_ai_harness.ask_user import AskUserAnswer, AskUserRequest, AskUserResponse
from pydantic_ai_harness.permissions import PermissionDecision, PermissionRequest

from ara.core.protocol import ASK_USER_EVENT_NAME, ASK_USER_RESOLVED_EVENT_NAME
from ara.core.runtime.types import (
    _ACTIVE_STREAM_VAR,
    AskUserOption,
    AskUserPrompt,
    AskUserQuestion,
)

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class AskUserBroker:
    """Pending AskUser futures, client answers, and nested-call approvals."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def answer_ask_user(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> bool:
        rt = self._rt
        entry = rt._pending_ask_futures.pop(request_id, None)
        if entry is None:
            return False
        _owner_tid, fut = entry
        if fut.done():
            return False
        if cancelled:
            fut.set_result(AskUserResponse(cancelled=True))
            return True
        custom = custom_answers or {}
        headers = list(dict.fromkeys([*answers.keys(), *custom.keys()]))
        response_answers = tuple(
            AskUserAnswer(
                header=header,
                selected=tuple(answers.get(header, ())),
                custom_answer=custom.get(header) or None,
            )
            for header in headers
        )
        fut.set_result(AskUserResponse(answers=response_answers))
        return True

    async def ask(
        self, request: AskUserRequest, *, thread_id: str | None = None
    ) -> AskUserResponse:
        prompt = AskUserPrompt(
            request_id=request.id,
            questions=[
                AskUserQuestion(
                    header=q.header,
                    question=q.question,
                    options=[
                        AskUserOption(label=opt.label, description=opt.description)
                        for opt in q.options
                    ],
                    multi_select=q.multi_select,
                )
                for q in request.questions
            ],
        )
        return await self.wait_for_answer(prompt, thread_id)

    async def wait_for_answer(
        self, prompt: AskUserPrompt, thread_id: str | None
    ) -> AskUserResponse:
        rt = self._rt
        if not rt._enable_ask_user:
            return AskUserResponse(cancelled=True)
        fut: asyncio.Future[AskUserResponse] = asyncio.get_running_loop().create_future()
        rt._pending_ask_futures[prompt.request_id] = (thread_id, fut)
        thread_payload = {"threadId": thread_id} if thread_id is not None else {}
        prompt_payload = prompt.model_dump(mode="json", exclude_unset=True) | thread_payload
        turn = rt._perf.turn_for_thread(thread_id) if thread_id is not None else None
        end_wait = turn.begin_human_wait() if turn is not None else None

        def _emit_ask(ev: BaseEvent) -> None:
            stream = _ACTIVE_STREAM_VAR.get()
            if stream is not None and (stream[0] is None or thread_id == stream[0]):
                stream[1].put_nowait(ev)
                return
            rt.publish_event(ev, thread_id=thread_id)

        try:
            if thread_id is not None:
                rt._thread_pending_ask[thread_id] = prompt_payload
                rt._events.set_thread_status(thread_id, rt.thread_status(thread_id))
            ask_event = CustomEvent(
                name=ASK_USER_EVENT_NAME,
                value=prompt_payload,
            )
            if thread_id is not None:
                rt._record_journal_event(thread_id, ask_event)
            _emit_ask(ask_event)
            return await asyncio.wait_for(fut, timeout=rt._ask_user_timeout)
        except TimeoutError:
            return AskUserResponse(cancelled=True)
        finally:
            if end_wait is not None:
                end_wait()
            rt._pending_ask_futures.pop(prompt.request_id, None)
            resolved = CustomEvent(
                name=ASK_USER_RESOLVED_EVENT_NAME, value={"request_id": prompt.request_id, **thread_payload}
            )
            if thread_id is not None:
                if rt._thread_pending_ask.get(thread_id) is prompt_payload:
                    rt._thread_pending_ask.pop(thread_id)
                rt._record_journal_event(thread_id, resolved)
                # Always restore status (including `"idle"` for idle-thread command/action asks).
                rt._events.set_thread_status(thread_id, rt.thread_status(thread_id))
            _emit_ask(resolved)

    async def approve_nested_call(
        self, request: PermissionRequest, thread_id: str | None
    ) -> PermissionDecision:
        call = request.call
        question = AskUserQuestion(
            header="Approval",
            question=f"Approve {call.tool_name}({call.args_as_json_str()})?",
            options=[AskUserOption(label="Deny"), AskUserOption(label="Approve")],
        )
        response = await self.wait_for_answer(
            AskUserPrompt(request_id=str(uuid4()), approval_tool=call.tool_name, questions=[question]),
            thread_id,
        )
        answer = next((a for a in response.answers if a.header == question.header), None)
        return PermissionDecision(
            approved=bool(not response.cancelled and answer and answer.selected == ("Approve",)),
            reason=answer.custom_answer if answer else None,
        )

    async def approve_mcp_policy_call(
        self,
        call: Any,
        meta: Mapping[str, Any],
        *,
        thread_id: str | None,
    ) -> PermissionDecision:
        args_str = call.args_as_json_str()
        if len(args_str) > 400:
            args_str = args_str[:397] + "..."
        reason = str(meta.get("reason") or "").strip()
        prefix = "Destructive MCP action: " if meta.get("destructive") else ""
        detail = f"{prefix}Approve `{call.tool_name}({args_str})`?"
        if reason:
            detail = f"{detail} ({reason})"
        question = AskUserQuestion(
            header="MCP Approval",
            question=detail,
            options=[AskUserOption(label="Deny"), AskUserOption(label="Approve")],
        )
        response = await self.wait_for_answer(
            AskUserPrompt(request_id=str(uuid4()), approval_tool=call.tool_name, questions=[question]),
            thread_id,
        )
        answer = next((a for a in response.answers if a.header == question.header), None)
        return PermissionDecision(
            approved=bool(not response.cancelled and answer and answer.selected == ("Approve",)),
            reason=answer.custom_answer if answer else None,
        )
