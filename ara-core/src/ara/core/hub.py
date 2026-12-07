"""Option B Multi-Project Hub: one isolated `ara serve` worker per project + Scratch.

The workspace where `ara serve` starts runs in-process as the primary runtime
(so legacy `/` routes have zero overhead). Additional registered projects and
the always-available Scratch workspace (`~/.config/ara/scratch/` with `py.yaml`)
are lazily spawned as isolated child `ara serve` processes in their real `cwd`,
and reverse-proxied at `/p/{project_id}/*` over `httpx2` (including live SSE).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import secrets
import socket
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
from pydantic import ValidationError
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ara.core.projects import Project, ProjectRegistry
from ara.core.protocol import JOURNAL_GAP_EVENT_NAME
from ara.perf_summary import PerfQuery, PerfReport, SpawnRow, TurnStats, WorkerPerf, summarize
from ara.providers._http import create_async_http_client
from ara.settings import TelemetrySettings, get_settings
from ara.telemetry import (
    client_perf_enabled, inject_trace_headers, log_event, normalize_http_method,
    normalize_http_route, otel_active, perf_enabled, record_span_cancelled,
    record_span_error, record_span_ok, safe_log_name, skip_http_route,
    start_active_span, telemetry_status,
)

logger = logging.getLogger("ara.core.hub")
_WORKER_PERF_TIMEOUT = 2.0

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)


def _allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_passive_worker_route(method: str, path: str) -> bool:
    return method in ("GET", "HEAD") and (
        path in {"/health", "/debug/perf", "/customizations", "/events", "/threads/events"}
        or re.fullmatch(r"/threads/[^/]+/events", path) is not None
    )


def _signal_process(proc: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    if os.name == "posix" and isinstance(proc, asyncio.subprocess.Process):
        try:
            os.killpg(proc.pid, sig)
            return
        except ProcessLookupError:
            pass
    if sig == signal.SIGTERM:
        proc.terminate()
    else:
        proc.kill()


async def _finish_cleanup(task: asyncio.Task[None]) -> None:
    """Defer caller cancellation until the separately owned cleanup completes."""
    cancelled: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                cancelled = exc
        task.result()
    if cancelled is not None:
        raise cancelled


@dataclass
class ChildWorker:
    """One running child `ara serve` process (or ASGI test target) for a project."""

    project_id: str
    base_url: str
    token: str | None = None
    process: asyncio.subprocess.Process | None = None
    asgi_app: Any | None = None
    started_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    runtime_id: str | None = None
    started_mono: float = field(default_factory=time.monotonic)
    last_active_mono: float = field(default_factory=time.monotonic)
    active_leases: int = 0
    draining: bool = False

    @property
    def is_alive(self) -> bool:
        if self.asgi_app is not None:
            return True
        return self.process is not None and self.process.returncode is None


ChildFactory = Callable[[Project], Awaitable[ChildWorker]]


class ProjectHub:
    """Manages `ProjectRegistry` and lazy per-project child `ara serve` workers."""

    def __init__(
        self,
        *,
        primary_workspace: Path,
        primary_agent: str = "ara",
        primary_model: str | None = None,
        primary_permission_mode: str = "auto",
        registry: ProjectRegistry | None = None,
        primary_project: Project | None = None,
        worker_idle_timeout_seconds: int = 1800,
        worker_idle_check_interval_seconds: float = 60.0,
        child_factory: ChildFactory | None = None,
        telemetry_settings: TelemetrySettings | None = None,
        extra_project_lookup: Callable[[str], Project | None] | None = None,
        worker_spawn_hook: Callable[[Project], tuple[str | None, dict[str, str]]] | None = None,
    ) -> None:
        self.registry = registry or ProjectRegistry()
        self.primary_project = primary_project or self.registry.ensure_workspace(
            primary_workspace, agent=primary_agent,
        )
        self._primary_model = primary_model
        self._primary_permission_mode = primary_permission_mode
        self._child_factory = child_factory
        self._telemetry_settings = telemetry_settings
        self._extra_project_lookup = extra_project_lookup
        self._worker_spawn_hook = worker_spawn_hook
        self._workers: dict[str, ChildWorker] = {}
        self._spawns: deque[SpawnRow] = deque(maxlen=256)
        self._spawn_locks: dict[str, asyncio.Lock] = {}
        self._starting: dict[str, asyncio.Task[Any]] = {}
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        self._http = create_async_http_client(timeout=None)
        self._idle_timeout = worker_idle_timeout_seconds
        self._idle_interval = worker_idle_check_interval_seconds
        self._reaper_task: asyncio.Task[None] | None = None
        self._wake_events: dict[str, asyncio.Event] = {}

    @property
    def primary_id(self) -> str:
        return self.primary_project.id

    def list_projects(self) -> list[dict[str, Any]]:
        """List all projects (Scratch + registered) annotated with live worker status."""
        items: list[dict[str, Any]] = []
        for proj in self.registry.list(primary_id=self.primary_id):
            is_primary = proj.id == self.primary_id
            worker = self._workers.get(proj.id)
            worker_status = (
                "in-process"
                if is_primary
                else ("running" if (worker is not None and worker.is_alive) else "stopped")
            )
            items.append(
                {
                    **proj.model_dump(mode="json"),
                    "baseUrl": f"/p/{proj.id}",
                    "workerStatus": worker_status,
                }
            )
        return items

    def recent_spawns(self) -> list[SpawnRow]:
        return list(self._spawns)

    async def worker_perf(
        self, query: PerfQuery, *, primary_turns: TurnStats, primary_active_turns: int,
    ) -> list[WorkerPerf]:
        async def inspect_project(project_id: str) -> WorkerPerf:
            if project_id == self.primary_id:
                return WorkerPerf(
                    project_id=project_id, status="in-process",
                    active_turns=primary_active_turns, turns=primary_turns,
                )
            worker = self._workers.get(project_id)
            if worker is None or not worker.is_alive:
                return WorkerPerf(project_id=project_id, status="stopped")
            try:
                headers = {"Authorization": f"Bearer {worker.token}"} if worker.token else {}
                async with asyncio.timeout(_WORKER_PERF_TIMEOUT), AsyncExitStack() as stack:
                    client = self._http
                    if worker.asgi_app is not None:
                        from httpx2 import ASGITransport

                        client = await stack.enter_async_context(create_async_http_client(
                            transport=ASGITransport(app=worker.asgi_app), timeout=_WORKER_PERF_TIMEOUT,
                        ))
                    response = await client.get(
                        f"{worker.base_url.rstrip('/')}/debug/perf", params=query.params(),
                        headers=headers, follow_redirects=False,
                    )
                    response.raise_for_status()
                    report = PerfReport.model_validate_json(response.content)
                    if report.source == "runtime" and report.snapshot is not None and worker.is_alive:
                        return WorkerPerf(
                            project_id=project_id, status="running", turns=report.summary.turns,
                            active_turns=report.snapshot.active_turns,
                        )
            except Exception:
                # Diagnostics remain available when a child cannot answer.
                pass
            return WorkerPerf(project_id=project_id, status="unavailable")

        return await asyncio.gather(*(inspect_project(item["id"]) for item in self.list_projects()))

    def _lock_for(self, project_id: str) -> asyncio.Lock:
        lock = self._spawn_locks.get(project_id)
        if lock is None:
            lock = asyncio.Lock()
            self._spawn_locks[project_id] = lock
        return lock

    def _lookup_project(self, project_id: str) -> Project | None:
        proj = self.registry.get(project_id, primary_id=self.primary_id)
        if proj is None and self._extra_project_lookup is not None:
            proj = self._extra_project_lookup(project_id)
        return proj

    async def ensure_worker(self, project_id: str, *, lease: bool = False) -> ChildWorker:
        """Return a live `ChildWorker` for `project_id`, spawning it lazily if needed."""
        if self._closed:
            raise RuntimeError("ProjectHub is closed.")
        proj = self._lookup_project(project_id)
        if proj is None:
            raise FileNotFoundError(f"Unknown project: {project_id}")

        async with self._lock_for(project_id):
            if self._closed:
                raise RuntimeError("ProjectHub is closed.")
            proj = self._lookup_project(project_id)
            if proj is None:
                raise FileNotFoundError(f"Unknown project: {project_id}")
            existing = self._workers.get(project_id)
            if existing is not None and existing.is_alive:
                existing.last_used_at = time.time()
                existing.last_active_mono = time.monotonic()
                if lease:
                    existing.active_leases += 1
                return existing

            if existing is not None:
                self._workers.pop(project_id, None)
                await self._terminate_worker(existing)
                if self._closed:
                    raise RuntimeError("ProjectHub is closed.")

            stats: dict[str, int | float | str] = {
                "worker_kind": "in_process" if self._child_factory is not None else "subprocess",
            }
            measuring = perf_enabled()
            started = time.monotonic() if measuring else 0.0
            with start_active_span("ara.hub.worker_spawn", tracer_name=__name__) as span:
                outcome = "ok"
                task = asyncio.current_task()
                assert task is not None
                self._starting[project_id] = task
                try:
                    if self._child_factory is not None:
                        worker = await self._child_factory(proj)
                        if measuring:
                            stats.update(
                                launch_ms=(time.monotonic() - started) * 1000,
                                ready_ms=0.0, health_attempts=0,
                            )
                    else:
                        worker = await self._spawn_subprocess_worker(proj, stats if measuring else None)
                    if self._closed:
                        await self._terminate_worker(worker)
                        raise RuntimeError("ProjectHub is closed.")
                    self._workers[project_id] = worker
                    worker.last_active_mono = time.monotonic()
                    if lease:
                        worker.active_leases += 1
                    if wake := self._wake_events.pop(project_id, None):
                        wake.set()
                    record_span_ok(span)
                    return worker
                except asyncio.CancelledError:
                    outcome = "cancelled"
                    record_span_cancelled(span)
                    raise
                except Exception as exc:
                    outcome = "error"
                    record_span_error(span, str(exc), error_type=type(exc).__name__)
                    raise
                finally:
                    del self._starting[project_id]
                    if span is not None:
                        span.set_attributes({f"ara.hub.{key}": value for key, value in stats.items()})
                    if measuring:
                        duration_ms = (time.monotonic() - started) * 1000
                        self._spawns.append(SpawnRow(
                            ended_at=datetime.now(UTC), service=telemetry_status()["service_name"],
                            outcome=outcome, duration_ms=duration_ms, **stats,
                        ))
                        log_event(
                            logger, logging.INFO, "Project worker startup finished",
                            event="hub.worker_spawn", outcome=outcome, duration_ms=duration_ms, **stats,
                        )

    async def _spawn_subprocess_worker(
        self, proj: Project, stats: dict[str, int | float | str] | None = None,
    ) -> ChildWorker:
        """Spawn an isolated `ara serve --no-web --no-hub` worker in `proj.path`."""
        port = _allocate_loopback_port()
        token = secrets.token_urlsafe(24)
        base_url = f"http://127.0.0.1:{port}"
        cwd = Path(proj.path)
        cwd.mkdir(parents=True, exist_ok=True)

        cmd = [
            sys.executable, "-m", "ara.cli", "serve",
            "--agent", proj.agent or ("py" if proj.is_scratch else "ara"),
            "--host", "127.0.0.1", "--port", str(port),
            "--permission-mode", self._primary_permission_mode,
            "--no-web", "--no-hub",
            "--project-mode", proj.mode, "--project-id", proj.id,
        ]
        if proj.is_scratch:
            cmd.append("--chats-worker")
        override_model, extra_env = self._worker_spawn_hook(proj) if self._worker_spawn_hook else (None, {})
        effective_model = override_model or self._primary_model
        if effective_model:
            cmd.extend(["--model", effective_model])

        env = dict(os.environ)
        env["ARA_SERVER_TOKEN"] = token
        env["PYDANTIC_AI_NO_BANNER"] = "1"
        if extra_env:
            env.update(extra_env)

        if (cfg := self._telemetry_settings) is not None:
            logs_dir = (
                cfg.log_file.expanduser().resolve().parent
                if cfg.log_file is not None else get_settings().resolved_config_dir / "logs"
            )
            service = safe_log_name(cfg.service_name or "ara-core")
            project_id = safe_log_name(proj.id)
            log_path = (logs_dir / f"{service}.worker-{project_id}.jsonl").resolve()
            env.update(cfg.worker_env(log_file=log_path))

        launched_at = time.monotonic() if stats is not None else 0.0
        # Shield process creation so cancellation cannot lose a newly spawned child.
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=(os.name == "posix"),
        ))
        try:
            proc = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            async def reap_spawn() -> None:
                try:
                    child = await spawn
                except Exception:
                    return
                await self._reap_process(child)

            await _finish_cleanup(asyncio.create_task(reap_spawn()))
            raise
        worker = ChildWorker(proj.id, base_url, token=token, process=proc)
        ready_started = time.monotonic()
        if stats is not None:
            stats["launch_ms"] = (ready_started - launched_at) * 1000
        attempts = 0
        try:
            # Wait until `/health` returns 200 or the child exits early.
            deadline = ready_started + 25.0
            headers = {"Authorization": f"Bearer {token}"}
            while time.monotonic() < deadline:
                if proc.returncode is not None:
                    stderr_text = ""
                    if proc.stderr is not None:
                        try:
                            stderr_bytes = await asyncio.wait_for(proc.stderr.read(4096), timeout=0.5)
                            stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
                        except Exception:
                            pass
                    raise RuntimeError(
                        f"Worker for project {proj.id!r} exited early (code {proc.returncode})"
                        + (f": {stderr_text}" if stderr_text else "")
                    )
                attempts += 1
                try:
                    resp = await self._http.get(f"{base_url}/health", headers=headers, timeout=1.5)
                    if resp.status_code == 200:
                        worker.runtime_id = resp.json().get("runtimeId")
                        return worker
                except Exception:
                    pass
                await asyncio.sleep(0.15)

            raise RuntimeError(f"Timed out waiting for project worker {proj.id!r} to become healthy.")
        except (Exception, asyncio.CancelledError):
            await self._terminate_worker(worker)
            raise
        finally:
            if stats is not None:
                stats.update(ready_ms=(time.monotonic() - ready_started) * 1000, health_attempts=attempts)

    async def stop_worker(self, project_id: str) -> None:
        async with self._lock_for(project_id):
            worker = self._workers.pop(project_id, None)
            if worker is not None:
                await self._terminate_worker(worker)

    async def _terminate_worker(self, worker: ChildWorker) -> None:
        if worker.process is not None:
            await _finish_cleanup(asyncio.create_task(self._reap_process(worker.process)))

    @staticmethod
    async def _reap_process(proc: asyncio.subprocess.Process) -> None:
        try:
            if proc.returncode is None:
                try:
                    _signal_process(proc, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except TimeoutError:
            try:
                if proc.returncode is None:
                    _signal_process(proc, signal.SIGKILL)
            except ProcessLookupError:
                pass
            # A pending wait may also be waiting for stderr to disconnect.
            # Check returncode after each wait so buffered stderr cannot block reaping.
            while True:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                    return
                except TimeoutError:
                    if proc.returncode is not None:
                        return

    @staticmethod
    def release_worker_lease(worker: ChildWorker) -> None:
        worker.active_leases -= 1
        worker.last_active_mono = time.monotonic()

    def start(self) -> None:
        if self._idle_timeout and self._reaper_task is None:
            self._reaper_task = asyncio.create_task(self._reaper_loop())

    async def _reaper_loop(self) -> None:
        while True:
            await asyncio.sleep(self._idle_interval)
            for project_id in tuple(self._workers):
                try:
                    await self.drain_worker(project_id, idle_only=True)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("Idle worker reap failed for project %s", project_id, exc_info=True)

    async def drain_worker(self, project_id: str, *, idle_only: bool = False) -> bool:
        """Stop a quiescent worker while holding the project's admission lock."""
        if project_id == self.primary_id or self._closed or (idle_only and not self._idle_timeout):
            return False
        async with self._lock_for(project_id):
            worker = self._workers.get(project_id)
            if worker is None:
                return True
            if not worker.is_alive:
                self._workers.pop(project_id, None)
                await self._terminate_worker(worker)
                return True
            if self._closed or worker.active_leases or (
                idle_only and time.monotonic() - worker.last_active_mono < self._idle_timeout
            ):
                return False
            worker.draining = True
            try:
                headers = {"Authorization": f"Bearer {worker.token}"} if worker.token else {}
                async with asyncio.timeout(2):
                    if worker.asgi_app is None:
                        reply = await self._http.post(
                            f"{worker.base_url}/_internal/drain", headers=headers, timeout=2,
                        )
                    else:
                        from httpx2 import ASGITransport

                        async with create_async_http_client(transport=ASGITransport(app=worker.asgi_app)) as client:
                            reply = await client.post(f"{worker.base_url}/_internal/drain", headers=headers)
                accepted = reply.status_code == 200
            except Exception:
                accepted = False
            finally:
                worker.draining = False
            if accepted or not worker.is_alive:
                self._workers.pop(project_id, None)
                await self._terminate_worker(worker)
                return True
            worker.last_active_mono = time.monotonic()
            return False

    async def _sleeping_response(self, request: Request, project: Project, path: str):
        from starlette.responses import StreamingResponse

        if path == "/health":
            payload: dict[str, Any] = {
                "status": "sleeping", "workerStatus": "stopped", "runtimeId": None,
                "projectMode": project.mode, "isScratch": project.is_scratch,
                "workspaceDir": project.path, "workspaceName": project.name,
                "agentName": project.agent, "gitBranch": project.git_branch,
                "lastSeq": 0, "activeThreads": [], "threadStatuses": {},
            }
            if client_perf_enabled():
                payload["clientPerfVersion"] = 1
                if otel_active():
                    payload["turnTraceContext"] = True
            return JSONResponse(payload)
        if path == "/customizations":
            return JSONResponse({"revision": "sleeping", "styles": [], "scripts": [], "themes": [], "untrusted": []})
        if path == "/sessions":
            from ara.core.sessions import SessionStore

            try:
                limit = max(1, min(int(request.query_params.get("limit", "50")), 200))
            except ValueError:
                limit = 50
            sessions = await asyncio.to_thread(
                SessionStore().list, workspace_dir=Path(project.path), limit=limit,
                query=request.query_params.get("query"),
                include_archived=request.query_params.get("include_archived", "true").lower() not in {"0", "false", "no"},
            )
            return JSONResponse({"sessions": [item.model_dump(mode="json") for item in sessions]})
        wake = self._wake_events.setdefault(project.id, asyncio.Event())

        async def events():
            from pydantic_core import to_json

            yield ": sleeping\n\n"
            while not self._closed:
                try:
                    await asyncio.wait_for(wake.wait(), timeout=15)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                worker = self._workers.get(project.id)
                if worker is not None and worker.is_alive:
                    payload = to_json({
                        "type": "CUSTOM", "name": JOURNAL_GAP_EVENT_NAME,
                        "value": {"lastSeq": 0, "restarted": True, "runtimeId": worker.runtime_id},
                    })
                    yield b"data: " + payload + b"\n\n"
                break

        return StreamingResponse(
            events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def proxy_request(
        self,
        request: Request,
        *,
        project_id: str,
        subpath: str,
    ) -> ASGIApp:
        """Return an ASGI relay that owns the upstream connection for the full response."""
        normalized_sub = "/" + subpath.lstrip("/")
        route = normalize_http_route(f"/p/{project_id}{normalized_sub}")
        passive = skip_http_route(route)
        method = normalize_http_method(request.method)

        async def __call__(scope: Scope, receive: Receive, send: Send) -> None:
            span_context = nullcontext() if passive else start_active_span(
                "ara.hub.proxy", kind="client", tracer_name=__name__,
                attributes={"http.route": route, "http.request.method": method},
            )
            measuring = not passive and perf_enabled()
            started = time.monotonic() if measuring else 0.0
            stats: dict[str, Any] = {}
            outcome = "ok"
            with span_context as span:
                try:
                    data = bytearray()
                    async for chunk in request.stream():
                        if len(data) + len(chunk) > 32 * 1024 * 1024:
                            await JSONResponse({"detail": "Proxy payload exceeds 32 MiB."}, status_code=413)(scope, receive, send)
                            return
                        data.extend(chunk)
                    body = bytes(data)
                    status: int | None = None
                    relay_error: Exception | None = None
                    response_completed = False
                    async with anyio.create_task_group() as tasks:
                        async def watch_disconnect() -> None:
                            while (await receive())["type"] != "http.disconnect":
                                pass
                            if not response_completed:
                                tasks.cancel_scope.cancel()

                        async def send_response(message: Message) -> None:
                            nonlocal response_completed
                            try:
                                await send(message)
                            except OSError as exc:
                                raise ClientDisconnect from exc
                            if message["type"] == "http.response.body" and not message.get("more_body"):
                                response_completed = True

                        tasks.start_soon(watch_disconnect)
                        try:
                            status = await self._relay(
                                request, scope, receive, send_response, project_id=project_id,
                                subpath=normalized_sub, body=body, stats=stats if measuring else None,
                                propagate_trace=span is not None,
                            )
                        except Exception as exc:
                            relay_error = exc
                        finally:
                            tasks.cancel_scope.cancel()
                    if relay_error is not None:
                        raise relay_error
                    if status is None:
                        outcome = "cancelled"
                        record_span_cancelled(span)
                    else:
                        if span is not None:
                            span.set_attribute("http.response.status_code", status)
                        if status >= 500:
                            outcome = "error"
                            record_span_error(span, f"HTTP {status}", error_type="HTTP5xx")
                        else:
                            record_span_ok(span)
                except ClientDisconnect:
                    outcome = "cancelled"
                    record_span_cancelled(span)
                except asyncio.CancelledError:
                    outcome = "cancelled"
                    record_span_cancelled(span)
                    raise
                except Exception as exc:
                    outcome = "error"
                    record_span_error(span, str(exc), error_type=type(exc).__name__)
                    raise
                finally:
                    if measuring:
                        stats["duration_ms"] = (time.monotonic() - started) * 1000
                        if span is not None:
                            span.set_attributes({f"ara.hub.{key}": value for key, value in stats.items()})
                        log_event(
                            logger, logging.DEBUG, "Project proxy response finished",
                            event="hub.proxy", http_method=method, http_path=route, outcome=outcome,
                            **stats,
                        )

        return __call__

    async def _relay(
        self, request: Request, scope: Scope, receive: Receive, send: Send, *,
        project_id: str, subpath: str, body: bytes, stats: dict[str, Any] | None,
        propagate_trace: bool,
    ) -> int:
        project = self._lookup_project(project_id)
        segments = subpath.split("/")
        if (
            project is None or "_internal" in segments or "." in segments or ".." in segments
            or any(char in subpath for char in ("?", "#", "%", "\\"))
        ):
            await JSONResponse({"detail": "Unknown route or project."}, status_code=404)(scope, receive, send)
            return 404
        read_request = request.method in ("GET", "HEAD")
        passive = is_passive_worker_route(request.method, subpath)
        worker = self._workers.get(project_id)
        sleeping = worker is None or not worker.is_alive or worker.draining
        if not read_request and subpath == "/debug/perf":
            await JSONResponse({"detail": "Method Not Allowed"}, status_code=405)(scope, receive, send)
            return 405
        if sleeping and subpath == "/debug/perf":
            try:
                perf_query = PerfQuery.model_validate(dict(request.query_params)).for_runtime()
            except ValidationError:
                await JSONResponse({"detail": "Invalid performance query"}, status_code=422)(scope, receive, send)
                return 422
            report = PerfReport(
                source="runtime", generated_at=datetime.now(UTC), query=perf_query,
                summary=summarize((), (), query=perf_query, viewer_url=None),
                workers=[WorkerPerf(project_id=project_id, status="stopped")],
            )
            await JSONResponse(report.model_dump(mode="json"), headers={"Cache-Control": "no-store"})(scope, receive, send)
            return 200
        if sleeping and (passive or (read_request and subpath == "/sessions")):
            response = await self._sleeping_response(request, project, subpath)
            await response({**scope, "asgi": {"version": "3.0", "spec_version": "2.4"}}, receive, send)
            return response.status_code
        if not passive:
            try:
                worker = await self.ensure_worker(project_id, lease=True)
            except FileNotFoundError as exc:
                await JSONResponse({"detail": str(exc)}, status_code=404)(scope, receive, send)
                return 404
            except Exception as exc:
                await JSONResponse({"detail": str(exc)}, status_code=502)(scope, receive, send)
                return 502
        assert worker is not None

        query = request.url.query
        target_url = f"{worker.base_url}{subpath}" + (f"?{query}" if query else "")
        excluded = _HOP_BY_HOP_HEADERS | {"authorization"}
        if otel_active():
            excluded |= {"traceparent", "tracestate", "baggage"}
        headers = {k: v for k, v in request.headers.items() if k.lower() not in excluded}
        if worker.token:
            headers["Authorization"] = f"Bearer {worker.token}"
        if propagate_trace:
            inject_trace_headers(headers)

        stack = AsyncExitStack()
        try:
            client = self._http
            if worker.asgi_app is not None:
                from httpx2 import ASGITransport

                client = create_async_http_client(
                    transport=ASGITransport(app=worker.asgi_app), timeout=None,
                )
                stack.push_async_callback(client.aclose)

            req = client.build_request(request.method, target_url, headers=headers, content=body or None)
            sent_at = time.monotonic() if stats is not None else 0.0
            upstream = await client.send(req, stream=True)
            stack.push_async_callback(upstream.aclose)
            if stats is not None:
                stats.update(
                    upstream_headers_ms=(time.monotonic() - sent_at) * 1000,
                    streaming="text/event-stream" in upstream.headers.get("content-type", "").lower(),
                )
            # A transport may return an already-buffered response. Preserve raw bytes
            # and the encoding header whenever the upstream stream is still available.
            strip_headers = _HOP_BY_HOP_HEADERS
            if upstream.is_stream_consumed:
                strip_headers |= {"content-encoding"}
                chunks = upstream.aiter_bytes()
            else:
                chunks = upstream.aiter_raw()
            stack.push_async_callback(chunks.aclose)
            response_headers = [
                (key.lower(), value) for key, value in upstream.headers.raw
                if key.decode("latin-1").lower() not in strip_headers
            ]
            await send({
                "type": "http.response.start", "status": upstream.status_code,
                "headers": response_headers,
            })
            async for chunk in chunks:
                if chunk:
                    if stats is not None and "ttfb_ms" not in stats:
                        stats["ttfb_ms"] = (time.monotonic() - sent_at) * 1000
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return upstream.status_code
        finally:
            try:
                with anyio.CancelScope(shield=True):
                    await stack.aclose()
            finally:
                if not passive:
                    self.release_worker_lease(worker)

    async def aclose(self) -> None:
        if self._close_task is None:
            self._closed = True
            for task in self._starting.values():
                task.cancel()
            self._close_task = asyncio.create_task(self._close_workers())
        await _finish_cleanup(self._close_task)

    async def _close_workers(self) -> None:
        if self._reaper_task is not None:
            self._reaper_task.cancel()
            await asyncio.gather(self._reaper_task, return_exceptions=True)
        for wake in self._wake_events.values():
            wake.set()
        self._wake_events.clear()
        project_ids = self._spawn_locks.keys() | self._workers.keys()
        await asyncio.gather(*(self.stop_worker(project_id) for project_id in project_ids))
        await self._http.aclose()
