"""Server-owned thread routes: ordered journal replay (SSE), snapshots, runs, queue,
turns, compaction, export, and Git worktrees (`/threads/*`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Literal, cast

from pydantic_core import to_json
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ara.core.http.common import (
    SSE_HEADERS,
    ApiError,
    ServerContext,
    api_endpoint,
    keepalive_stream,
    map_errors,
    parse_json_body,
    reconcile_thread,
)
from ara.core.http.models import (
    CompactThreadRequest,
    CreateWorktreeRequest,
    QueueCreateRequest,
    QueuePatchRequest,
    StartThreadRunRequest,
)
from ara.core.protocol import JOURNAL_GAP_EVENT_NAME

if TYPE_CHECKING:
    from ara.core.session import JournalRecord


def _encode_journal_sse(rec: JournalRecord) -> str:
    raw_json = to_json(rec.event).decode("utf-8")
    return f"id: {rec.seq}\ndata: {raw_json}\n\n"


def build_thread_routes(ctx: ServerContext) -> list[Route]:
    """Return journal SSE, snapshot, run, queue, turn, compact, export, and worktree routes."""
    runtime = ctx.runtime

    async def _stream_journal(request: Request, *, thread_id: str | None) -> Response:
        raw_after = request.query_params.get("after") or request.headers.get("last-event-id") or "0"
        try:
            after_seq = max(0, int(raw_after))
        except ValueError:
            after_seq = 0

        async def _sse() -> AsyncIterator[str]:
            sub = runtime.add_journal_subscriber(thread_id)
            _, sub_q = sub
            try:
                yield ": connected\n\n"
                # A cursor ahead of this process's journal means the server restarted.
                requested_runtime = request.query_params.get("runtimeId")
                restarted = after_seq > runtime.last_seq or bool(
                    requested_runtime and requested_runtime != runtime.runtime_id
                )
                missed, has_gap = runtime.journal_since(after_seq=0 if restarted else after_seq, thread_id=thread_id)
                if has_gap or restarted:
                    gap_payload = to_json(
                        {
                            "type": "CUSTOM",
                            "name": JOURNAL_GAP_EVENT_NAME,
                            "value": {
                                "requestedAfter": after_seq,
                                "lastSeq": runtime.last_seq,
                                "threadId": thread_id,
                                "restarted": restarted,
                                "runtimeId": runtime.runtime_id,
                            },
                        }
                    ).decode("utf-8")
                    yield f"data: {gap_payload}\n\n"
                last_sent = 0 if restarted else after_seq
                for rec in missed:
                    if rec.seq > last_sent:
                        yield _encode_journal_sse(rec)
                        last_sent = rec.seq

                async with keepalive_stream(sub_q.get, ctx, request) as ticks:
                    async for got, rec in ticks:
                        if not got:
                            yield ": keepalive\n\n"
                        elif rec.seq > last_sent:
                            yield _encode_journal_sse(rec)
                            last_sent = rec.seq
            finally:
                runtime.remove_journal_subscriber(sub)

        return StreamingResponse(_sse(), media_type="text/event-stream", headers=SSE_HEADERS)

    async def all_thread_events_endpoint(request: Request) -> Response:
        return await _stream_journal(request, thread_id=None)

    async def single_thread_events_endpoint(request: Request) -> Response:
        return await _stream_journal(request, thread_id=request.path_params["thread_id"])

    @api_endpoint
    async def thread_snapshot_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        await reconcile_thread(runtime, thread_id)
        return JSONResponse(runtime.get_thread_snapshot(thread_id))

    @api_endpoint
    async def start_thread_run_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        req = await parse_json_body(request, StartThreadRunRequest, include_context=False)
        if req.prompt is None and not req.content and not req.resume and not req.a2ui_action:
            raise ApiError.detail(400, "Either `prompt`, `content`, `resume`, or `a2uiAction` is required.")
        with map_errors((FileNotFoundError, 404), (RuntimeError, 409), (ValueError, 400)):
            if req.agent is not None:
                runtime.resolve_thread_profile(thread_id, requested_agent=req.agent)
            info = runtime.start_thread_run(
                thread_id,
                prompt=req.prompt,
                content=req.content,
                run_id=req.run_id,
                message_id=req.message_id,
                resume=req.resume,
                a2ui_action=req.a2ui_action,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
                permission_mode=req.permission_mode,
                queue_mode=req.queue_mode,
                agent=req.agent,
            )
        return JSONResponse(info, status_code=202)

    async def cancel_thread_run_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        run_id = request.query_params.get("runId")
        if run_id is not None and not runtime.is_active_run(thread_id, run_id):
            return JSONResponse({"cancelled": False, "threadId": thread_id})
        runtime.cancel(thread_id=thread_id)
        return JSONResponse({"cancelled": True, "threadId": thread_id})

    async def list_thread_queue_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        return JSONResponse(
            {"threadId": thread_id, "queue": [q.model_dump(mode="json") for q in runtime.list_queue(thread_id)]}
        )

    @api_endpoint
    async def enqueue_thread_prompt_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        req = await parse_json_body(request, QueueCreateRequest)
        with map_errors((ValueError, 400)):
            entry = runtime.enqueue_prompt(
                thread_id,
                req.text,
                kind=req.kind,
                attachments=req.attachments,
                content=req.content,
            )
        return JSONResponse({"entry": entry.model_dump(mode="json", by_alias=True)}, status_code=201)

    @api_endpoint
    async def patch_thread_queue_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        entry_id = request.path_params["entry_id"]
        req = await parse_json_body(request, QueuePatchRequest)
        with map_errors((ValueError, 400)):
            updated = runtime.update_queued_prompt(thread_id, entry_id, text=req.text, kind=req.kind)
        if updated is None:
            raise ApiError.detail(404, f"Queue item not found: {entry_id}")
        return JSONResponse({"entry": updated.model_dump(mode="json")})

    async def delete_thread_queue_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        entry_id = request.path_params["entry_id"]
        if not runtime.delete_queued_prompt(thread_id, entry_id):
            return JSONResponse({"detail": f"Queue item not found: {entry_id}"}, status_code=404)
        return JSONResponse({"deleted": True, "entryId": entry_id})

    @api_endpoint
    async def list_thread_turns_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        await reconcile_thread(runtime, thread_id)
        turns = runtime.list_turns(thread_id)
        return JSONResponse({"threadId": thread_id, "turns": [t.model_dump(mode="json") for t in turns]})

    @api_endpoint
    async def compact_thread_endpoint(request: Request) -> JSONResponse:
        thread_id = request.path_params["thread_id"]
        await reconcile_thread(runtime, thread_id)
        req = await parse_json_body(request, CompactThreadRequest, optional=True)
        with map_errors((RuntimeError, 409), (ValueError, 400)):
            result, snapshot = await runtime.compact_thread(thread_id, focus=req.focus if req else None)
        return JSONResponse(
            {
                "result": result.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
            }
        )

    @api_endpoint
    async def export_thread_endpoint(request: Request) -> Response:
        thread_id = request.path_params["thread_id"]
        await reconcile_thread(runtime, thread_id)
        raw_fmt = (request.query_params.get("format") or "html").strip().lower()
        if raw_fmt not in ("html", "jsonl"):
            raise ApiError.detail(400, f"Unsupported export format: {raw_fmt}")
        with map_errors((FileNotFoundError, 404)):
            content, media_type, filename = runtime.export_thread(
                thread_id, fmt=cast(Literal["html", "jsonl"], raw_fmt)
            )
        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @api_endpoint
    async def create_thread_worktree_endpoint(request: Request) -> JSONResponse:
        if runtime.project_mode != "code" or runtime.is_chats_worker:
            raise ApiError.detail(400, "Git worktrees are only supported in code projects.")
        thread_id = request.path_params["thread_id"]
        req = await parse_json_body(request, CreateWorktreeRequest, optional=True)
        with map_errors((RuntimeError, 409)):
            info = await runtime.create_thread_worktree(thread_id, branch=req.branch if req else None)
        return JSONResponse(info.model_dump(mode="json"), status_code=201)

    threads = "/threads/{thread_id}"
    return [
        Route("/threads/events", all_thread_events_endpoint, methods=["GET"]),
        Route(f"{threads}/events", single_thread_events_endpoint, methods=["GET"]),
        Route(f"{threads}/snapshot", thread_snapshot_endpoint, methods=["GET"]),
        Route(f"{threads}/runs", start_thread_run_endpoint, methods=["POST"]),
        Route(f"{threads}/cancel", cancel_thread_run_endpoint, methods=["POST"]),
        Route(f"{threads}/queue", list_thread_queue_endpoint, methods=["GET"]),
        Route(f"{threads}/queue", enqueue_thread_prompt_endpoint, methods=["POST"]),
        Route(f"{threads}/queue/{{entry_id}}", patch_thread_queue_endpoint, methods=["PATCH"]),
        Route(f"{threads}/queue/{{entry_id}}", delete_thread_queue_endpoint, methods=["DELETE"]),
        Route(f"{threads}/turns", list_thread_turns_endpoint, methods=["GET"]),
        Route(f"{threads}/compact", compact_thread_endpoint, methods=["POST"]),
        Route(f"{threads}/export", export_thread_endpoint, methods=["GET"]),
        Route(f"{threads}/worktree", create_thread_worktree_endpoint, methods=["POST"]),
    ]
