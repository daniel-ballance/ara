import asyncio
from pathlib import Path
import time

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from ara.core.hub import ChildWorker, ProjectHub
from ara.core.projects import ProjectRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime


@pytest.fixture
async def hub_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    workspace = tmp_path / "primary"
    workspace.mkdir()
    registry = ProjectRegistry()
    children = []

    async def factory(project):
        runtime = AraRuntime(
            Agent(TestModel()), workspace_dir=Path(project.path),
            project_mode=project.mode, is_chats_worker=project.is_scratch, allow_extensions=False,
        )
        children.append(runtime)
        app = create_agui_app(runtime, auth_token="worker-token", child_worker=True, serve_web=False)
        return ChildWorker(project.id, "http://worker.local", token="worker-token",
                           asgi_app=app, runtime_id=runtime._runtime_id)

    runtime = AraRuntime(Agent(TestModel()), workspace_dir=workspace, allow_extensions=False)
    hub = ProjectHub(
        primary_workspace=workspace, registry=registry, child_factory=factory,
        worker_idle_timeout_seconds=1, worker_idle_check_interval_seconds=0.01,
    )
    app = create_agui_app(runtime, hub=hub, serve_web=False)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://ara.local",
    ) as client:
        yield app, client, hub, children
    await hub.aclose()
    await runtime.aclose()
    for child in children:
        await child.aclose()


@pytest.mark.anyio
async def test_idle_reaper_respects_leases_busy_workers_and_primary(hub_env):
    _, client, hub, children = hub_env
    assert not await hub.drain_worker(hub.primary_id)
    worker = await hub.ensure_worker("scratch", lease=True)
    worker.last_active_mono -= 5
    assert not await hub.drain_worker("scratch", idle_only=True)
    worker.active_leases -= 1
    async with children[0]._lock_for_thread("busy"):
        assert not await hub.drain_worker("scratch", idle_only=True)
        assert not worker.draining and worker.last_active_mono > time.monotonic() - 1
    worker.last_active_mono -= 5
    hub.start()
    async with asyncio.timeout(2):
        while "scratch" in hub._workers:
            await asyncio.sleep(0.01)
    assert children[0]._draining
    assert (await client.get("/p/scratch/health")).json()["workerStatus"] == "stopped"
    assert len(children) == 1


@pytest.mark.anyio
async def test_disabled_reaper_and_passive_reads_do_not_wake_or_touch_workers(hub_env):
    _, client, hub, children = hub_env
    hub._idle_timeout = 0
    hub.start()
    assert hub._reaper_task is None
    for path in ("health", "debug/perf", "customizations", "sessions", "agents", "context?threadId=new-chat"):
        response = await client.get(f"/p/scratch/{path}")
        assert response.status_code == 200, path
    assert not children
    assert (await client.post("/p/scratch/_internal/drain")).status_code == 404
    assert (await client.post("/_internal/drain")).status_code == 404
    worker = await hub.ensure_worker("scratch")
    last = worker.last_active_mono
    for path in ("health", "debug/perf", "customizations", "agents", "context?threadId=new-chat"):
        assert (await client.get(f"/p/scratch/{path}")).status_code == 200
    assert worker.last_active_mono == last


async def observe_stream(app, path, query=b""):
    queue = asyncio.Queue()
    queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})
    outgoing = asyncio.Queue()

    async def send(message):
        outgoing.put_nowait(message)

    task = asyncio.create_task(app({
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": path, "query_string": query, "headers": [],
    }, queue.get, send))
    return task, outgoing


@pytest.mark.anyio
async def test_sleeping_sse_gets_wake_gap_and_live_runtime_mismatch(hub_env):
    app, _, hub, children = hub_env
    task, outgoing = await observe_stream(app, "/p/scratch/threads/events")
    async with asyncio.timeout(3):
        assert (await outgoing.get())["status"] == 200
        assert (await outgoing.get())["body"] == b": sleeping\n\n"
        assert not children
        worker = await hub.ensure_worker("scratch")
        gap = (await outgoing.get())["body"]
        assert b"ara.journal.gap" in gap and b'"restarted":true' in gap
        assert worker.runtime_id.encode() in gap
        await task

    child = worker.asgi_app
    task, outgoing = await observe_stream(child, "/threads/events", b"runtimeId=previous&after=0")
    try:
        async with asyncio.timeout(3):
            assert (await outgoing.get())["status"] == 401
    finally:
        await task

    local_app = create_agui_app(children[0], serve_web=False)
    task, outgoing = await observe_stream(local_app, "/threads/events", b"runtimeId=previous&after=0")
    try:
        async with asyncio.timeout(3):
            assert (await outgoing.get())["status"] == 200
            assert b"connected" in (await outgoing.get())["body"]
            assert b'"restarted":true' in (await outgoing.get())["body"]
    finally:
        local_app.shutdown_event.set()
        await task


@pytest.mark.anyio
async def test_proxy_stream_body_limit_rejects_oversize_before_spawn(hub_env):
    _, client, _, children = hub_env

    async def chunks():
        chunk = b"x" * (1024 * 1024)
        for _ in range(33):
            yield chunk

    response = await client.post("/p/scratch/ag-ui", content=chunks())
    assert response.status_code == 413
    assert not children


@pytest.mark.anyio
async def test_drain_refuses_when_extension_has_pending_work(hub_env):
    """P1-2 regression: pending MCP fire_and_wake work keeps worker non-quiescent on drain."""
    from types import SimpleNamespace

    _, client, hub, children = hub_env
    assert (await client.post("/projects/scratch/wake")).status_code == 200
    child_rt = children[0]

    pending_flag = {"busy": True}
    from ara.core.plugins import LifespanHandle

    async def _busy_lifespan(_host):
        yield SimpleNamespace(has_pending_work=lambda: pending_flag["busy"])

    from contextlib import asynccontextmanager

    handle = LifespanHandle("busy-mcp", asynccontextmanager(_busy_lifespan), None)
    await handle.start()
    fake_ext = SimpleNamespace(lifespan=handle)
    orig_extensions = child_rt.plugins.current.extensions
    child_rt.plugins.current.extensions = (*orig_extensions, fake_ext)
    try:
        assert "extensions" in child_rt.quiescence_reasons()
        assert not await hub.drain_worker("scratch")
        pending_flag["busy"] = False
        assert "extensions" not in child_rt.quiescence_reasons()
        assert await hub.drain_worker("scratch")
    finally:
        child_rt.plugins.current.extensions = orig_extensions
        await handle.stop()
