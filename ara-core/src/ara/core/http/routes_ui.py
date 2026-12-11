"""HTTP routes for client-advertised A2UI v1.0 UI component capabilities (`/ui/capabilities`)."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.a2ui.client_catalog import ClientUICapabilities
from ara.core.a2ui.negotiation import agent_capabilities
from ara.core.http.common import NO_STORE, ServerContext, api_endpoint, map_errors, parse_json_body


def build_ui_capability_routes(ctx: ServerContext) -> list[Route]:
    """Return `/ui/capabilities` routes for dynamic UI component discovery."""
    runtime = ctx.runtime

    @api_endpoint
    async def list_ui_capabilities(_request: Request) -> JSONResponse:
        clients = [caps.summary_wire() for caps in runtime.ui_capabilities.list_clients()]
        return JSONResponse({"ok": True, "clients": clients, "a2uiAgentCapabilities": agent_capabilities()}, headers=NO_STORE)

    @api_endpoint
    async def register_ui_capabilities(request: Request) -> JSONResponse:
        caps = await parse_json_body(request, ClientUICapabilities, include_context=False)
        with map_errors((ValueError, 400), ok=False):
            stored = runtime.ui_capabilities.register(caps)
        return JSONResponse({"ok": True, **stored.summary_wire()}, headers=NO_STORE)

    @api_endpoint
    async def unregister_ui_capabilities(request: Request) -> JSONResponse:
        client_id = request.path_params["client_id"]
        removed = runtime.ui_capabilities.unregister(client_id)
        return JSONResponse({"ok": True, "clientId": client_id, "removed": removed}, headers=NO_STORE)

    return [
        Route("/ui/capabilities", list_ui_capabilities, methods=["GET"]),
        Route("/ui/capabilities", register_ui_capabilities, methods=["PUT"]),
        Route("/ui/capabilities/{client_id}", unregister_ui_capabilities, methods=["DELETE"]),
    ]
