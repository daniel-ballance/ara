"""AG-UI 1.0 streaming routes: `/ag-ui` runs, `/commands`, `/a2ui/action`, `/ask-user`,
and the background `/events` SSE fan-out (notices, wakeups, live custom events)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from ag_ui.core import BaseEvent, CustomEvent, RunAgentInput
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ara.core.http.common import (
    SSE_HEADERS,
    ApiError,
    ServerContext,
    api_endpoint,
    event_encoder,
    keepalive_stream,
    map_errors,
    parse_json_body,
    stream_events_response,
)
from ara.core.http.models import A2UIActionRequest, AskUserAnswerRequest, CommandRequest
from ara.core.protocol import WAKEUP_EVENT_NAME
from ara.core.runtime.codriver import StaleCoDriverPage


def build_agui_routes(ctx: ServerContext) -> list[Route]:
    """Return AG-UI run/command/action/ask-user routes and the `/events` SSE stream."""
    runtime = ctx.runtime

    @api_endpoint
    async def agui_run(request: Request) -> Response:
        run_input = await parse_json_body(request, RunAgentInput)
        with map_errors():
            runtime.owned_session(run_input.thread_id)
            try:
                codriver = runtime.codriver.resolve(run_input.forwarded_props)
            except StaleCoDriverPage as exc:
                raise ApiError(409, {"ok": False, "code": "stale_page_rev", "pageRev": exc.page_rev}) from exc
            ara_props = run_input.forwarded_props.get("ara") if isinstance(run_input.forwarded_props, dict) else None
            if isinstance(ara_props, dict) and "agent" in ara_props:
                agent = ara_props["agent"]
                if not isinstance(agent, str):
                    raise ValueError("Agent must be a name.")
                runtime.resolve_thread_profile(run_input.thread_id, requested_agent=agent)
        return stream_events_response(
            lambda: runtime.stream_run(run_input=run_input, codriver=codriver), event_encoder(request),
        )

    @api_endpoint
    async def run_command(request: Request) -> Response:
        cmd_req = await parse_json_body(request, CommandRequest)
        encoder = event_encoder(request)
        cmd_name, _ = runtime.resolve_command(cmd_req.command)
        if not cmd_name:
            raise ApiError.detail(400, "Empty command")
        if cmd_name not in runtime.commands():
            raise ApiError.detail(404, f"Unknown command: {cmd_name}")
        return stream_events_response(
            lambda: runtime.execute_command(cmd_req.command, thread_id=cmd_req.thread_id), encoder
        )

    @api_endpoint
    async def a2ui_action_endpoint(request: Request) -> Response:
        from a2ui.core.schema.v1_0 import A2uiRendererAction
        from pydantic import ValidationError

        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise ApiError.detail(415, "Content-Type must be application/json")
        action_req = await parse_json_body(request, A2UIActionRequest)
        try:
            renderer_action = A2uiRendererAction.model_validate(action_req.action)
        except ValidationError as exc:
            raise ApiError.detail(422, exc.errors()) from exc

        surface_id = renderer_action.surface_id
        action_name = renderer_action.name
        if ":" not in surface_id:
            raise ApiError.detail(400, "Only plugin-owned '<plugin>:<local>' surfaces support direct actions.")

        await runtime.start()
        with map_errors((ValueError, 400), (LookupError, 409)):
            runtime.verify_action(
                surface_id,
                action_name,
                source_component_id=renderer_action.source_component_id,
                thread_id=action_req.thread_id,
            )
        return stream_events_response(
            lambda: runtime.dispatch_action(
                surface_id,
                action_name,
                source_component_id=renderer_action.source_component_id,
                timestamp=renderer_action.timestamp,
                context=dict(renderer_action.context or {}),
                user_message=renderer_action.user_message,
                thread_id=action_req.thread_id,
            ),
            event_encoder(request),
        )

    @api_endpoint
    async def answer_ask_user_endpoint(request: Request) -> JSONResponse:
        request_id = request.path_params["request_id"]
        req = await parse_json_body(request, AskUserAnswerRequest)
        resolved = runtime.answer_ask_user(
            request_id,
            req.answers,
            req.custom_answers,
            cancelled=req.cancelled,
        )
        if not resolved:
            raise ApiError.detail(404, f"No pending question for request_id: {request_id}")
        return JSONResponse({"ok": True, "requestId": request_id})

    async def background_events_endpoint(request: Request) -> Response:
        return await _background_events(request, ctx)

    return [
        Route("/events", background_events_endpoint, methods=["GET"]),
        Route("/ag-ui", agui_run, methods=["POST"]),
        Route("/a2ui/action", a2ui_action_endpoint, methods=["POST"]),
        Route("/ask-user/{request_id}", answer_ask_user_endpoint, methods=["POST"]),
        Route("/commands", run_command, methods=["POST"]),
    ]


async def _background_events(request: Request, ctx: ServerContext) -> Response:
    runtime = ctx.runtime
    encoder = event_encoder(request)
    want_thread = (request.query_params.get("thread_id") or "").strip() or None
    queue: asyncio.Queue[BaseEvent] = asyncio.Queue(maxsize=256)

    def _enqueue(ev: BaseEvent) -> None:
        # Bounded fan-out: drop the oldest event rather than block the runtime.
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(ev)
        except asyncio.QueueFull:
            pass

    def _push_event(ev: BaseEvent) -> None:
        if want_thread and isinstance(ev, CustomEvent) and isinstance(ev.value, dict):
            ev_tid = ev.value.get("threadId") or ev.value.get("thread_id")
            if isinstance(ev_tid, str) and ev_tid and ev_tid != want_thread:
                return
        _enqueue(ev)

    def _push_wakeup(prompt: str, target_thread_id: str | None = None) -> bool:
        # Scope wakeups to the subscribed conversation thread when specified.
        if want_thread and target_thread_id and target_thread_id != want_thread:
            return False
        _enqueue(
            CustomEvent(
                name=WAKEUP_EVENT_NAME,
                value={"prompt": prompt, "thread_id": target_thread_id},
            )
        )
        return True

    async def _sse() -> AsyncIterator[str]:
        runtime.add_event_listener(_push_event)
        runtime.add_wakeup_listener(_push_wakeup)
        try:
            yield ": connected\n\n"
            async with keepalive_stream(queue.get, ctx, request) as ticks:
                async for got, ev in ticks:
                    yield encoder.encode(ev) if got else ": keepalive\n\n"
        finally:
            runtime.remove_event_listener(_push_event)
            runtime.remove_wakeup_listener(_push_wakeup)

    return StreamingResponse(_sse(), media_type=encoder.get_content_type(), headers=SSE_HEADERS)
