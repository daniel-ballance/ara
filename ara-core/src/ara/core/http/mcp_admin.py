"""MCP user configuration and runtime-only credential mutation endpoints."""

from __future__ import annotations

import ipaddress
import re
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
from ara.core.mcp_credentials import McpCredentialError

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class _CredentialUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    runtime_id: str = Field(alias="runtimeId")
    servers: dict[str, Any]
    remove: list[str] = Field(default_factory=list)
    replace: bool = False


def _local_authority(value: str, *, test_client: bool = False) -> bool:
    match = re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\]|testserver)(?::([0-9]{1,5}))?", value, re.ASCII | re.I)
    return bool(
        match and (match[1].lower() != "testserver" or test_client)
        and (match[2] is None or 0 < int(match[2]) <= 65535)
    )


def _is_loopback_peer(peer: str | None) -> bool:
    if peer is None:
        return False
    if peer == "testclient":
        return True
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return addr.is_loopback or (
        isinstance(addr, ipaddress.IPv6Address)
        and addr.ipv4_mapped is not None
        and addr.ipv4_mapped.is_loopback
    )


def validate_mcp_admin_request(request: Request, *, has_server_token: bool, stdio: bool = False) -> None:
    """Enforce browser origin and socket boundaries before a mutation or Hub relay."""
    for origin in request.headers.getlist("origin"):
        scheme, _, authority = origin.partition("://")
        if scheme.lower() not in {"http", "https"} or not _local_authority(authority):
            raise ApiError.detail(403, "MCP administration requires a loopback Origin.")
    if has_server_token:
        # Bearer middleware authenticated this request before dispatch.
        return
    peer = request.client.host if request.client else None
    hosts = request.headers.getlist("host")
    if len(hosts) != 1 or not _local_authority(hosts[0], test_client=peer == "testclient"):
        raise ApiError.detail(403, "MCP administration requires a loopback Host or server authentication.")
    if stdio and not _is_loopback_peer(peer):
        raise ApiError.detail(403, "Stdio MCP configuration requires a local client or server authentication.")


async def _parse_mcp_server_upsert(request: Request) -> McpServerUpsert:
    ensure_json_content_type(request)
    try:
        return await parse_json_body(request, McpServerUpsert, include_context=False)
    except ApiError:
        raise ApiError.detail(422, "Invalid public MCP server configuration.") from None


def build_mcp_admin_routes(
    runtime: AraRuntime,
    describe_extensions: Callable[[AraRuntime], dict[str, Any]],
    name_param: Callable[[Request], str],
    *,
    has_server_token: bool,
) -> list[Route]:
    @api_endpoint
    async def upsert(request: Request) -> JSONResponse:
        validate_mcp_admin_request(request, has_server_token=has_server_token)
        name = name_param(request)
        settings = await _parse_mcp_server_upsert(request)
        if settings.command:
            validate_mcp_admin_request(request, has_server_token=has_server_token, stdio=True)
        with map_errors(((OSError, ValueError), 400)):
            upsert_mcp_server_config(name, settings, workspace_dir=runtime.workspace_dir)
        cfg = next((cfg for cfg in runtime.configured_mcp_servers(include_disabled=True) if cfg.name == name), None)
        if cfg is None or runtime.mcp_credentials.matching(cfg) is None:
            runtime.mcp_credentials.discard(name)
        result = await runtime.request_reload()
        return reload_payload(runtime, describe_extensions, ok=True, reload=result.model_dump(mode="json"))

    @api_endpoint
    async def delete(request: Request) -> JSONResponse:
        validate_mcp_admin_request(request, has_server_token=has_server_token)
        name = name_param(request)
        with map_errors((KeyError, 404), ((OSError, ValueError), 400)):
            delete_mcp_server_config(name, workspace_dir=runtime.workspace_dir)
        runtime.mcp_credentials.discard(name)
        result = await runtime.request_reload()
        return reload_payload(runtime, describe_extensions, ok=True, reload=result.model_dump(mode="json"))

    async def update_credentials(request: Request) -> JSONResponse:
        # The root runtime owns its own overlay. Hub workers have separate runtime
        # IDs and memory and do not inherit credentials when woken or reloaded.
        try:
            validate_mcp_admin_request(request, has_server_token=has_server_token)
        except ApiError as exc:
            return JSONResponse(exc.body, status_code=exc.status_code, headers=NO_STORE)
        try:
            ensure_json_content_type(request)
            update = await parse_json_body(request, _CredentialUpdate, include_context=False)
        except ApiError as exc:
            return JSONResponse(
                {"ok": False, "detail": "Invalid MCP credential update request."},
                status_code=exc.status_code, headers=NO_STORE,
            )
        if update.runtime_id != runtime.runtime_id:
            return JSONResponse(
                {"ok": False, "code": "runtime_mismatch", "runtimeId": runtime.runtime_id},
                status_code=409, headers=NO_STORE,
            )
        configs = {cfg.name: cfg for cfg in runtime.configured_mcp_servers(include_disabled=True)}
        try:
            rejected = runtime.mcp_credentials.update(
                update.servers, configs, remove=update.remove, replace=update.replace,
            )
        except McpCredentialError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=409, headers=NO_STORE)
        result = await runtime.request_reload()
        return JSONResponse(
            {
                "ok": True, "runtimeId": runtime.runtime_id, "revision": runtime.mcp_credentials.revision,
                "rejected": rejected, "reload": result.model_dump(mode="json"),
            },
            headers=NO_STORE,
        )

    return [
        Route("/mcp/{name}", upsert, methods=["PUT"]),
        Route("/mcp/{name}", delete, methods=["DELETE"]),
        Route("/runtime/mcp-credentials", update_credentials, methods=["PUT"]),
    ]
