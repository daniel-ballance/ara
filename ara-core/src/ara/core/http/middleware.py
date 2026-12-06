"""Pure ASGI middleware for `ara serve`: Bearer auth, thread ownership, Hub prefix stripping, drain admission."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse

from ara.core.http.web_shell import _is_public_web_shell_path

if TYPE_CHECKING:
    from ara.core.http.common import ServerContext


ASGIApp = Callable[..., Any]


class _BearerAuthMiddleware:
    """Pure ASGI Bearer token guard (SSE-safe, byte-level constant-time comparison, RFC 7235)."""

    def __init__(
        self,
        app: Any,
        *,
        token: str,
        allow_cors_preflight: bool = False,
        allow_public_web_shell: bool = False,
    ) -> None:
        self._app = app
        self._expected_bytes = token.encode("utf-8")
        self._allow_preflight = allow_cors_preflight
        self._allow_public_web_shell = allow_public_web_shell

    def _is_authorized(self, raw_header: bytes) -> bool:
        parts = raw_header.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != b"bearer":
            return False
        return secrets.compare_digest(parts[1].strip(), self._expected_bytes)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            method = str(scope.get("method") or "").upper()
            path = str(scope.get("path") or "")
            is_public_static = (
                self._allow_public_web_shell
                and method in ("GET", "HEAD")
                and _is_public_web_shell_path(path)
            )
            if not is_public_static and not (self._allow_preflight and method == "OPTIONS"):
                raw_auth = b""
                for key, value in scope.get("headers") or ():
                    if isinstance(key, bytes) and key.lower() == b"authorization":
                        raw_auth = value if isinstance(value, bytes) else b""
                        break
                if not self._is_authorized(raw_auth):
                    resp = JSONResponse(
                        {"detail": "Unauthorized"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                    await resp(scope, receive, send)
                    return
        await self._app(scope, receive, send)


def owned_threads_middleware(app: ASGIApp, ctx: ServerContext) -> ASGIApp:
    """Reject `/threads/{id}/*` requests for threads this runtime does not own (404/400)."""
    runtime = ctx.runtime

    async def owned_threads(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            path = scope["path"]
            if path.startswith("/threads/") and path != "/threads/events":
                thread_id = path[len("/threads/"):].split("/", 1)[0]
                try:
                    runtime.owned_session(thread_id)
                except FileNotFoundError as exc:
                    await JSONResponse({"detail": str(exc)}, status_code=404)(scope, receive, send)
                    return
                except ValueError as exc:
                    await JSONResponse({"detail": str(exc)}, status_code=400)(scope, receive, send)
                    return
        await app(scope, receive, send)

    return owned_threads


class _PrimaryProjectPrefixStripper:
    """Route `/p/{primary_id}/*` directly into the in-process primary runtime."""

    def __init__(self, inner: Any, primary_id: str) -> None:
        self._inner = inner
        self._prefix = f"/p/{primary_id}"

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path") or "")
            if path == self._prefix or path.startswith(self._prefix + "/"):
                new_path = path[len(self._prefix) :] or "/"
                scope = {**scope, "path": new_path}
        await self._inner(scope, receive, send)


def drain_admission_middleware(app: ASGIApp, ctx: ServerContext) -> ASGIApp:
    """Hub child-worker admission: 503 while draining and count active (non-passive) requests.

    `HubWorkers` drain semantics: `/_internal/*` and passive worker routes (see
    `ara.core.hub.is_passive_worker_route`) are never counted or refused; every other
    HTTP request increments `ctx.active_requests` for its full lifetime so
    `/_internal/drain` refuses while any is in flight.
    """
    runtime = ctx.runtime

    async def admission(scope: dict[str, Any], receive: Any, send: Any) -> None:
        from ara.core.hub import is_passive_worker_route

        path = scope.get("path", "")
        method = scope.get("method", "")
        active = (
            scope["type"] == "http" and not path.startswith("/_internal/")
            and not is_passive_worker_route(method, path)
        )
        if active and runtime.is_draining:
            await JSONResponse({"detail": "Worker is draining."}, status_code=503)(scope, receive, send)
            return
        if active:
            ctx.active_requests += 1
        try:
            await app(scope, receive, send)
        finally:
            if active:
                ctx.active_requests -= 1

    return admission
