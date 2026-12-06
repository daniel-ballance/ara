"""Runtime info & settings routes: health, agents, context, perf telemetry, models,
reasoning, permission mode, files, Web customization assets, and child-worker drain."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ara.client_perf import ClientPerfBatch
from ara.core.http.common import NO_STORE, ServerContext, api_endpoint, map_errors, parse_json_body
from ara.core.http.models import ModelSwitchRequest, PermissionModeRequest, ReasoningEffortRequest
from ara.git_utils import resolve_git_metadata
from ara.perf import read_process_memory
from ara.perf_summary import PerfQuery, PerfReport, ProcessMemory, from_sample, summarize
from ara.telemetry import (
    client_perf_enabled,
    emit_client_turn_span,
    log_event,
    otel_active,
    reset_thread_id_context,
    set_thread_id_context,
    telemetry_status,
)


logger = logging.getLogger("ara.core.server")

_CLIENT_PERF_MAX_BYTES = 16_384


def _agent_choices(workspace: Path | None) -> JSONResponse:
    import yaml
    from pydantic_ai.exceptions import UserError

    from ara._shims.main._spec import load_agent_spec
    from ara.agent_spec import spec_is_hard_read_only
    from ara.packages import discover_agent_specs

    choices = []
    for entry in discover_agent_specs(workspace).values():
        try:
            spec = load_agent_spec(entry.path)
        except (ValueError, OSError, yaml.YAMLError, UserError):
            continue
        choices.append({
            "name": entry.name, "description": spec.description or "",
            "source": entry.source, "readOnly": spec_is_hard_read_only(spec),
        })
    return JSONResponse({"agents": choices})


def _customizations_manifest(asset_index: Any, runtime: Any) -> dict[str, Any]:
    manifest = dict(asset_index.manifest())
    manifest["uiComponents"] = [
        spec.to_wire()
        for spec in sorted(
            runtime.plugins.current.custom_ui_components.values(),
            key=lambda s: s.name.lower(),
        )
    ]
    return manifest


def build_runtime_routes(ctx: ServerContext, *, asset_index: Any) -> list[Route]:
    """Return runtime info/settings/perf/asset routes (`/_internal/drain` is added separately)."""
    from ara.core.context_routes import context_response

    runtime = ctx.runtime
    hub = ctx.hub

    async def health(_request: Request) -> JSONResponse:
        workspace_name, git_branch = (
            resolve_git_metadata(runtime.workspace_dir) if runtime.project_mode == "code"
            else ("Chats" if runtime.is_chats_worker else runtime.workspace_dir.name, None)
        )
        untrusted_ws, untrusted_items = runtime.untrusted_workspace_items()
        from ara.settings import get_settings

        web_cfg = get_settings().web
        payload: dict[str, Any] = {
            "status": "ok",
            "runtimeId": runtime.runtime_id,
            "projectMode": runtime.project_mode,
            "isScratch": runtime.is_chats_worker,
            "workerStatus": "in-process" if hub else "running",
            "threadId": runtime.thread_id,
            "model": runtime.model_label,
            "modelDisplayName": runtime.model_display_name,
            "reasoningEffort": runtime.reasoning_effort,
            "contextWindow": runtime.context_window,
            "permissionMode": runtime.permission_mode,
            "activeThreads": runtime.active_thread_ids,
            "threadStatuses": runtime.thread_statuses(),
            "threadRunStartedAt": runtime.thread_run_started_at(),
            "lastSeq": runtime.last_seq,
            "workspaceName": workspace_name,
            "workspaceDir": str(runtime.workspace_dir),
            "agentName": runtime.agent_name,
            "gitBranch": git_branch,
            "plugins": [p.model_dump(mode="json") for p in runtime.describe_plugins()],
            "pluginErrors": [e.model_dump(mode="json") for e in runtime.describe_plugin_errors()],
            "untrustedWorkspace": untrusted_ws,
            "untrustedItems": untrusted_items,
            "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
            "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            "hubEnabled": hub is not None,
            "multimodalInput": True,
            "webLayout": web_cfg.layout,
            "defaultCanvas": web_cfg.default_canvas,
            "followAgent": web_cfg.follow_agent,
            "copilotDock": web_cfg.copilot_dock,
        }
        if client_perf_enabled():
            payload["clientPerfVersion"] = 1
            if otel_active():
                payload["turnTraceContext"] = True
        if hub is not None:
            payload["primaryProjectId"] = hub.primary_id
            payload["projects"] = hub.list_projects()
        return JSONResponse(payload)

    async def agents_endpoint(request: Request) -> JSONResponse:
        path = request.query_params.get("path")
        workspace = None if runtime.is_chats_worker else runtime.workspace_dir
        if path and hub is not None:
            candidate = Path(path).expanduser().resolve()
            workspace = candidate if candidate.is_dir() else None
        return await asyncio.to_thread(_agent_choices, workspace)

    async def context_endpoint(request: Request) -> Response:
        return await context_response(
            request, request.path_params.get("context_path", ""), runtime.context_location,
        )

    async def client_perf(request: Request) -> Response:
        if not client_perf_enabled():
            return Response(status_code=404)
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if "content-encoding" in request.headers or media_type != "application/json":
            return Response(status_code=415)
        try:
            content_length = int(request.headers.get("content-length", "0"))
        except ValueError:
            return Response(status_code=400)
        if content_length > _CLIENT_PERF_MAX_BYTES:
            return Response(status_code=413)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > _CLIENT_PERF_MAX_BYTES:
                return Response(status_code=413)
            raw.extend(chunk)
        try:
            batch = ClientPerfBatch.model_validate_json(raw)
        except ValidationError:
            return JSONResponse({"error": "invalid_client_perf"}, status_code=422)
        for sample in batch.samples:
            if runtime.verify_and_consume_client_run(sample.run_id, sample.thread_id, sample.trace_id):
                token = set_thread_id_context(sample.thread_id)
                try:
                    log_event(
                        logger, logging.INFO, "Browser turn finished",
                        event="client.perf", interface="web", run_id=sample.run_id,
                        browser_span_id=sample.browser_span_id, perf_schema_version=1,
                        **sample.numeric_fields(),
                    )
                    emit_client_turn_span(sample)
                finally:
                    reset_thread_id_context(token)
        return Response(status_code=204)

    async def debug_perf(request: Request) -> JSONResponse:
        try:
            query = PerfQuery.model_validate(dict(request.query_params)).for_runtime()
        except ValidationError:
            return JSONResponse({"detail": "Invalid performance query"}, status_code=422)

        snapshot = runtime.perf.snapshot()
        recent = runtime.perf.recent(256)
        rss, peak = read_process_memory()
        memory = ProcessMemory(
            rss_mb=rss / (1024 ** 2) if rss is not None else None,
            peak_rss_mb=peak / (1024 ** 2) if peak is not None else None,
        )
        status = telemetry_status()
        summary = summarize(
            (from_sample(sample, service=status["service_name"]) for sample in recent),
            hub.recent_spawns() if hub is not None else (),
            query=query, viewer_url=status["viewer_url"],
        )
        workers = None if hub is None else await hub.worker_perf(
            query, primary_turns=summary.turns, primary_active_turns=snapshot.active_turns,
        )
        report = PerfReport(
            source="runtime", generated_at=datetime.now(UTC), query=query, summary=summary,
            snapshot=snapshot, memory=memory, workers=workers,
        )
        return JSONResponse(report.model_dump(mode="json"), headers=NO_STORE)

    async def list_models_endpoint(_request: Request) -> JSONResponse:
        models = await runtime.discover_models()
        return JSONResponse(
            {
                "active": runtime.model_label,
                "activeDisplayName": runtime.model_display_name,
                "models": [m.model_dump(mode="json") for m in models],
            }
        )

    @api_endpoint
    async def switch_model_endpoint(request: Request) -> JSONResponse:
        req = await parse_json_body(request, ModelSwitchRequest)
        with map_errors((Exception, 400)):
            label = runtime.set_model(req.model)
        return JSONResponse(
            {
                "model": label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
            }
        )

    @api_endpoint
    async def set_reasoning_endpoint(request: Request) -> JSONResponse:
        req = await parse_json_body(request, ReasoningEffortRequest)
        with map_errors((ValueError, 400)):
            effort = runtime.set_reasoning_effort(req.effort)
        return JSONResponse({"reasoningEffort": effort})

    @api_endpoint
    async def set_permission_mode_endpoint(request: Request) -> JSONResponse:
        req = await parse_json_body(request, PermissionModeRequest)
        runtime.set_permission_mode(req.mode)
        return JSONResponse({"permissionMode": runtime.permission_mode})

    @api_endpoint
    async def list_files_endpoint(request: Request) -> JSONResponse:
        query = request.query_params.get("q") or request.query_params.get("query") or None
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 200
        except ValueError:
            limit = 200
        thread_id = request.query_params.get("threadId")
        with map_errors():
            if thread_id is not None:
                runtime.owned_session(thread_id)
            files = runtime.list_workspace_files(query=query, limit=limit, thread_id=thread_id)
        return JSONResponse({"files": files})

    async def customizations_endpoint(_request: Request) -> JSONResponse:
        return JSONResponse(_customizations_manifest(asset_index, runtime), headers=NO_STORE)

    async def ext_asset_endpoint(request: Request) -> Response:
        asset_id = request.path_params["asset_id"]
        asset = asset_index.get_asset(asset_id)
        if asset is None:
            return JSONResponse({"detail": f"Asset not found: {asset_id}"}, status_code=404)
        return Response(
            content=asset.content,
            media_type=asset.media_type,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    return [
        Route("/health", health, methods=["GET"]),
        Route("/agents", agents_endpoint, methods=["GET"]),
        Route("/context", context_endpoint, methods=["GET"]),
        Route("/context/{context_path:path}", context_endpoint, methods=["GET", "POST", "PATCH", "DELETE"]),
        Route("/customizations", customizations_endpoint, methods=["GET"]),
        Route("/ext/{asset_id}", ext_asset_endpoint, methods=["GET"]),
        Route("/telemetry/client", client_perf, methods=["POST"]),
        Route("/debug/perf", debug_perf, methods=["GET"]),
        Route("/models", list_models_endpoint, methods=["GET"]),
        Route("/model", switch_model_endpoint, methods=["POST"]),
        Route("/reasoning", set_reasoning_endpoint, methods=["POST"]),
        Route("/permission-mode", set_permission_mode_endpoint, methods=["POST"]),
        Route("/files", list_files_endpoint, methods=["GET"]),
    ]


def build_drain_route(ctx: ServerContext) -> Route:
    """`POST /_internal/drain` for Hub child workers (preserves `HubWorkers` drain semantics).

    Refuses (409) while the runtime reports non-quiescent work or any admitted HTTP
    request is in flight (`ctx.active_requests`, maintained by the admission middleware);
    otherwise marks the runtime draining and signals graceful shutdown.
    """
    runtime = ctx.runtime

    async def drain_endpoint(_request: Request) -> JSONResponse:
        reasons = runtime.quiescence_reasons()
        if ctx.active_requests:
            reasons.append("HTTP requests")
        if reasons:
            return JSONResponse({"drained": False, "reasons": reasons}, status_code=409)
        runtime.begin_drain()
        ctx.shutdown_event.set()
        return JSONResponse({"drained": True, "runtimeId": runtime.runtime_id})

    return Route("/_internal/drain", drain_endpoint, methods=["POST"])
