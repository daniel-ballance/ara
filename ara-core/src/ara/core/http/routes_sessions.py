"""Persisted session routes: list, create, read, patch metadata, fork, delete, resume (`/sessions*`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.http.common import (
    ApiError,
    ServerContext,
    api_endpoint,
    map_errors,
    parse_json_body,
    reconcile_thread,
)
from ara.core.http.models import CreateSessionRequest, ForkSessionRequest, SessionMetaPatchRequest

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


def _session_payload(runtime: AraRuntime, summary: Any, snapshot: Any) -> dict[str, Any]:
    """Common `{summary, snapshot, surfaces, model...}` body for resumed/forked sessions."""
    return {
        "summary": summary.model_dump(mode="json"),
        "snapshot": snapshot.model_dump(mode="json", by_alias=True),
        "surfaces": runtime.get_surface_state(summary.session_id).to_client_projection(),
        "model": runtime.model_label,
        "modelDisplayName": runtime.model_display_name,
        "reasoningEffort": runtime.reasoning_effort,
        "contextWindow": runtime.context_window,
    }


def build_session_routes(ctx: ServerContext) -> list[Route]:
    """Return `/sessions*` routes."""
    runtime = ctx.runtime

    async def list_sessions_endpoint(request: Request) -> JSONResponse:
        all_ws = request.query_params.get("all", "").lower() in ("1", "true", "yes")
        query = request.query_params.get("query") or None
        raw_arch = request.query_params.get("include_archived", "true").lower()
        include_archived = raw_arch not in ("0", "false", "no")
        raw_limit = request.query_params.get("limit")
        try:
            limit = max(1, min(int(raw_limit), 200)) if raw_limit else 50
        except ValueError:
            limit = 50
        sessions = runtime.list_sessions(
            all_workspaces=all_ws,
            query=query,
            include_archived=include_archived,
            limit=limit,
        )
        return JSONResponse({"sessions": [s.model_dump(mode="json") for s in sessions]})

    @api_endpoint
    async def create_session_endpoint(request: Request) -> JSONResponse:
        req = await parse_json_body(request, CreateSessionRequest, optional=True)
        with map_errors():
            summary = await runtime.create_session_async(
                req.session_id if req else None,
                title=req.title if req else None,
                agent=req.agent if req else None,
            )
        return JSONResponse({"summary": summary.model_dump(mode="json")}, status_code=201)

    @api_endpoint
    async def get_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        await reconcile_thread(runtime, session_id)
        with map_errors():
            summary, snapshot = runtime.get_session(session_id)
        return JSONResponse(
            {
                "summary": summary.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
                "surfaces": runtime.get_surface_state(summary.session_id).to_client_projection(),
                "status": runtime.thread_status(summary.session_id),
                "queue": [q.model_dump(mode="json") for q in runtime.list_queue(summary.session_id)],
                "model": summary.model or runtime.model_label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": (
                    summary.reasoning_effort
                    if summary.reasoning_effort is not None
                    else runtime.reasoning_effort
                ),
                "contextWindow": runtime.context_window,
            }
        )

    @api_endpoint
    async def patch_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        req = await parse_json_body(request, SessionMetaPatchRequest)
        with map_errors():
            runtime.owned_session(session_id)
            summary = runtime.update_session(
                session_id,
                title=req.title,
                pinned=req.pinned,
                archived=req.archived,
                settled=req.settled,
                snoozed_until=req.snoozed_until,
                clear_snooze="snoozed_until" in req.model_fields_set and req.snoozed_until is None,
                visited=req.visited,
                unread=req.unread,
                exact=True,
            )
        return JSONResponse({"summary": summary.model_dump(mode="json")})

    @api_endpoint
    async def fork_session_endpoint(request: Request) -> JSONResponse:
        req = await parse_json_body(request, ForkSessionRequest, optional=True)
        source_session_id = req.session_id if req else None
        try:
            await reconcile_thread(runtime, source_session_id or runtime.thread_id)
            # Stateless HTTP forks NEVER mutate server-wide `_thread_id` / `message_history`.
            summary, snapshot = runtime.fork_session(
                source_session_id=source_session_id,
                title=req.title if req else None,
                turn_index=req.turn_index if req else None,
                mutate_runtime=False,
            )
        except FileNotFoundError as exc:
            raise ApiError.detail(404, str(exc)) from exc
        except RuntimeError as exc:
            raise ApiError.detail(409, str(exc)) from exc
        except ValueError as exc:
            status = 409 if "ambiguous" in str(exc).lower() else 400
            raise ApiError.detail(status, str(exc)) from exc
        return JSONResponse(_session_payload(runtime, summary, snapshot))

    @api_endpoint
    async def delete_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        with map_errors((FileNotFoundError, 404), (ValueError, 409)):
            deleted = await runtime.delete_session_async(session_id)
        if not deleted:
            raise ApiError.detail(404, f"Session not found: {session_id}")
        return JSONResponse({"deleted": True, "sessionId": session_id})

    @api_endpoint
    async def resume_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        await reconcile_thread(runtime, session_id)
        with map_errors():
            summary, snapshot = runtime.resume_session(session_id)
        return JSONResponse(_session_payload(runtime, summary, snapshot))

    return [
        Route("/sessions", list_sessions_endpoint, methods=["GET"]),
        Route("/sessions", create_session_endpoint, methods=["POST"]),
        Route("/sessions/fork", fork_session_endpoint, methods=["POST"]),
        Route("/sessions/{session_id}", get_session_endpoint, methods=["GET"]),
        Route("/sessions/{session_id}", patch_session_endpoint, methods=["PATCH"]),
        Route("/sessions/{session_id}", delete_session_endpoint, methods=["DELETE"]),
        Route("/sessions/{session_id}/resume", resume_session_endpoint, methods=["POST"]),
    ]
