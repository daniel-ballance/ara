"""HTTP handlers for Phase 4 operational services: `AuditLedger`, `LogStream`, Flow C triage, and `ara.apps`."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.apps import discover_apps
from ara.core.http.common import ApiError, ServerContext, api_endpoint, map_errors, parse_json_body
from ara.core.modules.triage import TriageRule

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class LogBatchPushRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    lines: list[dict[str, Any]] = Field(default_factory=list)


class TriageEventIngestRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    server: str = Field(min_length=1, max_length=64)
    event: str = Field(min_length=1, max_length=128)
    payload: dict[str, Any] = Field(default_factory=dict)
    origin_case_id: str | None = Field(default=None, alias="originCaseId")
    origin_depth: int = Field(default=0, ge=0, alias="originDepth")


async def get_runtime_audit(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    raw_limit = request.query_params.get("limit", "100")
    try:
        limit = max(1, min(int(raw_limit), 500))
    except ValueError:
        raise ApiError.detail(400, "limit must be an integer.", ok=False) from None
    scope_id = (request.query_params.get("scope_id") or "").strip() or None
    entries = runtime._modules.audit.recent(limit=limit, scope_id=scope_id)
    return JSONResponse(
        {
            "ok": True,
            "path": str(runtime._modules.audit.path),
            "entries": [entry.to_wire() for entry in entries],
        }
    )


async def list_log_streams(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    del request
    return JSONResponse({"ok": True, "streams": runtime._modules.log_streams.list_streams()})


async def read_log_stream(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    stream_id = str(request.path_params["stream_id"])
    try:
        after_seq = max(0, int(request.query_params.get("after_seq", "0")))
        limit = max(1, min(int(request.query_params.get("limit", "500")), 2000))
    except ValueError:
        raise ApiError.detail(400, "after_seq and limit must be integers.", ok=False) from None
    batch = runtime._modules.log_streams.read(stream_id, after_seq=after_seq, limit=limit)
    return JSONResponse({"ok": True, **batch.to_wire()})


async def push_log_stream(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    stream_id = str(request.path_params["stream_id"])
    req = await parse_json_body(request, LogBatchPushRequest)
    with map_errors((ValueError, 400), ok=False):
        batch = runtime._modules.log_streams.append_batch(stream_id, req.lines)
    return JSONResponse({"ok": True, **batch.to_wire()})


async def get_triage_state(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    del request
    triage = runtime._modules.triage
    return JSONResponse(
        {
            "ok": True,
            "rules": [r.model_dump(mode="json", by_alias=True) for r in triage.list_rules()],
            "cases": [c.to_wire() for c in triage.list_cases()],
        }
    )


async def register_triage_rule(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    rule = await parse_json_body(request, TriageRule)
    runtime._modules.triage.register_rule(rule)
    return JSONResponse({"ok": True, "rule": rule.model_dump(mode="json", by_alias=True)})


async def ingest_triage_event(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    req = await parse_json_body(request, TriageEventIngestRequest)
    decisions = runtime._modules.triage.ingest_event(
        server=req.server,
        event=req.event,
        payload=req.payload,
        origin_case_id=req.origin_case_id,
        origin_depth=req.origin_depth,
    )
    return JSONResponse({"ok": True, "decisions": [d.to_wire() for d in decisions]})


async def ack_triage_case(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    case_id = str(request.path_params["case_id"])
    case = runtime._modules.triage.acknowledge_case(case_id)
    if case is None:
        raise ApiError.detail(404, f"Unknown triage case: {case_id}", ok=False)
    return JSONResponse({"ok": True, "case": case.to_wire()})


async def list_runtime_apps(request: Request, *, runtime: AraRuntime) -> JSONResponse:
    del request
    manifests, errors = discover_apps(runtime.workspace_dir)
    return JSONResponse(
        {
            "ok": True,
            "apps": [m.to_wire() for m in manifests],
            "errors": [e.model_dump(mode="json") for e in errors],
        }
    )


def ops_routes(ctx: ServerContext) -> list[Route]:
    return [
        Route("/runtime/audit", api_endpoint(partial(get_runtime_audit, runtime=ctx.runtime)), methods=["GET"]),
        Route("/runtime/apps", api_endpoint(partial(list_runtime_apps, runtime=ctx.runtime)), methods=["GET"]),
        Route("/runtime/triage", api_endpoint(partial(get_triage_state, runtime=ctx.runtime)), methods=["GET"]),
        Route("/runtime/triage/rules", api_endpoint(partial(register_triage_rule, runtime=ctx.runtime)), methods=["POST"]),
        Route("/runtime/triage/ingest", api_endpoint(partial(ingest_triage_event, runtime=ctx.runtime)), methods=["POST"]),
        Route("/runtime/triage/cases/{case_id}/ack", api_endpoint(partial(ack_triage_case, runtime=ctx.runtime)), methods=["POST"]),
        Route("/streams/logs", api_endpoint(partial(list_log_streams, runtime=ctx.runtime)), methods=["GET"]),
        Route("/streams/logs/{stream_id}", api_endpoint(partial(read_log_stream, runtime=ctx.runtime)), methods=["GET"]),
        Route("/streams/logs/{stream_id}", api_endpoint(partial(push_log_stream, runtime=ctx.runtime)), methods=["POST"]),
    ]
