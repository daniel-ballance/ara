"""TUI-side telemetry: unified TUI -> Core -> GenAI traces, queued-turn isolation, and W3C propagation.

Core-only telemetry (redaction, OTLP export, metrics, route grammar) lives in
`ara-core/tests/test_telemetry.py`.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import httpx2
import pytest

pytest.importorskip("opentelemetry.sdk")

from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from pydantic_ai import Agent, ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ara.core.plugins import Extension, Host, PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.settings import TelemetrySettings
from ara.telemetry import configure_telemetry, log_event, read_recent_logs, shutdown_telemetry
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.transport import HttpAGUITransport, InProcessAGUITransport


def test_in_process_tui_unified_trace_queued_turn_isolation_and_redacted_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify TUI -> Core -> GenAI parentage, queued turn isolation, and 0600 redacted JSONL logs."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    exporter = InMemorySpanExporter()
    log_file = tmp_path / "cfg" / "logs" / "ara.jsonl"

    configure_telemetry(
        service_name="ara",
        settings=TelemetrySettings(enabled=True, log_file=log_file, log_level="DEBUG"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    try:
        turn_counter = {"n": 0}

        async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
            turn_counter["n"] += 1
            await asyncio.sleep(0.03)
            yield f"answer #{turn_counter['n']}"

        agent = Agent(FunctionModel(stream_function=_stream), name="py")
        transport = InProcessAGUITransport(
            agent,
            workspace_dir=tmp_path,
            plugins=PluginRegistry(load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        app = AraTuiApp(transport, workspace_dir=tmp_path, customizations=TuiCustomizations())

        async def _run() -> None:
            async with app.run_test(size=(100, 28)) as pilot:
                await pilot.pause()
                # Submit turn 1 and immediately queue turn 2 while turn 1 is running
                await app._submit_user_input("first turn")
                await app._submit_user_input("second queued turn")
                for _ in range(60):
                    if app.state.last_assistant_text == "answer #2" and not app.state.is_running:
                        break
                    await pilot.pause(0.05)
                assert app.state.last_assistant_text == "answer #2"

                # Emit a log containing secrets to verify redaction
                log_event(
                    logging.getLogger("ara.tui.test"),
                    logging.WARNING,
                    "Auth failed with Bearer topsecret99999 and sk-livekey1234567890",
                    event="auth.warn",
                    secret_ignored="should_drop",
                )

                # `/trace` and `/logs` work cleanly in the TUI
                await app.execute_slash_command("/trace")
                await app.execute_slash_command("/logs 5")
                await pilot.pause()

        asyncio.run(_run())

        spans = exporter.get_finished_spans()
        tui_spans = [s for s in spans if s.name == "ara.tui.turn"]
        core_spans = [s for s in spans if s.name == "ara.core.turn"]
        assert len(tui_spans) == 2
        assert len(core_spans) == 2

        # Queued turn 2 MUST have a distinct trace_id (not nested under turn 1!)
        assert tui_spans[0].context.trace_id != tui_spans[1].context.trace_id
        # Clean turns set openinference CHAIN kind, OK status, session.id, and omit content by default
        for sp in tui_spans + core_spans:
            attrs = dict(sp.attributes or {})
            assert attrs.get("openinference.span.kind") == "CHAIN"
            assert sp.status.status_code == StatusCode.OK
            assert attrs.get("session.id")
            assert "input.value" not in attrs
            assert "output.value" not in attrs
        # Each core turn nests directly under its matching TUI turn
        tui_by_trace = {s.context.trace_id: s.context.span_id for s in tui_spans}
        for core_sp in core_spans:
            assert core_sp.parent is not None
            assert core_sp.parent.span_id == tui_by_trace[core_sp.context.trace_id]

        # JSONL log file has 0600 perms, carries unified tui+core trace_ids, and redacts secrets
        assert log_file.is_file()
        assert (log_file.stat().st_mode & 0o777) == 0o600
        raw_text = log_file.read_text(encoding="utf-8")
        assert "topsecret99999" not in raw_text
        assert "sk-livekey1234567890" not in raw_text
        assert "[REDACTED]" in raw_text
        assert "should_drop" not in raw_text

        entries = read_recent_logs(log_file=log_file, limit=50)
        layers = {e.layer for e in entries}
        assert {"tui", "core"}.issubset(layers)
        # Telemetry configured is DEBUG (not noisy INFO) and finish entries carry duration_ms
        cfg_entries = [e for e in entries if e.fields.get("event") == "telemetry.configured"]
        assert cfg_entries and all(e.level == "DEBUG" for e in cfg_entries)
        finish_entries = [e for e in entries if e.fields.get("event") in ("turn.finish", "tui.turn.finish")]
        assert finish_entries and all("duration_ms" in e.fields for e in finish_entries)
        trace_hexes = {f"{s.context.trace_id:032x}" for s in tui_spans}
        assert any(e.trace_id in trace_hexes and e.layer == "core" for e in entries)
        assert any(e.trace_id in trace_hexes and e.layer == "tui" for e in entries)
    finally:
        shutdown_telemetry()


def test_http_distributed_w3c_trace_propagation_agui_and_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify W3C traceparent propagates across `HttpAGUITransport` -> `OTelASGIMiddleware` -> `AraRuntime`."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    exporter = InMemorySpanExporter()
    configure_telemetry(
        service_name="ara-split",
        settings=TelemetrySettings(enabled=True, include_content=False),
        span_processor=SimpleSpanProcessor(exporter),
    )
    try:

        ping_ext: Extension[Any] = Extension(name="pinger")

        @ping_ext.command("/ping", "Ping")
        async def _ping(host: Host[Any], _arg: str) -> None:
            await host.notify("ponged")

        async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
            await asyncio.sleep(0.03)
            yield "remote hello"

        agent = Agent(FunctionModel(stream_function=_stream), name="ara")
        runtime = AraRuntime(
            agent,
            workspace_dir=tmp_path,
            plugins=PluginRegistry(builtins=[ping_ext], load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        asgi_app = create_agui_app(runtime)

        async def _run() -> None:
            client = httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=asgi_app),
                base_url="http://testserver",
            )
            transport = HttpAGUITransport("http://testserver/ag-ui", client=client)
            try:
                health_resp = await client.get("/health")
                assert health_resp.status_code == 200

                events = [ev async for ev in transport.stream_run("hi remote")]
                assert any(getattr(ev, "delta", "") == "remote hello" for ev in events)

                cmd_events = [ev async for ev in transport.execute_command("/ping")]
                assert cmd_events
            finally:
                await transport.aclose()
                await client.aclose()
                await runtime.aclose()

        asyncio.run(_run())

        spans = exporter.get_finished_spans()
        # `/health` probes must NOT create noisy spans
        assert not any("/health" in s.name for s in spans)
        agui_client = next(
            s for s in spans if s.name == "HTTP POST /ag-ui" and s.kind == SpanKind.CLIENT
        )
        agui_server = next(
            s for s in spans if s.name == "HTTP POST /ag-ui" and s.kind == SpanKind.SERVER
        )
        core_turn = next(s for s in spans if s.name == "ara.core.turn")
        assert agui_client.status.status_code == StatusCode.OK
        assert agui_server.status.status_code == StatusCode.OK
        assert core_turn.status.status_code == StatusCode.OK

        # Single distributed trace across client -> server -> core
        assert agui_client.context.trace_id == agui_server.context.trace_id == core_turn.context.trace_id
        assert agui_server.parent is not None
        assert agui_server.parent.span_id == agui_client.context.span_id
        assert core_turn.parent is not None
        assert core_turn.parent.span_id == agui_server.context.span_id
        # Pure ASGI middleware kept SERVER span open until core streaming completed
        assert agui_server.end_time is not None and core_turn.end_time is not None
        assert agui_server.end_time >= core_turn.end_time

        # `/commands` SSE stream also propagates W3C traceparent cleanly
        cmd_client = next(
            s for s in spans if s.name == "HTTP POST /commands" and s.kind == SpanKind.CLIENT
        )
        cmd_server = next(
            s for s in spans if s.name == "HTTP POST /commands" and s.kind == SpanKind.SERVER
        )
        assert cmd_client.context.trace_id == cmd_server.context.trace_id
        assert cmd_server.parent is not None
        assert cmd_server.parent.span_id == cmd_client.context.span_id
    finally:
        shutdown_telemetry()
