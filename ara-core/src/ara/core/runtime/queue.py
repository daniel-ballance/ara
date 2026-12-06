"""Per-thread prompt queue (`steer` mid-run / `followUp` post-turn) and the steering hook."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from ag_ui.core import CustomEvent, InputContent
from pydantic_ai.capabilities import Hooks

from ara.core.attachments import (
    agui_content_to_user_content,
    content_has_payload,
    extract_text_from_content,
    materialize_non_native_parts,
)
from ara.core.protocol import QUEUE_UPDATED_EVENT_NAME, STEER_DELIVERED_EVENT_NAME
from ara.core.runtime.types import QueuedPrompt

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class PromptQueue:
    """Per-thread queued prompts, mid-run steering delivery, and single-owner extension prompt dispatch."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt
        self._queues: dict[str, list[QueuedPrompt]] = {}

    def has_pending(self) -> bool:
        """True while any thread still has a queued prompt (worker quiescence check)."""
        return any(self._queues.values())

    def drop_thread(self, thread_id: str) -> None:
        """Forget every queued prompt for a deleted thread."""
        self._queues.pop(thread_id, None)

    def list_queue(self, thread_id: str) -> list[QueuedPrompt]:
        return list(self._queues.get(thread_id, ()))

    def emit_queue_updated(self, thread_id: str) -> None:
        rt = self._rt
        ev = CustomEvent(
            name=QUEUE_UPDATED_EVENT_NAME,
            value={
                "threadId": thread_id,
                "queue": [q.model_dump(mode="json") for q in rt.list_queue(thread_id)],
            },
        )
        rt._record_journal_event(thread_id, ev)
        rt.publish_event(ev, thread_id=thread_id)

    def enqueue_prompt(
        self,
        thread_id: str,
        text: str = "",
        *,
        kind: Literal["steer", "followUp"] = "followUp",
        attachments: Sequence[str] | None = None,
        content: Sequence[InputContent] | None = None,
    ) -> QueuedPrompt:
        content_list = list(content) if content is not None else None
        cleaned = text.strip()
        if not cleaned and content_list is not None:
            cleaned = extract_text_from_content(content_list, include_attachment_fallback=True).strip()
        if not cleaned and not content_has_payload(content_list):
            raise ValueError("Queued prompt text cannot be empty.")
        entry = QueuedPrompt(
            text=cleaned,
            kind=kind,
            attachments=list(attachments or ()),
            content=content_list,
        )
        self._queues.setdefault(thread_id, []).append(entry)
        self.emit_queue_updated(thread_id)
        return entry

    def update_queued_prompt(
        self,
        thread_id: str,
        entry_id: str,
        *,
        text: str | None = None,
        kind: Literal["steer", "followUp"] | None = None,
    ) -> QueuedPrompt | None:
        items = self._queues.get(thread_id)
        if not items:
            return None
        for idx, item in enumerate(items):
            if item.id == entry_id:
                updates: dict[str, Any] = {}
                if text is not None:
                    cleaned = text.strip()
                    if not cleaned:
                        raise ValueError("Queued prompt text cannot be empty.")
                    updates["text"] = cleaned
                if kind is not None:
                    updates["kind"] = kind
                updated = item.model_copy(update=updates)
                items[idx] = updated
                self.emit_queue_updated(thread_id)
                return updated
        return None

    def delete_queued_prompt(self, thread_id: str, entry_id: str) -> bool:
        items = self._queues.get(thread_id)
        if not items:
            return False
        before = len(items)
        items[:] = [item for item in items if item.id != entry_id]
        if len(items) != before:
            if not items:
                self._queues.pop(thread_id, None)
            self.emit_queue_updated(thread_id)
            return True
        return False

    def pop_steer_prompts(self, thread_id: str) -> list[QueuedPrompt]:
        items = self._queues.get(thread_id)
        if not items:
            return []
        steers = [item for item in items if item.kind == "steer"]
        if not steers:
            return []
        remaining = [item for item in items if item.kind != "steer"]
        if remaining:
            self._queues[thread_id] = remaining
        else:
            self._queues.pop(thread_id, None)
        self.emit_queue_updated(thread_id)
        return steers

    def pop_next_queued_prompt(self, thread_id: str) -> QueuedPrompt | None:
        items = self._queues.get(thread_id)
        if not items:
            return None
        entry = items.pop(0)
        if not items:
            self._queues.pop(thread_id, None)
        self.emit_queue_updated(thread_id)
        return entry

    def build_steering_hook(self, thread_id: str) -> Hooks[Any]:
        """Drain `kind='steer'` queued prompts mid-run via `RunContext.enqueue(priority='asap')`."""
        rt = self._rt

        def _drain(ctx: Any) -> None:
            steers = self.pop_steer_prompts(thread_id)
            for item in steers:
                ev_value: dict[str, Any] = {"threadId": thread_id, "id": item.id, "text": item.text}
                if item.content:
                    resolved = materialize_non_native_parts(item.content, thread_id=thread_id)
                    user_items = agui_content_to_user_content(resolved)
                    if user_items:
                        ctx.enqueue(*user_items, priority="asap")
                    else:
                        ctx.enqueue(item.text, priority="asap")
                    if isinstance(resolved, list):
                        ev_value["content"] = [
                            p.model_dump(mode="json", by_alias=True, exclude_none=True)
                            for p in resolved
                        ]
                else:
                    ctx.enqueue(item.text, priority="asap")
                ev = CustomEvent(
                    name=STEER_DELIVERED_EVENT_NAME,
                    value=ev_value,
                )
                rt._record_journal_event(thread_id, ev)
                rt.publish_event(ev, thread_id=thread_id)

        async def _before_model(ctx: Any, request_context: Any) -> Any:
            _drain(ctx)
            return request_context

        async def _after_tool(
            ctx: Any, *, call: Any, tool_def: Any, args: Any, result: Any
        ) -> Any:
            del call, tool_def, args
            _drain(ctx)
            return result

        return Hooks(
            before_model_request=_before_model,
            after_tool_execute=_after_tool,
            id=f"ara_steering_{thread_id[:8]}",
        )

    async def dispatch_extension_prompt(
        self, prompt: str, *, thread_id: str | None = None
    ) -> None:
        """Single-owner prompt submission for extensions (commands, actions, and MCP push wakes)."""
        rt = self._rt
        target_tid = thread_id or rt._thread_id
        # If an interactive client (local or remote TUI) owns `target_tid`, let it submit once.
        if rt._wakeup_listeners and rt.trigger_wakeup(prompt, thread_id=target_tid):
            return
        if rt._runs.is_thread_running(target_tid):
            rt.enqueue_prompt(target_tid, prompt, kind="followUp")
        else:
            rt.start_thread_run(target_tid, prompt=prompt)
