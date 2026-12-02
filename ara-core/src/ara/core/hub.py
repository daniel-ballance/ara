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
import secrets
import socket
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ara.core.projects import SCRATCH_PROJECT_ID, Project, ProjectRegistry
from ara.providers._http import create_async_http_client

logger = logging.getLogger("ara.core.hub")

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
        child_factory: ChildFactory | None = None,
    ) -> None:
        self.registry = registry or ProjectRegistry()
        self.primary_project = self.registry.ensure_workspace(
            primary_workspace,
            agent=primary_agent,
        )
        self._primary_model = primary_model
        self._primary_permission_mode = primary_permission_mode
        self._child_factory = child_factory
        self._workers: dict[str, ChildWorker] = {}
        self._spawn_locks: dict[str, asyncio.Lock] = {}
        self._http = create_async_http_client(timeout=None)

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

    def _lock_for(self, project_id: str) -> asyncio.Lock:
        lock = self._spawn_locks.get(project_id)
        if lock is None:
            lock = asyncio.Lock()
            self._spawn_locks[project_id] = lock
        return lock

    async def ensure_worker(self, project_id: str) -> ChildWorker:
        """Return a live `ChildWorker` for `project_id`, spawning it lazily if needed."""
        proj = self.registry.get(project_id, primary_id=self.primary_id)
        if proj is None:
            raise FileNotFoundError(f"Unknown project: {project_id}")

        existing = self._workers.get(project_id)
        if existing is not None and existing.is_alive:
            existing.last_used_at = time.time()
            return existing

        async with self._lock_for(project_id):
            existing = self._workers.get(project_id)
            if existing is not None and existing.is_alive:
                existing.last_used_at = time.time()
                return existing

            if self._child_factory is not None:
                worker = await self._child_factory(proj)
            else:
                worker = await self._spawn_subprocess_worker(proj)
            self._workers[project_id] = worker
            return worker

    async def _spawn_subprocess_worker(self, proj: Project) -> ChildWorker:
        """Spawn an isolated `ara serve --no-web --no-hub` worker in `proj.path`."""
        port = _allocate_loopback_port()
        token = secrets.token_urlsafe(24)
        base_url = f"http://127.0.0.1:{port}"
        cwd = Path(proj.path)
        cwd.mkdir(parents=True, exist_ok=True)

        cmd = [
            sys.executable,
            "-m",
            "ara.cli",
            "serve",
            "--agent",
            proj.agent or ("py" if proj.is_scratch else "ara"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--permission-mode",
            self._primary_permission_mode,
            "--no-web",
            "--no-hub",
        ]
        if self._primary_model:
            cmd.extend(["--model", self._primary_model])

        env = dict(os.environ)
        env["ARA_SERVER_TOKEN"] = token
        env["PYDANTIC_AI_NO_BANNER"] = "1"

        logger.info(
            "Spawning project worker %s (%s) on 127.0.0.1:%d",
            proj.id,
            proj.path,
            port,
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        worker = ChildWorker(
            project_id=proj.id,
            base_url=base_url,
            token=token,
            process=proc,
        )

        # Wait until `/health` returns 200 or the child exits early.
        deadline = time.monotonic() + 25.0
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
            try:
                resp = await self._http.get(f"{base_url}/health", headers=headers, timeout=1.5)
                if resp.status_code == 200:
                    return worker
            except Exception:
                pass
            await asyncio.sleep(0.15)

        await self._terminate_worker(worker)
        raise RuntimeError(f"Timed out waiting for project worker {proj.id!r} to become healthy.")

    async def stop_worker(self, project_id: str) -> None:
        worker = self._workers.pop(project_id, None)
        if worker is not None:
            await self._terminate_worker(worker)

    async def _terminate_worker(self, worker: ChildWorker) -> None:
        proc = worker.process
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except TimeoutError:
            try:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                pass
        except Exception:
            pass

    async def proxy_request(
        self,
        request: Request,
        *,
        project_id: str,
        subpath: str,
    ) -> Response:
        """Reverse-proxy `/p/{project_id}/{subpath}` to the project's child worker (SSE-safe)."""
        try:
            worker = await self.ensure_worker(project_id)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)

        normalized_sub = "/" + subpath.lstrip("/")
        query = request.url.query
        target_url = f"{worker.base_url}{normalized_sub}" + (f"?{query}" if query else "")

        fwd_headers: dict[str, str] = {}
        for k, v in request.headers.items():
            kl = k.lower()
            if kl in _HOP_BY_HOP_HEADERS or kl == "authorization":
                continue
            fwd_headers[k] = v
        if worker.token:
            fwd_headers["Authorization"] = f"Bearer {worker.token}"

        body = await request.body()

        if worker.asgi_app is not None:
            import httpx2 as httpx

            client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=worker.asgi_app),
                base_url=worker.base_url,
            )
            req = client.build_request(
                request.method,
                normalized_sub + (f"?{query}" if query else ""),
                headers=fwd_headers,
                content=body if body else None,
            )
            upstream = await client.send(req, stream=True)
            close_client = True
        else:
            client = self._http
            req = client.build_request(
                request.method,
                target_url,
                headers=fwd_headers,
                content=body if body else None,
            )
            upstream = await client.send(req, stream=True)
            close_client = False

        resp_headers = {
            k: v
            for k, v in upstream.headers.items()
            if k.lower() not in _HOP_BY_HOP_HEADERS
        }
        content_type = upstream.headers.get("content-type", "")
        is_stream = "text/event-stream" in content_type.lower()

        if is_stream:
            async def _stream_bytes() -> AsyncIterator[bytes]:
                try:
                    async for chunk in upstream.aiter_raw():
                        if chunk:
                            yield chunk
                finally:
                    await upstream.aclose()
                    if close_client:
                        await client.aclose()

            return StreamingResponse(
                _stream_bytes(),
                status_code=upstream.status_code,
                headers=resp_headers,
                media_type="text/event-stream",
            )

        try:
            content = await upstream.aread()
        finally:
            await upstream.aclose()
            if close_client:
                await client.aclose()
        return Response(
            content=content,
            status_code=upstream.status_code,
            headers=resp_headers,
        )

    async def aclose(self) -> None:
        workers = list(self._workers.values())
        self._workers.clear()
        if workers:
            await asyncio.gather(
                *(self._terminate_worker(w) for w in workers),
                return_exceptions=True,
            )
        await self._http.aclose()


def is_scratch_project_id(project_id: str) -> bool:
    return project_id == SCRATCH_PROJECT_ID
