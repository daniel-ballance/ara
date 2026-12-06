"""MCP user configuration and runtime-only credential mutation endpoints."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.http.common import (
    NO_STORE,
    ApiError,
    api_endpoint,
    ensure_json_content_type,
    map_errors,
    parse_json_body,
    reload_payload,
)
from ara.core.mcp_config import McpServerUpsert, delete_mcp_server_config, upsert_mcp_server_config
from ara.core.mcp_credentials import McpCredentialError, McpCredentialOverride

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class _CredentialReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    runtime_id: str = Field(alias="runtimeId")
    servers: dict[str, McpCredentialOverride]


def build_mcp_admin_routes(
    runtime: AraRuntime,
    describe_extensions: Callable[[AraRuntime], dict[str, Any]],
    name_param: Callable[[Request], str],
) -> list[Route]:
    @api_endpoint
    async def upsert(request: Request) -> JSONResponse:
        ensure_json_content_type(request)
        name = name_param(request)
        try:
            settings = await parse_json_body(request, McpServerUpsert, include_context=False)
        except ApiError:
            raise ApiError.detail(422, "Invalid public MCP server configuration.") from None
        with map_errors(((OSError, ValueError), 400)):
            upsert_mcp_server_config(name, settings, workspace_dir=runtime.workspace_dir)
        cfg = next((cfg for cfg in runtime.configured_mcp_servers(include_disabled=True) if cfg.name == name), None)
        if cfg is None or runtime.mcp_credentials.matching(cfg) is None:
            runtime.mcp_credentials.discard(name)
        result = await runtime.request_reload()
        return reload_payload(runtime, describe_extensions, ok=True, reload=result.model_dump(mode="json"))

    @api_endpoint
    async def delete(request: Request) -> JSONResponse:
        name = name_param(request)
        with map_errors((KeyError, 404), ((OSError, ValueError), 400)):
            delete_mcp_server_config(name, workspace_dir=runtime.workspace_dir)
        runtime.mcp_credentials.discard(name)
        result = await runtime.request_reload()
        return reload_payload(runtime, describe_extensions, ok=True, reload=result.model_dump(mode="json"))

    async def replace_credentials(request: Request) -> JSONResponse:
        try:
            ensure_json_content_type(request)
            replacement = await parse_json_body(request, _CredentialReplacement, include_context=False)
        except ApiError as exc:
            return JSONResponse(
                {"ok": False, "detail": "Invalid MCP credential replacement request."},
                status_code=exc.status_code, headers=NO_STORE,
            )
        if replacement.runtime_id != runtime.runtime_id:
            return JSONResponse(
                {"ok": False, "code": "runtime_mismatch", "runtimeId": runtime.runtime_id},
                status_code=409, headers=NO_STORE,
            )
        configs = {cfg.name: cfg for cfg in runtime.configured_mcp_servers(include_disabled=True)}
        try:
            revision = runtime.mcp_credentials.replace(replacement.servers, configs)
        except McpCredentialError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=409, headers=NO_STORE)
        result = await runtime.request_reload()
        return JSONResponse(
            {"ok": True, "runtimeId": runtime.runtime_id, "revision": revision, "reload": result.model_dump(mode="json")},
            headers=NO_STORE,
        )

    return [
        Route("/mcp/{name}", upsert, methods=["PUT"]),
        Route("/mcp/{name}", delete, methods=["DELETE"]),
        Route("/runtime/mcp-credentials", replace_credentials, methods=["PUT"]),
    ]
