"""Shared performance diagnostics against live turns and persisted logs."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from ag_ui.core import CustomEvent
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel as LocalTestModel
from typer.testing import CliRunner

from ara.cli import app
from ara.core.plugins import Extension, Host, PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import NOTICE_EVENT_NAME, AraRuntime
from ara.perf_summary import (
    PerfQuery,
    PerfReport,
    SpawnRow,
    TurnRow,
    build_trace_url,
    distribution,
    from_log,
    from_sample,
    read_log_perf,
    summarize,
)
from ara.settings import TelemetrySettings
from ara.telemetry import LogEntry, configure_telemetry, discover_log_files, read_recent_logs, shutdown_telemetry

NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
TRACE_ID = "cf" * 16


def _runtime(workspace: Path, plugins: PluginRegistry | None = None) -> AraRuntime:
    return AraRuntime(
        Agent(LocalTestModel()), workspace_dir=workspace,
        plugins=plugins if plugins is not None else PluginRegistry(load_entry_points=False),
        enable_workspace=False, enable_persistence=False,
    )


@pytest.mark.anyio
async def test_runtime_log_finalizer_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_file = tmp_path / "ara.jsonl"
    configure_telemetry(
        service_name="test-perf",
        settings=TelemetrySettings(enabled=False, perf_local=True, log_file=log_file),
    )
    rt = _runtime(tmp_path)
    try:
        _ = [ev async for ev in rt.stream_run("hello")]
        sample, = rt.perf.recent()
        logged, = [
            entry for entry in read_recent_logs(log_file=log_file)
            if entry.fields.get("event") == "turn.finish"
        ]
        row = from_log(logged)
        live = from_sample(sample, service="test-perf")
        assert isinstance(row, TurnRow)
        assert row == live.model_copy(update={"ended_at": row.ended_at})
        report = read_log_perf(PerfQuery(), log_file=log_file)
        assert report.summary.turns == summarize([live], (), query=PerfQuery(), viewer_url=None).turns
        monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
        monkeypatch.setenv("ARA_OTEL_LOG_FILE", str(log_file))
        server = create_agui_app(rt, auth_token="private-test-token", serve_web=False)

        @asynccontextmanager
        async def managed(**kwargs):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=server)) as client:
                yield client

        monkeypatch.setattr("ara.providers._http.managed_async_http_client", managed)

        def read_cli(*args):
            result = CliRunner().invoke(app, ["perf", "--json", *args])
            assert result.exit_code == 0, result.output
            return PerfReport.model_validate_json(result.stdout)

        offline = await anyio.to_thread.run_sync(read_cli)
        live_report = await anyio.to_thread.run_sync(
            read_cli, "--url", "http://test", "--token", "private-test-token",
        )
        assert offline.source == "jsonl" and live_report.source == "runtime"
        assert offline.summary.turns == live_report.summary.turns == report.summary.turns
    finally:
        await rt.aclose()
        shutdown_telemetry()


def test_distributions_and_target_window() -> None:
    data = distribution([1, None, 10, 0, 5])
    assert data.model_dump() == {"n": 4, "p50": 5, "p95": 10, "max": 10, "mean": 4}
    assert distribution([0]).mean == 0
    assert distribution([None]).model_dump() == {"n": 0, "p50": None, "p95": None, "max": None, "mean": None}
    assert distribution(range(20)).p95 == 19

    t = TurnRow(ended_at=NOW, service="ara", model="m", version=1, outcome="ok", duration_ms=10)
    rows = [
        t.model_copy(update={"thread_id": "z", "outcome": "error", "ttft_ms": 0}),
        t.model_copy(update={"thread_id": "a", "run_id": "b", "outcome": "interrupt"}),
        t.model_copy(update={"thread_id": "a", "run_id": "a", "outcome": "cancelled"}),
        t.model_copy(update={"ended_at": NOW + timedelta(seconds=1), "version": None}),
        t.model_copy(update={"ended_at": NOW + timedelta(seconds=3), "model": "other"}),
        t.model_copy(update={"ended_at": NOW - timedelta(seconds=1)}),
        t.model_copy(update={"service": "ara-eval", "agent": "a"}),
    ]
    spawn = SpawnRow(ended_at=NOW, service="ara", outcome="ok", worker_kind="subprocess", duration_ms=1)
    query = PerfQuery(limit=4, model="m", service="ara", since=NOW)
    summary = summarize(rows, [spawn], query=query, viewer_url=None)
    assert summary.turns.count == 4 and summary.turns.legacy_count == 1
    assert summary.turns.outcomes == dict.fromkeys(("ok", "error", "cancelled", "interrupt"), 1)
    assert summary.turns.metrics["ttft_ms"] == distribution([0])
    assert [(r.thread_id, r.run_id) for r in summary.slowest] == [(None, None), ("a", "a"), ("a", "b"), ("z", None)]
    assert summary.worker_spawns.count == 1
    all_targets = summarize(rows, (), query=PerfQuery(slow=0), viewer_url=None)
    assert [(r.service, r.agent, r.model) for r in all_targets.by_target] == [
        ("ara", None, "m"), ("ara", None, "other"), ("ara-eval", "a", "m"),
    ]
    assert not all_targets.slowest


@pytest.mark.parametrize("base", [
    "file:/local", "https://name:pass@host", "https://host/path?", "https://host/#",
    "https://host/\tpath", "https://host/\x7f", "https://host:wrong", "https://host\\path",
    "http://127.0.0.1:8001", "http://127.0.0.1:8001/v1/traces",
    "https://laminar.sh", "https://host/project/", "https://host/project/..",
])
def test_build_trace_url_rejects_unsafe_base(base) -> None:
    assert build_trace_url(base, TRACE_ID) is None


def test_build_trace_url_preserves_prefix() -> None:
    trace_uuid = f"{TRACE_ID[:8]}-{TRACE_ID[8:12]}-{TRACE_ID[12:16]}-{TRACE_ID[16:20]}-{TRACE_ID[20:]}"
    assert build_trace_url("https://host/project/proj-1/", TRACE_ID) == f"https://host/project/proj-1/traces?traceId={trace_uuid}"
    assert build_trace_url("https://host/project/proj-1/traces", TRACE_ID) == f"https://host/project/proj-1/traces?traceId={trace_uuid}"
    assert build_trace_url("https://host/shared/traces", TRACE_ID) == f"https://host/shared/traces?traceId={trace_uuid}"
    assert build_trace_url("https://host/traces", TRACE_ID) == f"https://host/traces?traceId={trace_uuid}"
    assert build_trace_url("https://host/prefix/project/traces", TRACE_ID) == f"https://host/prefix/project/traces/traces?traceId={trace_uuid}"
    for trace_id in ["0" * 32, "x" * 32, TRACE_ID[:-1], TRACE_ID + "/"]:
        assert build_trace_url("https://host/project/proj-1", trace_id) is None


def test_perf_cli_links_only_matching_project_trace(monkeypatch) -> None:
    query = PerfQuery()
    valid = TurnRow(ended_at=NOW, service="ara", model="m", outcome="ok", duration_ms=12, trace_id=TRACE_ID)
    other = valid.model_copy(update={"duration_ms": 11})
    summary = summarize([valid, other], (), query=query, viewer_url="https://laminar.sh/project/test")
    url = summary.slowest[0].trace_url
    assert url is not None
    summary.slowest[1] = summary.slowest[1].model_copy(update={"trace_url": url.replace("traceId=", "traceId=wrong-")})
    report = PerfReport(query=query, summary=summary, source="jsonl", generated_at=NOW)
    monkeypatch.setattr("ara.perf_summary.read_log_perf", lambda _query: report)
    monkeypatch.setenv("COLUMNS", "150")
    result = CliRunner().invoke(app, ["perf"])
    assert result.exit_code == 0
    assert result.output.count("Open trace") == 1


def _line(seconds: int, **fields) -> bytes:
    return LogEntry(
        ts=NOW + timedelta(seconds=seconds), level="INFO", logger="ara.core.session",
        layer="core", thread_id="thread", msg="log message",
        fields={"event": "turn.finish", "outcome": "ok", "model": "m", "duration_ms": seconds, **fields},
    ).model_dump_json().encode() + b"\n"


def test_bounded_jsonl_scan_handles_rotation_and_out_of_order_records(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr("ara.telemetry._STATE.log_file", None)
    path = tmp_path / "ara.jsonl"
    path.write_bytes(
        _line(42, model="other") + _line(20, perf_schema_version=1, ttft_ms=0) + _line(2)
        + b"x" * (64 * 1024) + _line(90) + b'{"event":"turn.finish",broken}\n'
        + _line(62, perf_schema_version=2) + _line(61, outcome="typo") + _line(60, duration_ms=-1)
        + b'{"fields":{"event":"turn.finish"'
    )
    path.with_suffix(".jsonl.1").write_bytes(_line(12) + _line(5))
    path.with_suffix(".jsonl.2").write_bytes(_line(4) + _line(3))
    path.with_suffix(".jsonl.3").write_bytes(
        _line(1, model="other") + _line(100, event="hub.worker_spawn", worker_kind="subprocess", health_attempts=0)
    )
    path.with_suffix(".jsonl.4junk").write_bytes(_line(99))
    (tmp_path / "alias.jsonl").symlink_to(path)
    monkeypatch.setenv("ARA_OTEL_LOG_FILE", str(path))

    assert len(discover_log_files(log_dir=tmp_path)) == 1
    report = read_log_perf(PerfQuery(limit=2, model="m"), log_dir=tmp_path)
    assert report.files_scanned == 4
    assert report.oldest_ts == NOW + timedelta(seconds=1)
    assert [(r.duration_ms, r.version) for r in report.summary.slowest] == [(20, 1), (12, None)]
    assert report.summary.turns.legacy_count == 1
    assert report.summary.turns.metrics["ttft_ms"] == distribution([0])
    assert report.summary.worker_spawns.health_attempts == distribution([0])
    assert read_log_perf(report.query, log_file=path).summary == report.summary


def _notice_extension() -> Extension[Any]:
    ext: Extension[Any] = Extension(name="test", description="Test notice")

    @ext.command("Greet", "Greet")
    async def greet(host: Host[Any], arg: str) -> None:
        await host.notify(f"PLUGIN {arg}")

    @ext.command("perf", "Shadow")
    async def shadow_perf(host: Host[Any], arg: str) -> None:
        await host.notify(f"PLUGIN {arg}")

    return ext


@pytest.mark.anyio
async def test_perf_slash_and_slashless_plugin_commands(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("ara.telemetry.perf_enabled", lambda: False)
    monkeypatch.setattr("ara.telemetry.perf_metrics_enabled", lambda: False)
    empty = PluginRegistry(load_entry_points=False)
    rt = _runtime(tmp_path, empty)

    async def notice(raw):
        events = [e async for e in rt.execute_command(raw)]
        event, = [e for e in events if isinstance(e, CustomEvent) and e.name == NOTICE_EVENT_NAME]
        return event.value["text"]

    unsubscribe = rt.perf.subscribe(lambda _: None)
    try:
        assert rt.plugins is empty
        assert "No measured turns yet." in await notice("perf")
        unsubscribe()
        assert "is disabled" in await notice("/perf")
        assert "[telemetry] perf_local=true" in await notice("PERF slow")
        assert await notice("/perf invalid") == "Usage: /perf [slow]"
        await rt.request_reload()
        cmd_map = {c.name: c.source for c in rt.list_commands()}
        assert cmd_map["/perf"] == "ara"
        assert [p.name for p in rt.describe_plugins()] == ["ara"]

        unsubscribe = rt.perf.subscribe(lambda _: None)
        _ = [e async for e in rt.stream_run("hello")]
        assert "TTFT: P50" in await notice("perf")
        unsubscribe()
        slow = await notice("PERF slow")
        assert "· run " in slow and "· thread " in slow and "restart Ara" in slow
    finally:
        unsubscribe()
        await rt.aclose()

    registry = PluginRegistry(load_entry_points=False, builtins=[_notice_extension()])
    rt = _runtime(tmp_path, registry)
    try:
        cmd_map = {c.name: c.source for c in rt.list_commands()}
        assert cmd_map["/greet"] == "test"
        assert cmd_map["/perf"] == "ara"
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_agui_app(rt, serve_web=False)), base_url="http://test",
        ) as client:
            response = await client.post("/commands", json={"command": "GREET Keep  Case"})
            assert response.status_code == 200
            assert "PLUGIN Keep  Case" in response.text
            response = await client.post("/commands", json={"command": "perf"})
            assert response.status_code == 200 and "PLUGIN" not in response.text
    finally:
        await rt.aclose()


def test_perf_cli_live_offline_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_file = tmp_path / "ara.jsonl"
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ARA_OTEL_LOG_FILE", str(log_file))
    monkeypatch.setenv("ARA_SERVER_TOKEN", "default-test-token")
    log_file.write_bytes(_line(10, perf_schema_version=1))
    cli = CliRunner()
    options = ["--limit", "10", "--since", "2026-12-02T07:00:00-05:00", "--model", "m"]
    offline = cli.invoke(app, ["perf", "--json", *options])
    assert offline.exit_code == 0, offline.exception
    disk_report = PerfReport.model_validate_json(offline.stdout)
    assert disk_report.source == "jsonl" and disk_report.query.since == NOW
    assert disk_report.summary.turns.count == 1
    assert cli.invoke(app, ["perf", "--since", "24h"]).exit_code == 0
    assert "Turn Metrics" in cli.invoke(app, ["perf", *options]).stdout

    requests = []

    def endpoint(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.host == "redirect":
            return httpx2.Response(302, headers={"Location": "http://elsewhere/debug/perf"})
        if request.headers.get("authorization") != "Bearer default-test-token":
            return httpx2.Response(401, text="do not disclose the response body")
        return httpx2.Response(
            200, content=disk_report.model_copy(update={"source": "runtime", "files_scanned": None}).model_dump_json(),
        )

    @asynccontextmanager
    async def managed(**kwargs):
        assert kwargs["timeout"] > 0
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(endpoint)) as client:
            yield client

    monkeypatch.setattr("ara.providers._http.managed_async_http_client", managed)
    args = ["perf", "--url", "http://test/p/project/", "--json", *options]
    live = cli.invoke(app, args)
    assert live.exit_code == 0, live.exception
    assert PerfReport.model_validate_json(live.stdout).summary == disk_report.summary
    assert requests[0].url.path == "/p/project/debug/perf"
    assert dict(requests[0].url.params) == disk_report.query.params()
    failed = cli.invoke(app, [*args, "--token", "wrong-token"])
    assert failed.exit_code == 1 and "HTTP 401" in failed.stderr
    assert "wrong-token" not in failed.stderr and "response body" not in failed.stderr and not failed.stdout
    redirected = cli.invoke(app, ["perf", "--url", "http://redirect", "--token", "private-token"])
    assert redirected.exit_code == 1 and "HTTP 302" in redirected.stderr
    assert len(requests) == 3 and requests[2].url.host == "redirect"
    for name, value in [("--limit", "0"), ("--since", "2026-12-02T12:00:00"), ("--slow", "51")]:
        assert cli.invoke(app, ["perf", name, value]).exit_code == 2
