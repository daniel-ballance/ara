"""Minimal Starlette AG-UI 1.0 HTTP SSE server exposing `AraRuntime` (`ara serve`).

Any AG-UI 1.0 client — including `ara tui --url http://127.0.0.1:8000/ag-ui` or
a future React/T3-style web UI — can connect over HTTP SSE, execute core plugin
commands, hot-reload plugins, and render A2UI surfaces and status chips.
"""

from __future__ import annotations

import asyncio
import ipaddress
import secrets
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from ag_ui.core import BaseEvent, CustomEvent, RunAgentInput
from ag_ui.encoder import EventEncoder
from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ara.core.session import WAKEUP_EVENT_NAME, AraRuntime
from ara.telemetry import (
    OTelASGIMiddleware,
    configure_telemetry,
    flush_telemetry,
    shutdown_telemetry,
)


class CommandRequest(BaseModel):
    command: str


class ModelSwitchRequest(BaseModel):
    model: str


class ReasoningEffortRequest(BaseModel):
    effort: str | None = None


class PermissionModeRequest(BaseModel):
    mode: Literal["auto", "full", "read-only"]


class AskUserAnswerRequest(BaseModel):
    answers: dict[str, list[str]] = Field(default_factory=dict)
    custom_answers: dict[str, str] = Field(default_factory=dict)
    cancelled: bool = False


class ForkSessionRequest(BaseModel):
    session_id: str | None = None
    title: str | None = None


def _is_loopback_host(host: str) -> bool:
    cleaned = host.strip().rstrip(".").lower()
    if cleaned in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _resolve_git_metadata(workspace_dir: Path) -> tuple[str, str | None]:
    """Resolve `(workspace_name, git_branch)` without spawning a subprocess.

    Inside a linked Git worktree (e.g. `.git` pointing at `.../<repo>/.git/worktrees/<id>`),
    uses the underlying repository directory name rather than an opaque worktree hash.
    """
    current = workspace_dir.resolve()
    workspace_name = current.name or "ara"
    for candidate in (current, *current.parents):
        dot_git = candidate / ".git"
        git_dir: Path | None = None
        if dot_git.is_dir():
            git_dir = dot_git
            workspace_name = candidate.name or workspace_name
        elif dot_git.is_file():
            try:
                raw_ptr = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return workspace_name, None
            if raw_ptr.lower().startswith("gitdir:"):
                target = raw_ptr.split(":", 1)[1].strip()
                resolved = Path(target)
                git_dir = resolved if resolved.is_absolute() else (candidate / resolved).resolve()
                # Linked worktrees live at `<repo>/.git/worktrees/<name>` -> recover `<repo>`.
                commondir_file = git_dir / "commondir"
                if commondir_file.is_file():
                    try:
                        rel_common = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                        common_git = (git_dir / rel_common).resolve()
                        if common_git.name == ".git" and common_git.parent.name:
                            workspace_name = common_git.parent.name
                    except OSError:
                        pass
                elif git_dir.parent.name == "worktrees" and git_dir.parent.parent.name == ".git":
                    workspace_name = git_dir.parent.parent.parent.name or workspace_name
        if git_dir is None:
            continue
        head_file = git_dir / "HEAD"
        if not head_file.is_file():
            return workspace_name, None
        try:
            head_text = head_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return workspace_name, None
        if head_text.startswith("ref:"):
            ref = head_text.split(":", 1)[1].strip()
            return workspace_name, ref.removeprefix("refs/heads/") or ref
        return workspace_name, (head_text[:7] if head_text else None)
    return workspace_name, None


def _resolve_web_dir(explicit: Path | None = None) -> Path | None:
    """Locate a built `ara-web` static bundle (`index.html`), if present."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit.expanduser().resolve())
    else:
        candidates.append(Path(__file__).resolve().parents[3] / "web" / "dist")
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


def _is_public_web_shell_path(path: str) -> bool:
    """Static UI shell paths served before the browser submits a Bearer token."""
    return (
        path in ("/", "/index.html", "/favicon.ico", "/favicon.svg")
        or path.startswith("/assets/")
    )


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


def create_agui_app(
    runtime: AraRuntime,
    *,
    auth_token: str | None = None,
    cors_origins: Sequence[str] | None = None,
    events_keepalive_seconds: float = 15.0,
    web_dir: Path | None = None,
    serve_web: bool = True,
) -> Any:
    """Create a Starlette ASGI app serving `runtime` with optional Bearer auth, CORS, and OTel."""
    shutdown_event = asyncio.Event()

    async def health(_request: Request) -> JSONResponse:
        workspace_name, git_branch = _resolve_git_metadata(runtime.workspace_dir)
        return JSONResponse(
            {
                "status": "ok",
                "threadId": runtime.thread_id,
                "model": runtime.model_label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
                "permissionMode": runtime.permission_mode,
                "activeThreads": runtime.active_thread_ids,
                "workspaceName": workspace_name,
                "workspaceDir": str(runtime.workspace_dir),
                "agentName": runtime.agent_name,
                "gitBranch": git_branch,
                "plugins": [p.model_dump(mode="json") for p in runtime.describe_plugins()],
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            }
        )

    async def list_sessions_endpoint(request: Request) -> JSONResponse:
        all_ws = request.query_params.get("all", "").lower() in ("1", "true", "yes")
        query = request.query_params.get("query") or None
        sessions = runtime.list_sessions(all_workspaces=all_ws, query=query)
        return JSONResponse(
            {"sessions": [s.model_dump(mode="json") for s in sessions]}
        )

    async def fork_session_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        source_session_id: str | None = None
        title: str | None = None
        if raw.strip():
            try:
                req = ForkSessionRequest.model_validate_json(raw)
                source_session_id = req.session_id
                title = req.title
            except ValidationError as exc:
                return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            # Stateless HTTP forks NEVER mutate server-wide `_thread_id` / `message_history`.
            summary, snapshot = runtime.fork_session(
                source_session_id=source_session_id,
                title=title,
                mutate_runtime=False,
            )
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except RuntimeError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except ValueError as exc:
            status = 409 if "ambiguous" in str(exc).lower() else 400
            return JSONResponse({"detail": str(exc)}, status_code=status)
        return JSONResponse(
            {
                "summary": summary.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
                "model": runtime.model_label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
            }
        )

    async def delete_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        try:
            deleted = runtime.delete_session(session_id, exact=True)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        if not deleted:
            return JSONResponse({"detail": f"Session not found: {session_id}"}, status_code=404)
        return JSONResponse({"deleted": True, "sessionId": session_id})

    async def resume_session_endpoint(request: Request) -> JSONResponse:
        session_id = request.path_params["session_id"]
        try:
            summary, snapshot = runtime.resume_session(session_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "summary": summary.model_dump(mode="json"),
                "snapshot": snapshot.model_dump(mode="json", by_alias=True),
                "model": runtime.model_label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
            }
        )

    async def answer_ask_user_endpoint(request: Request) -> JSONResponse:
        request_id = request.path_params["request_id"]
        raw = await request.body()
        try:
            req = AskUserAnswerRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        resolved = runtime.answer_ask_user(
            request_id,
            req.answers,
            req.custom_answers,
            cancelled=req.cancelled,
        )
        if not resolved:
            return JSONResponse(
                {"detail": f"No pending question for request_id: {request_id}"},
                status_code=404,
            )
        return JSONResponse({"ok": True, "requestId": request_id})

    async def background_events_endpoint(request: Request) -> Response:
        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)
        want_thread = (request.query_params.get("thread_id") or "").strip() or None
        queue: asyncio.Queue[BaseEvent] = asyncio.Queue(maxsize=256)

        def _enqueue(ev: BaseEvent) -> None:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(ev)
            except asyncio.QueueFull:
                pass

        def _push_event(ev: BaseEvent) -> None:
            _enqueue(ev)

        def _push_wakeup(prompt: str, target_thread_id: str | None = None) -> None:
            # Scope wakeups to the subscribed conversation thread when specified.
            if want_thread and target_thread_id and target_thread_id != want_thread:
                return
            _enqueue(
                CustomEvent(
                    name=WAKEUP_EVENT_NAME,
                    value={"prompt": prompt, "thread_id": target_thread_id},
                )
            )

        async def _sse() -> AsyncIterator[str]:
            runtime.add_event_listener(_push_event)
            runtime.add_wakeup_listener(_push_wakeup)
            try:
                yield ": connected\n\n"
                while not shutdown_event.is_set():
                    if await request.is_disconnected():
                        break
                    get_task = asyncio.create_task(queue.get())
                    stop_task = asyncio.create_task(shutdown_event.wait())
                    try:
                        done, pending = await asyncio.wait(
                            {get_task, stop_task},
                            timeout=events_keepalive_seconds,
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
                        yield encoder.encode(get_task.result())
                    else:
                        yield ": keepalive\n\n"
            finally:
                runtime.remove_event_listener(_push_event)
                runtime.remove_wakeup_listener(_push_wakeup)

        return StreamingResponse(
            _sse(),
            media_type=encoder.get_content_type(),
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def list_models_endpoint(_request: Request) -> JSONResponse:
        models = await runtime.discover_models()
        return JSONResponse(
            {
                "active": runtime.model_label,
                "activeDisplayName": runtime.model_display_name,
                "models": [m.model_dump(mode="json") for m in models],
            }
        )

    async def switch_model_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        try:
            req = ModelSwitchRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            label = runtime.set_model(req.model)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "model": label,
                "modelDisplayName": runtime.model_display_name,
                "reasoningEffort": runtime.reasoning_effort,
                "contextWindow": runtime.context_window,
            }
        )

    async def set_reasoning_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        try:
            req = ReasoningEffortRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        try:
            effort = runtime.set_reasoning_effort(req.effort)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse({"reasoningEffort": effort})

    async def set_permission_mode_endpoint(request: Request) -> JSONResponse:
        raw = await request.body()
        try:
            req = PermissionModeRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)
        runtime.set_permission_mode(req.mode)
        return JSONResponse({"permissionMode": runtime.permission_mode})

    async def list_files_endpoint(request: Request) -> JSONResponse:
        query = request.query_params.get("q") or request.query_params.get("query") or None
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 200
        except ValueError:
            limit = 200
        files = runtime.list_workspace_files(query=query, limit=limit)
        return JSONResponse({"files": files})

    async def agui_run(request: Request) -> Response:
        raw = await request.body()
        try:
            run_input = RunAgentInput.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)

        async def _sse() -> AsyncIterator[str]:
            stream = runtime.stream_run(run_input=run_input)
            try:
                async for ev in stream:
                    yield encoder.encode(ev)
            finally:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()

        return StreamingResponse(_sse(), media_type=encoder.get_content_type())

    async def run_command(request: Request) -> Response:
        raw = await request.body()
        try:
            cmd_req = CommandRequest.model_validate_json(raw)
        except ValidationError as exc:
            return JSONResponse({"detail": exc.errors()}, status_code=422)

        accept = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept)

        async def _sse() -> AsyncIterator[str]:
            stream = runtime.execute_command(cmd_req.command)
            try:
                async for ev in stream:
                    yield encoder.encode(ev)
            finally:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()

        try:
            # Validate command existence eagerly so unknown commands return 404.
            cmd_name = cmd_req.command.strip().split(maxsplit=1)[0].lower()
            if cmd_name not in runtime.plugins.commands():
                return JSONResponse({"detail": f"Unknown command: {cmd_name}"}, status_code=404)
        except IndexError:
            return JSONResponse({"detail": "Empty command"}, status_code=400)

        return StreamingResponse(_sse(), media_type=encoder.get_content_type())

    async def reload_plugins(_request: Request) -> JSONResponse:
        result = runtime.reload_plugins()
        return JSONResponse(
            {
                **result.model_dump(mode="json"),
                "commands": [c.model_dump(mode="json") for c in runtime.list_commands()],
                "statusChips": [c.model_dump(mode="json") for c in runtime.status_chips()],
            }
        )

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            shutdown_event.set()
            await runtime.aclose()
            flush_telemetry()

    routes: list[Any] = [
        Route("/health", health, methods=["GET"]),
        Route("/events", background_events_endpoint, methods=["GET"]),
        Route("/ag-ui", agui_run, methods=["POST"]),
        Route("/ask-user/{request_id}", answer_ask_user_endpoint, methods=["POST"]),
        Route("/commands", run_command, methods=["POST"]),
        Route("/reload", reload_plugins, methods=["POST"]),
        Route("/sessions", list_sessions_endpoint, methods=["GET"]),
        Route("/sessions/fork", fork_session_endpoint, methods=["POST"]),
        Route("/sessions/{session_id}", delete_session_endpoint, methods=["DELETE"]),
        Route("/sessions/{session_id}/resume", resume_session_endpoint, methods=["POST"]),
        Route("/models", list_models_endpoint, methods=["GET"]),
        Route("/model", switch_model_endpoint, methods=["POST"]),
        Route("/reasoning", set_reasoning_endpoint, methods=["POST"]),
        Route("/permission-mode", set_permission_mode_endpoint, methods=["POST"]),
        Route("/files", list_files_endpoint, methods=["GET"]),
    ]

    resolved_web_dir = _resolve_web_dir(web_dir) if serve_web else None
    if resolved_web_dir is not None:
        index_html = resolved_web_dir / "index.html"

        async def web_index(_request: Request) -> FileResponse:
            return FileResponse(index_html, media_type="text/html; charset=utf-8")

        routes.append(Route("/", web_index, methods=["GET", "HEAD"]))
        routes.append(Route("/index.html", web_index, methods=["GET", "HEAD"]))
        assets_dir = resolved_web_dir / "assets"
        if assets_dir.is_dir():
            routes.append(
                Mount("/assets", app=StaticFiles(directory=str(assets_dir)), name="web-assets")
            )

    starlette_app = Starlette(
        lifespan=_lifespan,
        routes=routes,
    )
    app: Any = starlette_app
    resolved_origins = [o.strip() for o in (cors_origins or ()) if o.strip()]
    if auth_token:
        app = _BearerAuthMiddleware(
            app,
            token=auth_token,
            allow_cors_preflight=bool(resolved_origins),
            allow_public_web_shell=resolved_web_dir is not None,
        )
    if resolved_origins:
        app = CORSMiddleware(
            app,
            allow_origins=resolved_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Accept", "traceparent", "tracestate"],
        )
    wrapped: Any = OTelASGIMiddleware(app)
    wrapped.shutdown_event = shutdown_event
    return wrapped


def serve_agui(
    *,
    agent_name: str | None = None,
    model_override: str | None = None,
    host: str | None = None,
    port: int | None = None,
    permission_mode: str | None = None,
    token: str | None = None,
    cors_origins: Sequence[str] | None = None,
) -> None:
    """Load an Ara agent into `AraRuntime` and serve it via Uvicorn on `http://host:port/ag-ui`."""
    import os
    import uvicorn
    from typing import cast
    from pydantic_ai_harness.permissions import PermissionMode

    from ara._shims.main._spec import AGENTS_DIR
    from ara.main import load_agent
    from ara.settings import get_settings, load_dotenv_into_environ

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    settings = get_settings()
    resolved_agent = agent_name or settings.agent
    resolved_host = host or settings.server.host
    resolved_port = port if port is not None else settings.server.port
    resolved_token = (
        token
        if token is not None
        else (settings.server.token.get_secret_value() if settings.server.token else None)
    )
    resolved_cors = (
        list(cors_origins) if cors_origins is not None else list(settings.server.cors_origins)
    )
    raw_mode = permission_mode or settings.tui.permission_mode
    if raw_mode not in ("full", "auto", "read-only"):
        raise ValueError(f"Invalid permission mode {raw_mode!r}; expected full, auto, or read-only.")

    if not resolved_token and (not _is_loopback_host(resolved_host) or resolved_cors):
        sys.stderr.write(
            f"Warning: starting `ara serve` on {resolved_host!r}"
            f"{' with CORS enabled' if resolved_cors else ''} without "
            "`ARA_SERVER_TOKEN` / `--token` leaves the agent unauthenticated.\n"
        )
        sys.stderr.flush()

    spec_path = AGENTS_DIR / f"{resolved_agent}.yaml"
    if not spec_path.is_file():
        raise FileNotFoundError(f"Agent spec not found: {spec_path}")

    configure_telemetry(service_name="ara-core", settings=settings.telemetry)
    try:
        selected_model = model_override or settings.model
        agent = load_agent(spec_path, model=selected_model)
        runtime = AraRuntime(
            agent,
            model=selected_model,
            workspace_dir=Path.cwd().resolve(),
            permission_mode=cast(PermissionMode, raw_mode),
            enable_persistence=True,
        )
        app = create_agui_app(
            runtime,
            auth_token=resolved_token,
            cors_origins=resolved_cors,
            web_dir=settings.server.web_dir,
        )

        class _GracefulSSEServer(uvicorn.Server):
            """Signal open `/events` SSE streams to close immediately on SIGINT/SIGTERM."""

            def handle_exit(self, sig: int, frame: Any) -> None:
                app.shutdown_event.set()
                super().handle_exit(sig, frame)

        config = uvicorn.Config(
            app,
            host=resolved_host,
            port=resolved_port,
            timeout_graceful_shutdown=3,
        )
        _GracefulSSEServer(config).run()
    finally:
        shutdown_telemetry()
