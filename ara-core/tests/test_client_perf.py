"""Browser beacon validation, run matching, and end-to-end trace context."""

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from ara.core.hub import ChildWorker, ProjectHub
from ara.core.projects import SCRATCH_PROJECT_ID, ProjectRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.settings import TelemetrySettings
from ara.telemetry import configure_telemetry, read_recent_logs, shutdown_telemetry

TRACE_ID = "123456789abcdef0123456789abcdef0"
SPAN_ID = "123456789abcdef0"
THREAD = "browser-thread"


def sample(run_id: str) -> dict:
    return {
        "thread_id": THREAD, "run_id": run_id, "trace_id": TRACE_ID, "browser_span_id": SPAN_ID,
        "request_epoch_ms": int(time.time() * 1000), "duration_ms": 42, "event_count": 6,
        "first_token_paint_ms": 60, "markdown": {"count": 1, "total_us": 1300, "max_us": 1300},
    }


def batch(*samples: dict) -> dict:
    return {"schema_version": 1, "samples": list(samples)}


def runtime(path: Path, *, wait: asyncio.Event | None = None) -> AraRuntime:
    async def stream(_messages, _info):
        if wait is not None:
            await wait.wait()
        yield "fixture output"

    return AraRuntime(
        Agent(FunctionModel(stream_function=stream)), workspace_dir=path,
        enable_workspace=False, enable_permissions=False, enable_a2ui=False, mcp_servers=[],
    )


def client(app) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test.server")


@pytest.fixture(autouse=True)
def cleanup():
    yield
    shutdown_telemetry()


@pytest.mark.anyio
async def test_disabled_and_local_only_health_and_worker_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ARA_OTEL_CLIENT_PERF", "true")
    assert TelemetrySettings(_env_file=None).worker_env(log_file=tmp_path / "worker.jsonl")[
        "ARA_OTEL_CLIENT_PERF"
    ] == "true"
    rt = runtime(tmp_path)
    app = create_agui_app(rt, serve_web=False)
    async with client(app) as http:
        health = (await http.get("/health")).json()
        assert "clientPerfVersion" not in health and "turnTraceContext" not in health
        assert (await http.post("/telemetry/client", json=batch(sample(str(uuid4()))))).status_code == 404

        log = tmp_path / "local.jsonl"
        configure_telemetry(settings=TelemetrySettings(enabled=False, client_perf=True, log_file=log))
        health = (await http.get("/health")).json()
        assert health["clientPerfVersion"] == 1 and "turnTraceContext" not in health
        run_id = str(uuid4())
        started = await http.post(f"/threads/{THREAD}/runs", json={"prompt": "hi", "runId": run_id})
        assert started.status_code == 202
        await rt._detached_run_tasks[THREAD]
        for _ in range(2):
            assert (await http.post("/telemetry/client", json=batch(sample(run_id)))).status_code == 204
        rows = [row for row in read_recent_logs(log_file=log) if row.fields.get("event") == "client.perf"]
        assert len(rows) == 1 and rows[0].trace_id is None
    await rt.aclose()


@pytest.mark.anyio
async def test_auth_cors_body_limit_and_strict_error(tmp_path):
    configure_telemetry(settings=TelemetrySettings(
        enabled=False, client_perf=True, log_file=tmp_path / "ara.jsonl",
    ))
    rt = runtime(tmp_path)
    app = create_agui_app(rt, serve_web=False, auth_token="fixture-token", cors_origins=["https://web.example"])
    payload = sample(str(uuid4()))
    auth = {"Authorization": "Bearer fixture-token"}
    json_headers = {**auth, "Content-Type": "application/json"}
    async with client(app) as http:
        url = "/telemetry/client"
        assert (await http.post(url, json=batch(payload))).status_code == 401
        preflight = await http.options(url, headers={
            "Origin": "https://web.example", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        })
        assert preflight.headers["access-control-allow-origin"] == "https://web.example"
        assert (await http.post(url, headers=auth, content=b"plain")).status_code == 415
        assert (await http.post(url, headers={**json_headers, "Content-Encoding": "identity"})).status_code == 415
        assert (await http.post(url, headers={**json_headers, "Content-Length": "16385"})).status_code == 413

        async def chunks() -> AsyncIterator[bytes]:
            yield b"x" * 8192
            yield b"x" * 8192
            yield b"x"

        assert (await http.post(url, headers=json_headers, content=chunks())).status_code == 413
        for document in (
            batch(),
            batch(*([payload] * 9)),
            {**batch(payload), "schema_version": True},
            {**batch(payload), "schema_version": 1.0},
            *(batch({**payload, "event_count": value}) for value in (True, "6", 6.0, -1, 1_000_001)),
            batch({**payload, "markdown": {"count": 1, "total_us": 5, "max_us": 6}}),
            batch({**payload, "private": "private content"}),
            batch({**payload, "trace_id": "0" * 32}),
            batch({**payload, "browser_span_id": "F" * 16}),
            batch({**payload, "first_token_paint_ms": 293}),
        ):
            response = await http.post(url, headers=auth, json=document)
            assert response.status_code == 422
            assert response.json() == {"error": "invalid_client_perf"}
        assert (await http.post(url, headers=auth, json=batch(payload))).status_code == 204
    await rt.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("path_kind", ["direct", "primary", "child"])
async def test_joined_browser_and_backend_spans_and_idempotent_start(tmp_path, path_kind):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import SpanKind, TraceFlags

    exporter = InMemorySpanExporter()
    log = tmp_path / "ara.jsonl"
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, client_perf=True, log_file=log, log_level="DEBUG"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    wait = asyncio.Event()
    root = runtime(tmp_path, wait=wait)
    child_rt = runtime(tmp_path / "scratch", wait=wait)
    child = create_agui_app(child_rt, serve_web=False, auth_token="worker-token")

    async def factory(project):
        return ChildWorker(project.id, "http://worker.local", token="worker-token", asgi_app=child)

    hub = ProjectHub(
        primary_workspace=tmp_path, child_factory=factory,
        registry=ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=tmp_path / "scratch"),
    )
    app = create_agui_app(root, serve_web=False, hub=hub, auth_token="test-token")
    prefix = {"direct": "", "primary": f"/p/{hub.primary_id}", "child": f"/p/{SCRATCH_PROJECT_ID}"}[path_kind]
    rt = child_rt if path_kind == "child" else root
    auth = {"Authorization": "Bearer test-token"}
    headers = {**auth, "Traceparent": f"00-{TRACE_ID}-{SPAN_ID}-01"}
    rid = str(uuid4())
    try:
        async with client(app) as http:
            health = (await http.get(f"{prefix}/health", headers=auth)).json()
            assert health["clientPerfVersion"] == 1 and health["turnTraceContext"] is True
            url = f"{prefix}/threads/{THREAD}/runs"
            invalid = await http.post(url, headers=auth, json={"prompt": "hi", "runId": "not-a-uuid"})
            assert invalid.status_code == 422
            body = {"prompt": "hi", "runId": rid.upper()}
            first = await http.post(url, headers=headers, json=body)
            assert first.status_code == 202 and first.json()["runId"] == rid
            again = await http.post(url, headers=headers, json={**body, "queueMode": "followUp"})
            assert again.status_code == 202 and again.json() == first.json()
            assert not rt.list_queue(THREAD)
            task = rt._detached_run_tasks[THREAD]
            wait.set()
            await asyncio.wait_for(task, 5)

            valid = sample(rid)
            url = f"{prefix}/telemetry/client"
            for candidate in (
                {**valid, "thread_id": "another-thread"},
                {**valid, "trace_id": "1" * 32},
                {**valid, "run_id": str(uuid4())},
                valid,
                valid,
            ):
                assert (await http.post(url, headers=headers, json=batch(candidate))).status_code == 204

        spans = [span for span in exporter.get_finished_spans() if span.context.trace_id == int(TRACE_ID, 16)]
        web, = [span for span in spans if span.name == "ara.web.turn"]
        assert web.parent is None and web.kind == SpanKind.CLIENT
        assert web.context.span_id == int(SPAN_ID, 16) and web.context.trace_flags & TraceFlags.SAMPLED
        assert web.attributes["openinference.span.kind"] == "CHAIN"
        assert web.attributes["ara.web.first_token_paint_ms"] == 60
        assert web.attributes["ara.web.markdown_total_us"] == 1300
        assert web.end_time - web.start_time == 42_000_000
        turn, = [span for span in spans if span.name == "ara.core.turn"]
        indexed = {span.context.span_id: span for span in spans}
        worker = indexed[turn.parent.span_id]
        expected_prefix = "/p/{project_id}" if path_kind == "primary" else ""
        assert worker.name == f"HTTP POST {expected_prefix}/threads/{{thread_id}}/runs"
        if path_kind == "child":
            proxy = indexed[worker.parent.span_id]
            assert proxy.name == "ara.hub.proxy"
            hub_span = indexed[proxy.parent.span_id]
            assert hub_span.name == "HTTP POST /p/{project_id}/threads/{thread_id}/runs"
            assert hub_span.parent.span_id == web.context.span_id
        else:
            assert worker.parent.span_id == web.context.span_id
        assert not any("telemetry/client" in span.name for span in exporter.get_finished_spans())

        rows = read_recent_logs(log_file=log)
        entry, = [row for row in rows if row.fields.get("event") == "client.perf"]
        assert entry.thread_id == THREAD and entry.fields["run_id"] == rid
        assert entry.fields["browser_span_id"] == SPAN_ID and entry.fields["markdown_count"] == 1
        assert not any(
            row.fields.get("event") == "hub.proxy" and row.fields.get("http_path", "").endswith("/telemetry/client")
            for row in rows
        )
    finally:
        await hub.aclose()
        await root.aclose()
        await child_rt.aclose()


def test_skewed_client_span_is_skipped(tmp_path):
    from ara.client_perf import ClientPerfSample
    from ara.telemetry import emit_client_turn_span

    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, client_perf=True, log_file=tmp_path / "trace.jsonl"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    # Turn that ended more than 5 minutes ago is skipped.
    stale = sample(str(uuid4()))
    stale["request_epoch_ms"] -= 400_000
    assert not emit_client_turn_span(ClientPerfSample.model_validate(stale))
    assert not exporter.get_finished_spans()

    # Long turn (>5 minutes duration) that just ended MUST export its browser root span.
    long_turn = sample(str(uuid4()))
    long_turn["duration_ms"] = 600_000
    long_turn["request_epoch_ms"] = int(time.time() * 1000) - 600_500
    assert emit_client_turn_span(ClientPerfSample.model_validate(long_turn))
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].name == "ara.web.turn"
    assert spans[0].end_time - spans[0].start_time == 600_000 * 1_000_000
