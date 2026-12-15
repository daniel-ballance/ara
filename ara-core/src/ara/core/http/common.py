"""Shared plumbing for `ara serve` route builders.

Every `build_*_routes(ctx)` module receives one `ServerContext` and writes handlers
as `@api_endpoint` closures. Handlers short-circuit with `ApiError` (raised directly
or via `parse_json_body`, `map_errors`, `canvas_errors`, `thread_id_param`, ...)
instead of repeating try/except → `JSONResponse` boilerplate; the wire format
(`{"detail": ...}` bodies, status codes) is unchanged.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Generator, Mapping
from contextlib import aclosing, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypeVar, overload

from ag_ui.encoder import EventEncoder
from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse

from ara.core.sessions import validate_session_id

if TYPE_CHECKING:
    from ara.core.canvas import CanvasError
    from ara.core.session import AraRuntime


M = TypeVar("M", bound=BaseModel)
T = TypeVar("T")

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
NO_STORE = {"Cache-Control": "no-store"}

# Default `(exception type, HTTP status)` mapping for runtime lookups (`map_errors()`).
NOT_FOUND_OR_INVALID: tuple[tuple[type[BaseException], int], ...] = (
    (FileNotFoundError, 404),
    (ValueError, 400),
)


@dataclass
class ServerContext:
    """Per-app state shared by every route builder (one per `create_agui_app` call)."""

    runtime: AraRuntime
    hub: Any | None
    shutdown_event: asyncio.Event
    events_keepalive_seconds: float = 15.0
    # In-flight non-passive HTTP requests (child workers only; read by `/_internal/drain`).
    active_requests: int = 0
    has_server_token: bool = False
    bot_service: Any | None = None


class ApiError(Exception):
    """Short-circuit an `@api_endpoint` handler with a ready JSON error response."""

    def __init__(self, status_code: int, body: Any) -> None:
        super().__init__(status_code)
        self.status_code = status_code
        self.body = body

    @classmethod
    def detail(cls, status_code: int, detail: Any, **extra: Any) -> ApiError:
        """`{**extra, "detail": detail}` body (e.g. `ok=False` first, as before)."""
        return cls(status_code, {**extra, "detail": detail})

    def to_response(self) -> JSONResponse:
        return JSONResponse(self.body, status_code=self.status_code)


def api_endpoint(fn: Callable[[Request], Awaitable[Any]]) -> Callable[[Request], Awaitable[Any]]:
    """Convert a raised `ApiError` into its JSON response."""

    @functools.wraps(fn)
    async def wrapper(request: Request) -> Any:
        try:
            return await fn(request)
        except ApiError as exc:
            return exc.to_response()

    return wrapper


@contextmanager
def map_errors(
    *pairs: tuple[type[BaseException] | tuple[type[BaseException], ...], int],
    **extra: Any,
) -> Generator[None]:
    """Translate exceptions to `ApiError.detail(status, str(exc), **extra)` (first match wins)."""
    try:
        yield
    except ApiError:
        raise
    except Exception as exc:
        for types, status in pairs or NOT_FOUND_OR_INVALID:
            if isinstance(exc, types):
                raise ApiError.detail(status, str(exc), **extra) from exc
        raise


def canvas_error_status(
    exc: CanvasError,
    *,
    not_found: int = 404,
    default: int = 409,
    codes: Mapping[str, int] | None = None,
) -> int:
    """HTTP status for a `CanvasError`: per-code override, then `not_found`, then `default`."""
    if codes and exc.code in codes:
        return codes[exc.code]
    return not_found if exc.code == "not_found" else default


def canvas_error_response(exc: CanvasError, **statuses: Any) -> JSONResponse:
    """`exc.to_dict()` JSON response with `canvas_error_status(exc, **statuses)`."""
    return JSONResponse(exc.to_dict(), status_code=canvas_error_status(exc, **statuses))


@contextmanager
def canvas_errors(
    *, not_found: int = 404, default: int = 409, codes: Mapping[str, int] | None = None
) -> Generator[None]:
    """Raise `canvas_error_response(...)` as an `ApiError` for any `CanvasError`."""
    from ara.core.canvas import CanvasError

    try:
        yield
    except CanvasError as exc:
        status = canvas_error_status(exc, not_found=not_found, default=default, codes=codes)
        raise ApiError(status, exc.to_dict()) from exc


def require_json_content_type(request: Request) -> JSONResponse | None:
    """Return a `415` response unless the request body is declared `application/json`."""
    ct = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ct != "application/json":
        return JSONResponse(
            {"detail": "Content-Type must be application/json."},
            status_code=415,
        )
    return None


def ensure_json_content_type(request: Request) -> None:
    """Raising variant of `require_json_content_type`."""
    if (err := require_json_content_type(request)) is not None:
        raise ApiError(err.status_code, {"detail": "Content-Type must be application/json."})


def validate_thread_id_param(request: Request) -> tuple[str | None, JSONResponse | None]:
    """Validate the `{thread_id}` path segment, returning `(thread_id, None)` or `(None, 400)`."""
    raw_id = request.path_params.get("thread_id", "")
    try:
        return validate_session_id(raw_id), None
    except ValueError as exc:
        return None, JSONResponse({"detail": str(exc)}, status_code=400)


def thread_id_param(request: Request, *, require_json: bool = False) -> str:
    """Raising `{thread_id}` validator (optionally checking JSON content type first)."""
    if require_json:
        ensure_json_content_type(request)
    raw_id = request.path_params.get("thread_id", "")
    try:
        return validate_session_id(raw_id)
    except ValueError as exc:
        raise ApiError.detail(400, str(exc)) from exc


@overload
async def parse_json_body[M: BaseModel](
    request: Request,
    model: type[M],
    *,
    optional: Literal[False] = False,
    include_context: bool = True,
) -> M: ...


@overload
async def parse_json_body[M: BaseModel](
    request: Request,
    model: type[M],
    *,
    optional: Literal[True],
    include_context: bool = True,
) -> M | None: ...


async def parse_json_body[M: BaseModel](
    request: Request,
    model: type[M],
    *,
    optional: bool = False,
    include_context: bool = True,
) -> M | None:
    """Validate the request body as `model`, raising `422 {"detail": errors}` on failure.

    With `optional=True`, an empty/whitespace body returns `None` instead of validating.
    """
    raw = await request.body()
    if optional and not raw.strip():
        return None
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=include_context)
        raise ApiError.detail(422, errors) from exc


async def reconcile_thread(runtime: AraRuntime, thread_id: str) -> None:
    """Reconcile a persisted thread before reading it (`404` missing / `400` invalid)."""
    with map_errors():
        await runtime.ensure_thread_reconciled(thread_id)


def event_encoder(request: Request) -> EventEncoder:
    """AG-UI encoder honoring the request `Accept` header (SSE by default)."""
    return EventEncoder(accept=request.headers.get("accept", "text/event-stream"))


def stream_events_response(
    open_stream: Callable[[], AsyncIterator[Any]], encoder: EventEncoder
) -> StreamingResponse:
    """Stream AG-UI events; `open_stream` runs lazily once the response starts."""

    async def _sse() -> AsyncIterator[str]:
        stream = open_stream()
        try:
            async for ev in stream:
                yield encoder.encode(ev)
        finally:
            aclose = getattr(stream, "aclose", None)
            if callable(aclose):
                await aclose()

    return StreamingResponse(_sse(), media_type=encoder.get_content_type())


async def wait_with_keepalive[T](
    get: Callable[[], Awaitable[T]],
    *,
    request: Request,
    shutdown_event: asyncio.Event,
    keepalive_seconds: float,
) -> AsyncGenerator[tuple[bool, T | None]]:
    """Yield `(True, item)` per item or `(False, None)` per keepalive tick until shutdown/disconnect."""

    async def _run_get() -> T:
        return await get()

    while not shutdown_event.is_set():
        if await request.is_disconnected():
            break
        get_task = asyncio.create_task(_run_get())
        stop_task = asyncio.create_task(shutdown_event.wait())
        try:
            done, pending = await asyncio.wait(
                {get_task, stop_task},
                timeout=keepalive_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        except asyncio.CancelledError:
            get_task.cancel()
            stop_task.cancel()
            await asyncio.gather(get_task, stop_task, return_exceptions=True)
            raise

        if stop_task in done or shutdown_event.is_set():
            break
        if get_task in done:
            yield True, get_task.result()
        else:
            yield False, None


def keepalive_stream[T](
    get: Callable[[], Awaitable[T]], ctx: ServerContext, request: Request
) -> Any:
    """`aclosing(wait_with_keepalive(...))` bound to the app's shutdown event and keepalive."""
    return aclosing(
        wait_with_keepalive(
            get,
            request=request,
            shutdown_event=ctx.shutdown_event,
            keepalive_seconds=ctx.events_keepalive_seconds,
        )
    )


def reload_payload(runtime: AraRuntime, describe: Callable[[AraRuntime], dict[str, Any]], **fields: Any) -> JSONResponse:
    """`no-store` JSON response with `fields` plus current commands, status chips, and extensions."""
    return JSONResponse(
        {
            **fields,
            "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
            "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            "extensions": describe(runtime),
        },
        headers=NO_STORE,
    )


def surface_commit_wire(commit: Any) -> Any:
    """`commit.to_wire_value()` or `None` for no-op Canvas commits."""
    return commit.to_wire_value() if commit is not None else None


__all__ = [
    "NOT_FOUND_OR_INVALID",
    "NO_STORE",
    "SSE_HEADERS",
    "ApiError",
    "ServerContext",
    "api_endpoint",
    "canvas_error_response",
    "canvas_error_status",
    "canvas_errors",
    "ensure_json_content_type",
    "event_encoder",
    "keepalive_stream",
    "map_errors",
    "parse_json_body",
    "reconcile_thread",
    "reload_payload",
    "require_json_content_type",
    "stream_events_response",
    "surface_commit_wire",
    "thread_id_param",
    "validate_thread_id_param",
    "wait_with_keepalive",
]
