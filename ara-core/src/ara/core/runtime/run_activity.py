"""Project run lifecycle events without exposing prompts, summaries or tool arguments."""

from time import time_ns
from uuid import uuid4

from ag_ui.core import CustomEvent
from pydantic_ai.in_flight import InFlightWorkEvent
from pydantic_ai.messages import CompactionEndEvent, CompactionStartEvent
from pydantic_ai.ui import NativeEvent

from ara.core.protocol import NOTICE_EVENT_NAME
from ara.perf import current_turn

_REASONS = {
    "threshold": "context threshold reached",
    "model_requested": "requested by the model",
    "context_overflow": "context window exceeded",
    "cache_expiry": "cache expired",
    "model_switch": "model changed",
    "manual": "requested by the user",
}


def _notice(code: str, text: str, **details: str | int | None) -> CustomEvent:
    return CustomEvent(
        name=NOTICE_EVENT_NAME,
        timestamp=time_ns() // 1_000_000,
        value={"id": uuid4().hex, "code": code, "text": text, **details},
    )


def run_activity(event: NativeEvent) -> CustomEvent | None:
    if isinstance(event, CompactionStartEvent):
        # A cancelled or declined request has no matching end event.
        reason = _REASONS.get(event.reason, "requested by the agent")
        return _notice(
            "compaction_requested", f"Context compaction requested ({reason}).",
            messagesBefore=event.messages_before, tokensBefore=event.tokens_before,
        )
    if isinstance(event, CompactionEndEvent):
        record = event.record
        handler = record.handler.replace("_", " ")
        text = f"Compacted context using {handler} ({record.messages_before} → {record.messages_after} messages)."
        if event.summary_tokens is not None:
            text += f" Summary used {event.summary_tokens:,} output tokens."
        return _notice(
            "compaction_completed", text, handler=record.handler, messagesBefore=record.messages_before,
            messagesAfter=record.messages_after, tokensBefore=event.tokens_before, summaryTokens=event.summary_tokens,
        )
    if isinstance(event, InFlightWorkEvent):
        if turn := current_turn():
            turn.in_flight_peak = max(turn.in_flight_peak, event.live)
        if event.phase == "started" and any(work.on_end == "drain" for work in event.work):
            return _notice(
                "work_started", f"Background work started ({event.live} active).", live=event.live,
            )
        if event.phase == "draining":
            count = len(event.work)
            return _notice(
                "work_draining", f"Waiting for {count} background {'task' if count == 1 else 'tasks'} to finish.",
                waiting=count, live=event.live,
            )
        if event.phase == "drained":
            return _notice("work_drained", "Finished waiting for background work.", live=event.live)
    return None
