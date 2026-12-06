"""SSE event stream parser, background `/events` consumer, and remote AG-UI history recorder."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlsplit

from ag_ui.core import (
    AssistantMessage,
    BaseEvent,
    Event,
    FunctionCall,
    MessagesSnapshotEvent,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCall,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
    ToolMessage,
)
from pydantic import TypeAdapter

from ara.core.protocol import WAKEUP_EVENT_NAME
from ara.telemetry import (
    inject_trace_headers,
    log_event,
    record_span_cancelled,
    record_span_error,
    record_span_ok,
    start_active_span,
)

_AGUI_EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
# Large multimodal MESSAGES_SNAPSHOT SSE lines can exceed httpx2 2.18's 1 MiB default.
_MAX_SSE_LINE_LENGTH = 32 * 1024 * 1024
logger = logging.getLogger("ara.tui.transport")


def _iter_response_lines(response: Any) -> AsyncIterator[str]:
    """Iterate SSE response lines with a generous line ceiling (fallback for test doubles)."""
    try:
        return response.aiter_lines(max_line_length=_MAX_SSE_LINE_LENGTH)
    except TypeError:
        return response.aiter_lines()


async def iter_sse_payloads(response: Any) -> AsyncIterator[str]:
    """Yield each complete SSE data payload."""
    data_lines: list[str] = []
    async for raw_line in _iter_response_lines(response):
        line = raw_line.rstrip("\r")
        if not line:
            if data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines.clear()
                if payload and payload != "[DONE]":
                    yield payload
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    if data_lines:
        payload = "\n".join(data_lines).strip()
        if payload and payload != "[DONE]":
            yield payload


async def iter_sse_events(response: Any) -> AsyncIterator[BaseEvent]:
    """Parse an HTTP streaming response into validated AG-UI events."""
    async for payload in iter_sse_payloads(response):
        yield _AGUI_EVENT_ADAPTER.validate_json(payload)


async def listen_background_events(
    stream_factory: Callable[[], AsyncIterator[BaseEvent]],
    *,
    get_thread_id: Callable[[], str],
    on_event: Callable[[BaseEvent], Any],
    on_wakeup: Callable[[str], Any],
) -> None:
    """Consume idle background push events with bounded exponential reconnect backoff."""
    backoff = 0.5
    failures = 0
    while True:
        got_event = False
        try:
            async for event in stream_factory():
                got_event = True
                backoff = 0.5
                failures = 0
                if (
                    getattr(event, "type", None) == "CUSTOM"
                    and getattr(event, "name", None) == WAKEUP_EVENT_NAME
                    and isinstance(getattr(event, "value", None), dict)
                ):
                    target_tid = event.value.get("thread_id")
                    if target_tid and target_tid != get_thread_id():
                        continue
                    prompt = str(event.value.get("prompt") or "").strip()
                    if prompt:
                        on_wakeup(prompt)
                    continue
                on_event(event)
            if not got_event:
                return
            failures += 1
        except asyncio.CancelledError:
            raise
        except PermissionError:
            log_event(
                logger,
                logging.WARNING,
                "Remote /events stream unauthorized",
                event="tui.events.unauthorized",
                interface="tui",
            )
            return
        except Exception as exc:
            failures += 1
            log_event(
                logger,
                logging.DEBUG,
                f"Remote /events stream interrupted ({type(exc).__name__})",
                event="tui.events.error",
                interface="tui",
                error_type=type(exc).__name__,
            )
        if failures > 5:
            return
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2.0, 5.0)


async def stream_sse_post(
    client: Any,
    url: str,
    *,
    body: str,
    base_headers: dict[str, str],
    thread_id: str,
    run_id: str,
    messages: list[Any],
    on_task_start: Callable[[asyncio.Task[None], asyncio.Event], None] | None = None,
    on_task_end: Callable[[asyncio.Task[None]], None] | None = None,
) -> AsyncIterator[BaseEvent]:
    """Stream an HTTP POST SSE endpoint with OTel span, history recording, and cancel support."""
    queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
    recorder = _RemoteHistoryRecorder(messages)
    started = asyncio.Event()
    path_label = urlsplit(url).path or "/ag-ui"

    async def _reader() -> None:
        saw_run_started = False
        errored = False
        cancelled = False
        with start_active_span(
            f"HTTP POST {path_label}",
            tracer_name="ara.tui.transport",
            kind="client",
            openinference_kind="CHAIN",
            attributes={
                "http.request.method": "POST",
                "url.path": path_label,
                "ara.thread_id": thread_id,
                "ara.run_id": run_id,
            },
        ) as span:
            headers = {
                "Accept": "text/event-stream",
                "Content-Type": "application/json",
                **base_headers,
            }
            inject_trace_headers(headers)
            try:
                async with client.stream("POST", url, content=body, headers=headers) as response:
                    if span is not None:
                        span.set_attribute("http.response.status_code", response.status_code)
                    if response.status_code >= 400:
                        errored = True
                        raw_err = await response.aread()
                        detail = raw_err.decode("utf-8", errors="replace").strip()
                        err_msg = f"HTTP {response.status_code}: {detail or 'request failed'}"
                        record_span_error(span, err_msg)
                        await queue.put(RunErrorEvent(message=err_msg))
                        return

                    async for ev in iter_sse_events(response):
                        if isinstance(ev, RunStartedEvent):
                            saw_run_started = True
                            started.set()
                        elif isinstance(ev, RunErrorEvent):
                            errored = True
                            record_span_error(span, ev.message)
                        elif isinstance(ev, RunFinishedEvent) and isinstance(
                            ev.outcome, RunFinishedCancelledOutcome
                        ):
                            cancelled = True
                            record_span_cancelled(span)
                        recorder.observe(ev)
                        await queue.put(ev)
                    if not errored and not cancelled:
                        record_span_ok(span)
            except asyncio.CancelledError:
                record_span_cancelled(span)
                if saw_run_started:
                    await queue.put(
                        RunFinishedEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            outcome=RunFinishedCancelledOutcome(),
                        )
                    )
            except Exception as exc:
                record_span_error(span, str(exc), error_type=type(exc).__name__)
                await queue.put(RunErrorEvent(message=str(exc)))
            finally:
                await queue.put(None)

    reader_task = asyncio.create_task(_reader(), name=f"ara-tui-sse-{run_id[:8]}")
    if on_task_start is not None:
        on_task_start(reader_task, started)
    try:
        while True:
            ev = await queue.get()
            if ev is None:
                break
            yield ev
    finally:
        if not reader_task.done():
            reader_task.cancel()
        try:
            await reader_task
        except asyncio.CancelledError:
            pass
        if on_task_end is not None:
            on_task_end(reader_task)


class _RemoteHistoryRecorder:
    """Tracks AG-UI messages (assistant text, tool calls, tool results, snapshots) for stateless HTTP servers."""

    def __init__(self, messages: list[Any]) -> None:
        self._messages = messages
        self._text_buffers: dict[str, list[str]] = {}
        self._tool_buffers: dict[str, tuple[str, list[str], str | None]] = {}
        self._assistants_by_id: dict[str, AssistantMessage] = {}

    def observe(self, event: BaseEvent) -> None:
        match event:
            case MessagesSnapshotEvent():
                self._messages[:] = list(event.messages)
                self._assistants_by_id.clear()
            case TextMessageStartEvent():
                self._text_buffers.setdefault(event.message_id, [])
            case TextMessageContentEvent():
                self._text_buffers.setdefault(event.message_id, []).append(event.delta)
            case TextMessageEndEvent():
                chunks = self._text_buffers.pop(event.message_id, None)
                if chunks is not None:
                    content = "".join(chunks)
                    existing = self._assistants_by_id.get(event.message_id)
                    if existing is not None:
                        existing.content = content
                    elif content:
                        msg = AssistantMessage(id=event.message_id, role="assistant", content=content)
                        self._messages.append(msg)
                        self._assistants_by_id[event.message_id] = msg
            case ToolCallStartEvent():
                self._tool_buffers[event.tool_call_id] = (
                    event.tool_call_name,
                    [],
                    event.parent_message_id,
                )
            case ToolCallArgsEvent():
                buf = self._tool_buffers.get(event.tool_call_id)
                if buf is not None:
                    buf[1].append(event.delta)
            case ToolCallEndEvent():
                buf = self._tool_buffers.pop(event.tool_call_id, None)
                if buf is not None:
                    tool_name, arg_chunks, parent_id = buf
                    call = ToolCall(
                        id=event.tool_call_id,
                        type="function",
                        function=FunctionCall(name=tool_name, arguments="".join(arg_chunks)),
                    )
                    msg_id = parent_id or f"asst-{event.tool_call_id}"
                    parent = self._assistants_by_id.get(msg_id)
                    if parent is None:
                        parent = AssistantMessage(id=msg_id, role="assistant", tool_calls=[call])
                        self._messages.append(parent)
                        self._assistants_by_id[msg_id] = parent
                    else:
                        parent.tool_calls = [*(parent.tool_calls or []), call]
            case ToolCallResultEvent():
                self._messages.append(
                    ToolMessage(
                        id=event.message_id,
                        role="tool",
                        tool_call_id=event.tool_call_id,
                        content=event.content,
                    )
                )
            case _:
                pass
