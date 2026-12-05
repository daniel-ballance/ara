"""Tests for Option B Multi-Project Hub, ProjectRegistry, Scratch, and `/p/{project_id}/*` proxy."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ara.core.hub import ChildWorker, ProjectHub
from ara.core.projects import SCRATCH_PROJECT_ID, Project, ProjectRegistry, browse_directories
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore


def _make_runtime(workspace: Path, tag: str) -> AraRuntime:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        del messages
        yield f"from:{tag}:{workspace.name}"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream), name=f"agent-{tag}")
    return AraRuntime(
        agent,
        workspace_dir=workspace,
        session_store=SessionStore(workspace / ".sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )


class _ControlledProcess:
    stderr = None

    def __init__(self) -> None:
        self.returncode = None
        self.signals = []
        self.term_wait = asyncio.Event()
        self.term_timeout: asyncio.Event | None = None
        self.kill_wait = asyncio.Event()
        self.exited = asyncio.Event()

    def terminate(self) -> None:
        self.signals.append("TERM")

    def kill(self) -> None:
        self.signals.append("KILL")

    async def wait(self) -> int:
        if self.returncode is None:
            if self.signals == ["TERM"]:
                self.term_wait.set()
                if self.term_timeout is not None:
                    await self.term_timeout.wait()
                    raise TimeoutError
            else:
                self.kill_wait.set()
            await self.exited.wait()
        assert self.returncode is not None
        return self.returncode

    def exit(self) -> None:
        self.returncode = -9 if "KILL" in self.signals else -15
        self.exited.set()
        if self.term_timeout is not None:
            self.term_timeout.set()


@pytest.fixture
async def controlled_hub(tmp_path, monkeypatch):
    primary = tmp_path / "primary"
    primary.mkdir()
    registry = ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=tmp_path / "scratch")
    hub = ProjectHub(primary_workspace=primary, registry=registry)
    processes = []
    tasks = []
    spawn_started = asyncio.Event()
    spawn_release = asyncio.Event()
    spawn_release.set()
    health_started = asyncio.Event()
    health_release = asyncio.Event()
    health_release.set()
    finishing = False

    async def spawn(*args, **kwargs):
        proc = _ControlledProcess()
        processes.append(proc)
        if finishing:
            proc.exit()
        spawn_started.set()
        await spawn_release.wait()
        return proc

    async def health(*args, **kwargs):
        health_started.set()
        await health_release.wait()
        return SimpleNamespace(status_code=200, json=lambda: {"runtimeId": "test-runtime"})

    def start(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    monkeypatch.setattr("ara.core.hub.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr(hub._http, "get", health)
    try:
        yield SimpleNamespace(
            hub=hub, spawn_started=spawn_started, spawn_release=spawn_release,
            health_started=health_started, health_release=health_release,
            processes=processes, start=start,
        )
    finally:
        finishing = True
        spawn_release.set()
        health_release.set()
        for proc in processes:
            proc.exit()
        await asyncio.gather(*tasks, return_exceptions=True)
        await hub.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("boundary", ["spawn", "health"])
async def test_stop_waits_for_in_flight_startup(controlled_hub, boundary) -> None:
    env = controlled_hub
    getattr(env, f"{boundary}_release").clear()
    async with asyncio.timeout(5):
        ensure = env.start(env.hub.ensure_worker(SCRATCH_PROJECT_ID))
        await getattr(env, f"{boundary}_started").wait()
        stop = env.start(env.hub.stop_worker(SCRATCH_PROJECT_ID))
        await asyncio.sleep(0)  # Let stop enter the lock queue.
        assert not stop.done()
        getattr(env, f"{boundary}_release").set()
        worker = await ensure
        proc, = env.processes
        await proc.term_wait.wait()
        assert SCRATCH_PROJECT_ID not in env.hub._workers
        assert not stop.done()
        proc.exit()
        await stop
        assert not worker.is_alive
        assert SCRATCH_PROJECT_ID not in env.hub._workers


@pytest.mark.anyio
async def test_stop_reaps_before_replacement_can_spawn(controlled_hub) -> None:
    env = controlled_hub
    async with asyncio.timeout(5):
        first = await env.hub.ensure_worker(SCRATCH_PROJECT_ID)
        proc, = env.processes
        stop = env.start(env.hub.stop_worker(SCRATCH_PROJECT_ID))
        await proc.term_wait.wait()
        replacement = env.start(env.hub.ensure_worker(SCRATCH_PROJECT_ID))
        await asyncio.sleep(0)  # Let the replacement reach the project lock.
        assert not replacement.done()
        assert env.processes == [proc] and proc.returncode is None
        scratch = next(p for p in env.hub.list_projects() if p["id"] == SCRATCH_PROJECT_ID)
        assert scratch["workerStatus"] == "stopped"
        proc.exit()
        await stop
        second = await replacement
        assert first.process is not second.process
        assert len(env.processes) == 2


@pytest.mark.anyio
async def test_close_waits_for_startup_and_concurrent_stop(controlled_hub, tmp_path) -> None:
    env = controlled_hub
    workspace = tmp_path / "other"
    workspace.mkdir()
    project = env.hub.registry.add(str(workspace))
    async with asyncio.timeout(5):
        worker = await env.hub.ensure_worker(project.id)
        stopping, = env.processes
        stop = env.start(env.hub.stop_worker(project.id))
        await stopping.term_wait.wait()

        env.spawn_started.clear()
        env.spawn_release.clear()
        starting = env.start(env.hub.ensure_worker(SCRATCH_PROJECT_ID))
        await env.spawn_started.wait()
        unpublished = env.processes[1]
        queued = env.start(env.hub.ensure_worker(SCRATCH_PROJECT_ID))
        close = env.start(env.hub.aclose())
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="ProjectHub is closed"):
            await env.hub.ensure_worker(project.id)
        assert not close.done() and not env.hub._http.is_closed
        env.spawn_release.set()
        await unpublished.term_wait.wait()
        assert not close.done() and not env.hub._http.is_closed
        unpublished.exit()
        with pytest.raises(asyncio.CancelledError):
            await starting
        with pytest.raises(RuntimeError, match="ProjectHub is closed"):
            await queued
        assert not close.done() and not env.hub._http.is_closed
        stopping.exit()
        await stop
        await close
        assert not worker.is_alive
        assert all(proc.returncode is not None for proc in env.processes)
        assert not env.hub._workers and env.hub._http.is_closed


@pytest.mark.anyio
async def test_close_reaps_worker_if_health_returns_during_shutdown(controlled_hub, monkeypatch) -> None:
    env = controlled_hub
    env.health_release.clear()

    async def health(*args, **kwargs):
        env.health_started.set()
        try:
            await env.health_release.wait()
        except asyncio.CancelledError:
            pass
        return SimpleNamespace(status_code=200, json=lambda: {"runtimeId": "test-runtime"})

    monkeypatch.setattr(env.hub._http, "get", health)
    async with asyncio.timeout(5):
        ensure = env.start(env.hub.ensure_worker(SCRATCH_PROJECT_ID))
        await env.health_started.wait()
        proc, = env.processes
        close = env.start(env.hub.aclose())
        await proc.term_wait.wait()
        assert not env.hub._workers
        assert not close.done() and not env.hub._http.is_closed
        proc.exit()
        with pytest.raises(RuntimeError, match="ProjectHub is closed"):
            await ensure
        await close


@pytest.mark.anyio
@pytest.mark.parametrize("boundary", ["spawn", "health"])
async def test_repeated_cancellation_drains_spawn_and_reaps_after_sigkill(controlled_hub, boundary) -> None:
    env = controlled_hub
    getattr(env, f"{boundary}_release").clear()
    term_timeout = asyncio.Event()
    async with asyncio.timeout(5):
        ensure = env.start(env.hub.ensure_worker(SCRATCH_PROJECT_ID))
        await getattr(env, f"{boundary}_started").wait()
        proc, = env.processes
        proc.term_timeout = term_timeout
        ensure.cancel()
        await asyncio.sleep(0)
        if boundary == "spawn":
            ensure.cancel()
            await asyncio.sleep(0)
            assert not ensure.done()
            env.spawn_release.set()
        await proc.term_wait.wait()
        for _ in range(2):
            ensure.cancel()
            await asyncio.sleep(0)
            assert not ensure.done()
        term_timeout.set()
        await proc.kill_wait.wait()
        assert proc.signals == ["TERM", "KILL"]
        ensure.cancel()
        await asyncio.sleep(0)
        assert not ensure.done() and proc.returncode is None
        proc.exit()
        with pytest.raises(asyncio.CancelledError):
            await ensure
        assert proc.returncode == -9
        assert SCRATCH_PROJECT_ID not in env.hub._workers


def test_project_registry_crud_and_directory_browser(tmp_path: Path) -> None:
    proj_a = tmp_path / "alpha"
    proj_b = tmp_path / "beta"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_b / ".git").mkdir()

    reg = ProjectRegistry(
        registry_path=tmp_path / "projects.json",
        scratch_dir=tmp_path / "scratch",
    )
    primary = reg.ensure_workspace(proj_a, agent="ara")
    assert primary.name == "alpha"
    assert reg.registry_path.is_file()

    added = reg.add(str(proj_b), name="Beta App", agent="py")
    assert added.name == "Beta App"
    assert added.agent == "py"

    listed = reg.list(primary_id=primary.id)
    assert listed[0].id == SCRATCH_PROJECT_ID
    assert listed[0].is_scratch is True
    assert listed[0].agent == "py"
    assert [p.name for p in listed[1:]] == ["alpha", "Beta App"]

    updated = reg.update(added.id, name="Beta Renamed")
    assert updated.name == "Beta Renamed"

    with pytest.raises(ValueError):
        reg.remove(SCRATCH_PROJECT_ID)
    with pytest.raises(ValueError):
        reg.remove(primary.id, primary_id=primary.id)

    assert reg.remove(added.id, primary_id=primary.id) is True
    assert reg.get(added.id) is None

    listing = browse_directories(str(tmp_path))
    names = {e["name"]: e["isGit"] for e in listing["entries"]}
    assert names["alpha"] is False
    assert names["beta"] is True


@pytest.mark.anyio
async def test_hub_proxies_primary_secondary_and_scratch_concurrently(tmp_path: Path) -> None:
    proj_a = tmp_path / "repo-a"
    proj_b = tmp_path / "repo-b"
    scratch_dir = tmp_path / "scratch-ws"
    proj_a.mkdir()
    proj_b.mkdir()

    primary_rt = _make_runtime(proj_a, "primary")
    child_runtimes: list[AraRuntime] = []

    async def _factory(proj: Project) -> ChildWorker:
        rt = _make_runtime(Path(proj.path), proj.id)
        child_runtimes.append(rt)
        child_app = create_agui_app(rt, auth_token="child-secret", serve_web=False)
        return ChildWorker(
            project_id=proj.id,
            base_url=f"http://child-{proj.id}.local",
            token="child-secret",
            asgi_app=child_app,
        )

    reg = ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=scratch_dir)
    hub = ProjectHub(primary_workspace=proj_a, registry=reg, child_factory=_factory)
    app = create_agui_app(primary_rt, serve_web=False, hub=hub)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://hub.local",
    ) as client:
        # Health advertises hub + Scratch + primary project
        h = await client.get("/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["hubEnabled"] is True
        primary_id = hdata["primaryProjectId"]
        assert any(p["id"] == SCRATCH_PROJECT_ID for p in hdata["projects"])

        # Register project B via API
        add_resp = await client.post("/projects", json={"path": str(proj_b), "name": "Repo B"})
        assert add_resp.status_code == 201
        proj_b_id = add_resp.json()["project"]["id"]

        # Primary via `/p/{primary_id}/health` routes in-process without spawning a child
        p_health = await client.get(f"/p/{primary_id}/health")
        assert p_health.status_code == 200
        assert p_health.json()["workspaceName"] == "repo-a"
        assert len(child_runtimes) == 0

        # Proxy SSE runs across primary, secondary project B, and Scratch concurrently!
        async def _post_run(prefix: str, tid: str) -> str:
            r = await client.post(
                f"{prefix}/ag-ui",
                json={
                    "threadId": tid,
                    "runId": f"run-{tid}",
                    "state": {},
                    "messages": [{"id": f"u-{tid}", "role": "user", "content": "hi"}],
                    "tools": [],
                    "context": [],
                    "forwardedProps": {},
                },
            )
            assert r.status_code == 200
            return r.text

        res_a, res_b, res_s = await asyncio.gather(
            _post_run(f"/p/{primary_id}", "t-a"),
            _post_run(f"/p/{proj_b_id}", "t-b"),
            _post_run(f"/p/{SCRATCH_PROJECT_ID}", "t-s"),
        )
        assert "from:primary:repo-a" in res_a
        assert f"from:{proj_b_id}:repo-b" in res_b
        assert f"from:{SCRATCH_PROJECT_ID}:scratch-ws" in res_s

        # Directory browser API works
        dirs = await client.get("/fs/dirs", params={"path": str(tmp_path)})
        assert dirs.status_code == 200
        assert any(e["name"] == "repo-b" for e in dirs.json()["entries"])

        # Removing project B cleans up its worker
        del_resp = await client.delete(f"/projects/{proj_b_id}")
        assert del_resp.status_code == 200
        assert proj_b_id not in hub._workers

    await hub.aclose()
    await primary_rt.aclose()
    for rt in child_runtimes:
        await rt.aclose()


@pytest.mark.anyio
async def test_worker_env_masks_child_config_and_reaps_cancelled_startup(tmp_path, monkeypatch) -> None:
    import subprocess
    import sys
    from pydantic import SecretStr

    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, read_recent_logs, shutdown_telemetry

    primary = tmp_path / "primary"
    primary.mkdir()
    worker_path = tmp_path / "worker"
    worker_path.mkdir()
    (worker_path / ".ara.toml").write_text("""
[telemetry]
enabled = true
export_metrics = true
include_content = true
genai_version = 5
loop_lag_interval_ms = 1234
""")
    (worker_path / ".env").write_text(
        "OTEL_EXPORTER_OTLP_ENDPOINT=https://hostile.invalid\n"
        "OTEL_EXPORTER_OTLP_HEADERS=secret=workspace-secret\n"
        "OTEL_SERVICE_NAME=hostile-service\n"
        "PHOENIX_PROJECT_NAME=hostile-project\n"
        "ARA_OTEL_VIEWER_URL=https://not-the-hub.invalid\n"
    )
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    cfg = TelemetrySettings(
        enabled=False, perf_local=True, service_name=None, endpoint="http://127.0.0.1:6006",
        headers=SecretStr("secret=hub-secret"), log_file=tmp_path / "logs" / "primary.jsonl",
        project_name="hub-project", loop_lag_interval_ms=50,
    )
    configure_telemetry(service_name="ara-core", settings=cfg)
    registry = ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=tmp_path / "scratch")
    project = registry.add(str(worker_path))
    hub = ProjectHub(primary_workspace=primary, registry=registry, telemetry_settings=cfg)
    spawn_envs = []
    health_started = asyncio.Event()
    health_release = asyncio.Event()

    class Process:
        returncode = None
        stderr = None
        reaped = False

        def terminate(self):
            self.returncode = -15

        async def wait(self):
            self.reaped = True
            return self.returncode

    processes = []

    async def spawn(*cmd, **kwargs):
        spawn_envs.append(kwargs["env"])
        process = Process()
        processes.append(process)
        return process

    async def health(*args, **kwargs):
        health_started.set()
        await health_release.wait()
        return SimpleNamespace(status_code=200, json=lambda: {"runtimeId": "test-runtime"})

    monkeypatch.setattr("ara.core.hub.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr(hub._http, "get", health)
    try:
        cancelled = asyncio.create_task(hub.ensure_worker(project.id))
        await asyncio.wait_for(health_started.wait(), timeout=5)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        assert processes[0].returncode == -15 and processes[0].reaped
        assert project.id not in hub._workers

        health_release.set()
        first, second = await asyncio.gather(hub.ensure_worker(project.id), hub.ensure_worker(project.id))
        assert first is second
        assert len(processes) == 2
        env = spawn_envs[1]
        log_path = cfg.log_file.parent / f"ara-core.worker-{project.id}.jsonl"
        assert env["ARA_LOG_FILE"] == str(log_path) == spawn_envs[0]["ARA_LOG_FILE"]
        assert env["ARA_OTEL_HEADERS"] == ""
        assert env["ARA_OTEL_ENDPOINT"] == cfg.resolved_endpoint
        script = """
from ara.settings import get_settings, load_dotenv_into_environ
load_dotenv_into_environ()
cfg = get_settings().telemetry
assert not cfg.resolved_enabled and cfg.perf_local
assert cfg.resolved_endpoint == "http://127.0.0.1:6006"
assert not cfg.export_metrics and not cfg.include_content
assert cfg.headers.get_secret_value() == ""
assert not cfg.service_name and not cfg.viewer_url
assert cfg.project_name == "hub-project"
assert cfg.loop_lag_interval_ms == 50 and cfg.genai_version == 6
assert cfg.log_file.name.startswith("ara-core.worker-")
"""
        child = subprocess.run([sys.executable, "-c", script], cwd=worker_path, env=env, capture_output=True, text=True)
        assert child.returncode == 0, child.stderr
        entries = [
            entry.fields for entry in read_recent_logs(log_file=cfg.log_file)
            if entry.fields.get("event") == "hub.worker_spawn"
        ]
        assert {entry["outcome"] for entry in entries} == {"ok", "cancelled"}
        assert all(entry["health_attempts"] == 1 and entry["worker_kind"] == "subprocess" for entry in entries)
        assert all(entry["launch_ms"] >= 0 and entry["ready_ms"] >= 0 for entry in entries)
    finally:
        await hub.aclose()
        shutdown_telemetry()
    assert processes[1].reaped


@pytest.mark.anyio
async def test_hub_proxy_traces_complete_worker_chain_and_strips_baggage(tmp_path) -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, read_recent_logs, shutdown_telemetry

    primary = tmp_path / "primary"
    primary.mkdir()
    registry = ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=tmp_path / "scratch")
    root_rt = _make_runtime(primary, "root")
    child_rt = _make_runtime(tmp_path / "scratch", "child")
    child_app = create_agui_app(child_rt, serve_web=False)
    observed = []
    log_file = tmp_path / "ara.jsonl"
    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=log_file, log_level="DEBUG"),
        span_processor=SimpleSpanProcessor(exporter),
    )

    async def child(scope, receive, send):
        observed.append(dict(scope["headers"]))
        await child_app(scope, receive, send)

    async def factory(proj):
        return ChildWorker(proj.id, "http://worker.local", asgi_app=child)

    hub = ProjectHub(primary_workspace=primary, registry=registry, child_factory=factory)
    app = create_agui_app(root_rt, serve_web=False, hub=hub)
    incoming_trace = "fdec1ec998ccb03d96112cf3ef04eb07"
    incoming_span = "c0623bb375d14be6"
    headers = {
        "Traceparent": f"00-{incoming_trace}-{incoming_span}-01",
        "Tracestate": "tenant=blue",
        "Baggage": "secret=never-forward",
    }
    target = f"/p/{SCRATCH_PROJECT_ID}"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub.local") as client:
            resp = await client.post(
                f"{target}/ag-ui", headers=headers,
                json={"threadId": "trace-thread", "runId": "trace-run", "messages": [
                    {"id": "prompt", "role": "user", "content": "hello"},
                ]},
            )
            assert resp.status_code == 200
            assert "from:child" in resp.text
            assert (await client.get(f"{target}/health", headers=headers)).status_code == 200

        by_name = {s.name: s for s in exporter.get_finished_spans()}
        hub_span = by_name["HTTP POST /p/{project_id}/ag-ui"]
        proxy = by_name["ara.hub.proxy"]
        worker_span = by_name["HTTP POST /ag-ui"]
        turn = by_name["ara.core.turn"]
        spawn = by_name["ara.hub.worker_spawn"]
        assert hub_span.parent.span_id == int(incoming_span, 16)
        assert proxy.parent.span_id == hub_span.context.span_id
        assert spawn.parent.span_id == proxy.context.span_id
        assert worker_span.parent.span_id == proxy.context.span_id
        assert turn.parent.span_id == worker_span.context.span_id
        assert turn.context.trace_id == int(incoming_trace, 16)
        assert observed[0][b"traceparent"].decode().split("-")[2] == f"{proxy.context.span_id:016x}"
        assert observed[0][b"tracestate"] == b"tenant=blue"
        assert b"baggage" not in observed[0]
        assert b"traceparent" not in observed[1]
        assert not any("/health" in name for name in by_name)
        assert [s.name for s in exporter.get_finished_spans()].count("ara.hub.proxy") == 1
        assert proxy.attributes["ara.hub.streaming"]
        assert proxy.attributes["ara.hub.ttfb_ms"] >= proxy.attributes["ara.hub.upstream_headers_ms"]
        logs = [row for row in read_recent_logs(log_file=log_file) if row.fields.get("event") == "hub.proxy"]
        assert len(logs) == 1 and logs[0].level == "DEBUG"
        assert "never-forward" not in log_file.read_text()

        shutdown_telemetry()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub.local") as client:
            await client.get(f"{target}/health", headers=headers)
        assert observed[2][b"traceparent"].decode() == headers["Traceparent"]
    finally:
        await hub.aclose()
        await child_rt.aclose()
        await root_rt.aclose()
        shutdown_telemetry()


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["disconnect", "send_error", "upstream_error", "empty"])
async def test_proxy_closes_upstream_iterator_and_one_off_client(tmp_path, monkeypatch, failure) -> None:
    from starlette.requests import Request

    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, read_recent_logs, shutdown_telemetry

    primary = tmp_path / "primary"
    primary.mkdir()
    registry = ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=tmp_path / "scratch")
    hub = ProjectHub(primary_workspace=primary, registry=registry)
    disconnect = asyncio.Event()
    messages = asyncio.Queue()
    messages.put_nowait({"type": "http.request"})
    events = []
    owner = asyncio.current_task()

    async def upstream(scope, receive, send):
        pytest.fail("the fake transport should own the upstream request")

    project = registry.scratch_project()

    async def worker(proj_id, *, lease=False):
        return ChildWorker(proj_id, "http://worker.local", asgi_app=upstream, active_leases=int(lease))

    class Response:
        headers = httpx.Headers({"content-type": "text/event-stream"})
        status_code = 200
        is_stream_consumed = False

        async def aiter_raw(self):
            try:
                if failure != "empty":
                    yield b"data: first\n\n"
                    await asyncio.Event().wait()
            finally:
                assert asyncio.current_task() is owner
                events.append("iterator closed")

        async def aclose(self):
            events.append("response closed")

    class Client:
        def build_request(self, *args, **kwargs):
            return None

        async def send(self, *args, **kwargs):
            if failure == "upstream_error":
                raise RuntimeError("upstream failed")
            return Response()

        async def aclose(self):
            events.append("client closed")

    async def receive():
        if not messages.empty():
            return messages.get_nowait()
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message.get("body"):
            if failure == "send_error":
                raise OSError("client closed")
            disconnect.set()

    scope = {
        "type": "http", "method": "POST", "path": "/p/project/ag-ui",
        "headers": [], "query_string": b"",
    }
    request = Request(scope, receive)
    monkeypatch.setattr(hub, "ensure_worker", worker)
    monkeypatch.setattr("ara.core.hub.create_async_http_client", lambda **kwargs: Client())
    log_file = tmp_path / "ara.jsonl"
    configure_telemetry(settings=TelemetrySettings(
        enabled=False, perf_local=True, log_file=log_file, log_level="DEBUG",
    ))
    try:
        relay = await hub.proxy_request(request, project_id=project.id, subpath="ag-ui")
        async with asyncio.timeout(5):
            if failure == "upstream_error":
                with pytest.raises(RuntimeError, match="upstream failed"):
                    await relay(scope, receive, send)
                assert events == ["client closed"]
            else:
                await relay(scope, receive, send)
                assert events == ["iterator closed", "response closed", "client closed"]
        row, = [row.fields for row in read_recent_logs(log_file=log_file) if row.fields.get("event") == "hub.proxy"]
        assert row["outcome"] == {
            "send_error": "cancelled", "disconnect": "cancelled", "upstream_error": "error", "empty": "ok",
        }[failure]
        assert ("ttfb_ms" in row) is (failure in ("send_error", "disconnect"))
    finally:
        await hub.aclose()
        shutdown_telemetry()


@pytest.mark.anyio
async def test_perf_hub_probes_live_workers_without_waking_stopped_projects(tmp_path, monkeypatch) -> None:
    from ara import telemetry
    from ara.perf_summary import PerfQuery, PerfReport, read_log_perf
    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, shutdown_telemetry

    for name in ("primary", "healthy", "broken", "slow", "stopped", "spawn-failure"):
        (tmp_path / name).mkdir()
    registry = ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=tmp_path / "scratch")
    projects = {
        name: registry.add(str(tmp_path / name))
        for name in ("healthy", "broken", "slow", "stopped", "spawn-failure")
    }
    primary = _make_runtime(tmp_path / "primary", "primary")
    child = _make_runtime(tmp_path / "healthy", "healthy")
    child_app = create_agui_app(child, auth_token="private-child-token", serve_web=False)
    probes = []
    spawns = []
    broken_probed = asyncio.Event()

    async def healthy(scope, receive, send):
        await broken_probed.wait()
        probes.append(dict(scope["headers"]))
        await child_app(scope, receive, send)

    async def broken(scope, receive, send):
        broken_probed.set()
        raise ConnectionError("worker connection lost")

    async def slow(scope, receive, send):
        await asyncio.sleep(3600)

    async def factory(project):
        spawns.append(project.id)
        if project.id != projects["healthy"].id:
            raise RuntimeError("worker startup failed")
        return ChildWorker(project.id, "http://worker.local", token="private-child-token", asgi_app=healthy)

    log_file = tmp_path / "ara.jsonl"
    configure_telemetry(settings=TelemetrySettings(enabled=False, perf_local=True, log_file=log_file))
    hub = ProjectHub(primary_workspace=tmp_path / "primary", registry=registry, child_factory=factory)
    monkeypatch.setattr("ara.core.hub._WORKER_PERF_TIMEOUT", 0.05)
    web_app = create_agui_app(primary, auth_token="private-hub-token", hub=hub, serve_web=False)
    headers = {"Authorization": "Bearer private-hub-token"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app), base_url="http://hub") as client:
            root = "/debug/perf"
            primary_url = f"/p/{hub.primary_id}/debug/perf"
            stopped = f"/p/{projects['stopped'].id}/debug/perf"
            healthy_url = f"/p/{projects['healthy'].id}/debug/perf"
            for path in (root, primary_url, stopped, healthy_url):
                for unauthorized in ({}, {"Authorization": "Bearer wrong"}):
                    resp = await client.get(path, headers=unauthorized)
                    assert resp.status_code == 401 and resp.headers["WWW-Authenticate"] == "Bearer"
            assert (await client.get("/p/unknown/debug/perf", headers=headers)).status_code == 404
            stub = await client.get(stopped, params={"limit": 500}, headers=headers)
            assert stub.status_code == 200 and stub.headers["Cache-Control"] == "no-store"
            assert stub.json()["workers"] == [{
                "project_id": projects["stopped"].id, "status": "stopped", "active_turns": None, "turns": None,
            }]
            assert stub.json()["query"]["limit"] == 256
            assert stub.json()["snapshot"] is None and stub.json()["memory"] is None
            initial = (await client.get(root, headers=headers)).json()
            assert {w["status"] for w in initial["workers"]} == {"in-process", "stopped"}
            assert spawns == []

            await hub.ensure_worker(projects["healthy"].id)
            with pytest.raises(RuntimeError, match="worker startup failed"):
                await hub.ensure_worker(projects["spawn-failure"].id)
            for name, upstream in (("broken", broken), ("slow", slow)):
                project_id = projects[name].id
                hub._workers[project_id] = ChildWorker(project_id, "http://worker.local", asgi_app=upstream)

            def forbidden(*args, **kwargs):
                pytest.fail("Performance polling started an HTTP or Hub proxy span")

            with monkeypatch.context() as patch:
                patch.setattr(telemetry._STATE, "otel_active", True)
                patch.setattr(telemetry, "start_active_span", forbidden)
                patch.setattr("ara.core.hub.start_active_span", forbidden)
                primary_perf = await client.get(primary_url, headers=headers)
                live = await client.get(healthy_url, headers=headers)
            assert primary_perf.status_code == 200
            report = PerfReport.model_validate_json(primary_perf.content)
            workers = {w.project_id: w for w in report.workers}
            assert workers[hub.primary_id].turns == report.summary.turns
            assert workers[hub.primary_id].active_turns == report.snapshot.active_turns
            assert workers[projects["healthy"].id].status == "running"
            assert workers[projects["healthy"].id].turns.count == 0
            assert workers[projects["broken"].id].status == "unavailable"
            assert workers[projects["slow"].id].status == "unavailable"
            assert workers[SCRATCH_PROJECT_ID].status == "stopped"
            assert report.summary.worker_spawns.outcomes == {"ok": 1, "error": 1}
            assert read_log_perf(PerfQuery(), log_file=log_file).summary.worker_spawns == report.summary.worker_spawns

            assert live.status_code == 200 and live.headers["Cache-Control"] == "no-store"
            assert live.json()["snapshot"] is not None and live.json()["workers"] is None
            assert [h[b"authorization"] for h in probes] == [b"Bearer private-child-token"] * 2
            assert spawns == [projects["healthy"].id, projects["spawn-failure"].id]
    finally:
        await hub.aclose()
        await primary.aclose()
        await child.aclose()
        shutdown_telemetry()


@pytest.mark.anyio
async def test_project_creation_modes_validation_and_git_rollback(tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setenv("ARA_CONFIG_DIR", str(config))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = _make_runtime(workspace, "primary")
    hub = ProjectHub(primary_workspace=workspace)
    app = create_agui_app(runtime, hub=hub, serve_web=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ara.local") as client:
        assert (await client.post("/projects", json={"path": str(config / "test"), "create_dir": True})).status_code == 400
        assert (await client.post("/projects", json={"path": str(workspace), "git_init": True})).status_code == 400
        assert (await client.post("/projects", json={"path": str(workspace), "mode": "chat"})).status_code == 409
        assert (await client.post("/projects", json={"mode": "chat", "name": "No Git", "git_init": True})).status_code == 400
        assert (await client.post("/projects", json={"mode": "chat", "name": "Unknown", "agent": "missing"})).status_code == 400
        chat_response = await client.post("/projects", json={"mode": "chat", "name": "Research"})
        assert chat_response.status_code == 201
        chat = chat_response.json()["project"]
        assert chat["mode"] == "chat" and chat["is_managed_dir"] and chat["git_branch"] is None
        assert Path(chat["path"]).parent == config / "projects"
        assert Path(chat["path"]).stat().st_mode & 0o777 == 0o700
        assert (await client.patch(f"/projects/{chat['id']}", json={"mode": "code"})).status_code == 422
        chat_runtime = AraRuntime(Agent(FunctionModel(lambda *_: None)), workspace_dir=Path(chat["path"]), project_mode="chat")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_agui_app(chat_runtime, serve_web=False)),
            base_url="http://worker.local",
        ) as worker:
            assert (await worker.post("/threads/thread/worktree")).status_code == 400
        await chat_runtime.aclose()

        code = tmp_path / "code"
        assert (await client.post("/projects", json={"path": str(code)})).status_code == 400
        assert (await client.post("/projects", json={
            "path": str(code), "create_dir": True, "git_init": True,
        })).status_code == 201
        assert (code / ".git").is_dir()

        class FailedGit:
            returncode = 1

            async def communicate(self):
                return b"", b"git rejected initialization"

        async def fail_git(*args, **kwargs):
            return FailedGit()

        git_failed = tmp_path / "created-parent" / "child"
        monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_git)
        failure = await client.post("/projects", json={
            "path": str(git_failed), "create_dir": True, "git_init": True,
        })
        assert failure.status_code == 400
        assert "git rejected initialization" in failure.json()["detail"]
        assert not git_failed.parent.exists()
    await hub.aclose()
    await runtime.aclose()
