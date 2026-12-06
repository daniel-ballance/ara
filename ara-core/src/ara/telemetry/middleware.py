"""Pure ASGI OpenTelemetry middleware and HTTP route/method normalization.

Zero eager `opentelemetry` or `starlette` imports.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from ara.telemetry.logging import _STATE
from ara.telemetry.otel import (
    extract_trace_context,
    record_span_cancelled,
    record_span_error,
    record_span_ok,
    start_active_span,
)

_STATIC_HTTP_PATHS = frozenset({
    "/", "/index.html", "/manifest.webmanifest", "/sw.js", "/favicon.svg", "/apple-touch-icon.png",
    "/agents", "/context", "/context/instructions", "/context/uploads", "/context/artifacts", "/_internal/drain",
    "/health", "/events", "/ag-ui", "/commands", "/a2ui/action", "/reload",
    "/customizations", "/sessions", "/sessions/fork", "/threads/events", "/models", "/model",
    "/reasoning", "/permission-mode", "/files", "/projects", "/fs/dirs", "/debug/perf", "/telemetry/client",
})
_DYNAMIC_HTTP_ROUTES = (
    "/ext/{asset_id}",
    "/context/uploads/{name}",
    "/sessions/{session_id}",
    "/sessions/{session_id}/resume",
    "/threads/{thread_id}",
    *(f"/threads/{{thread_id}}/{suffix}" for suffix in (
        "events", "snapshot", "runs", "cancel", "queue", "turns", "compact", "export", "worktree",
    )),
    "/threads/{thread_id}/queue/{entry_id}",
    "/ask-user/{request_id}",
    "/projects/{project_id}",
    "/projects/{project_id}/wake",
)
_HTTP_ROUTE_PATTERNS = tuple(
    (re.compile(re.sub(r"\{[^}]+\}", "[^/]+", route)), route)
    for route in _DYNAMIC_HTTP_ROUTES
)
_PROJECT_PREFIX = re.compile(r"/p/[^/]+(?=/|$)")
_SKIP_HTTP_PATHS = frozenset({
    "/health", "/events", "/threads/events", "/threads/{thread_id}/events", "/debug/perf", "/telemetry/client", "/_internal/drain",
})
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "CONNECT", "TRACE"})


def normalize_http_route(path: str) -> str:
    """Match the server's finite route grammar, with at most one project prefix."""
    prefix = ""
    if match := _PROJECT_PREFIX.match(path):
        prefix = "/p/{project_id}"
        path = path[match.end():] or "/"
    if path in _STATIC_HTTP_PATHS:
        return prefix + path
    if path.startswith("/assets/") or path == "/assets":
        return prefix + "/assets/*"
    if path.startswith("/icons/") or path == "/icons":
        return prefix + "/icons/*"
    if path.startswith("/context/artifacts/"):
        return prefix + "/context/artifacts/{path}"
    for pattern, route in _HTTP_ROUTE_PATTERNS:
        if pattern.fullmatch(path):
            return prefix + route
    return prefix + "/*"


def skip_http_route(route: str) -> bool:
    """Return True when the normalized HTTP route should skip server-span creation."""
    return route.removeprefix("/p/{project_id}") in _SKIP_HTTP_PATHS


def normalize_http_method(method: str) -> str:
    """Return a canonical HTTP method token or `_OTHER`."""
    method = method.upper()
    return method if method in _HTTP_METHODS else "_OTHER"


_normalize_http_route = normalize_http_route
_skip_http_route = skip_http_route
_normalize_http_method = normalize_http_method


class OTelASGIMiddleware:
    """Pure ASGI middleware keeping a `SpanKind.SERVER` span open across full SSE responses."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not _STATE.otel_active:
            await self.app(scope, receive, send)
            return

        route_label = normalize_http_route(str(scope.get("path") or "/"))
        if skip_http_route(route_label):
            await self.app(scope, receive, send)
            return

        method = normalize_http_method(str(scope.get("method") or "GET"))
        raw_headers = scope.get("headers") or ()
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in raw_headers
            if isinstance(k, bytes) and isinstance(v, bytes)
        }
        parent_ctx = extract_trace_context(headers)

        status_code: int | None = None
        disconnected = False
        response_completed = False
        errored = False
        cancelled = False

        async def _receive_wrapper() -> dict[str, Any]:
            nonlocal disconnected
            msg = await receive()
            if msg.get("type") == "http.disconnect":
                disconnected = True
            return msg

        async def _send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code, response_completed
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
            elif message.get("type") == "http.response.body" and not message.get("more_body", False):
                response_completed = True
            await send(message)

        with start_active_span(
            f"HTTP {method} {route_label}",
            tracer_name="ara.core.server",
            kind="server",
            openinference_kind="CHAIN",
            parent_context=parent_ctx,
            attributes={
                "http.request.method": method,
                "http.route": route_label,
                "url.path": route_label,
            },
        ) as span:
            try:
                await self.app(scope, _receive_wrapper, _send_wrapper)
            except asyncio.CancelledError:
                cancelled = True
                record_span_cancelled(span)
                raise
            except Exception as exc:
                errored = True
                record_span_error(span, str(exc), error_type=type(exc).__name__)
                raise
            finally:
                if span is not None:
                    client_aborted = disconnected and not response_completed
                    if client_aborted and not cancelled:
                        record_span_cancelled(span)
                    if status_code is not None:
                        span.set_attribute("http.response.status_code", status_code)
                        if status_code >= 500 and not (cancelled or client_aborted):
                            errored = True
                            record_span_error(span, f"HTTP {status_code}", error_type="HTTP5xx")
                    if not (errored or client_aborted or cancelled):
                        record_span_ok(span)
