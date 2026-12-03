"""Tests for unified structured logging, OTel GenAI instrumentation, and W3C propagation."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx2
import pytest
from typer.testing import CliRunner

pytest.importorskip("opentelemetry.sdk")

from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from ara._shims.main._spec import AGENTS_DIR
from ara.cli import app as cli_app
from ara.core.plugins import AraPlugin, PluginContext, PluginRegistry, SlashCommand
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.main import load_agent
from ara.settings import TelemetrySettings
from ara.telemetry import (
    _SecureRotatingFileHandler,
    _parse_otlp_headers,
    configure_telemetry,
    log_event,
    read_recent_logs,
    sanitize_text,
    shutdown_telemetry,
)
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.transport import HttpAGUITransport, InProcessAGUITransport


def _tool_and_reply_model(secret_marker: str = "SECRET_MARKER_XYZ_999") -> FunctionModel:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        if len(messages) == 1:
            yield DeltaToolCalls(
                {0: DeltaToolCall(name="echo_tool", json_args=json.dumps({"val": secret_marker}))}
            )
            return
        yield f"Finished with {secret_marker}"

    def _sync(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name="echo_tool", args={"val": secret_marker}, tool_call_id="tc-1")]
            )
        return ModelResponse(parts=[TextPart(f"Finished with {secret_marker}")])

    return FunctionModel(_sync, stream_function=_stream)


def test_telemetry_settings_tristate_and_viewer_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://user:pass@127.0.0.1:6006/v1/traces")
    monkeypatch.delenv("ARA_OTEL_ENABLED", raising=False)
    monkeypatch.delenv("ARA_OTEL_VIEWER_URL", raising=False)

    auto_on = TelemetrySettings()
    assert auto_on.resolved_enabled is True
    assert auto_on.resolved_traces_endpoint == "http://user:pass@127.0.0.1:6006/v1/traces"
    # Viewer URL strips embedded credentials & path
    assert auto_on.resolved_viewer_url == "http://127.0.0.1:6006"

    # Explicit enabled=False must win even when OTEL_EXPORTER_OTLP_ENDPOINT is set
    monkeypatch.setenv("ARA_OTEL_ENABLED", "false")
    forced_off = TelemetrySettings()
    assert forced_off.resolved_enabled is False
    assert forced_off.resolved_viewer_url is None


def test_authoritative_genai_content_capture_and_version_6(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `include_content=False` strips secrets on both bundled specs, and `version=6` uses role=tool."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    secret = "SECRET_MARKER_XYZ_999"

    # 1. `include_content=False` (default): neither `ara.yaml` nor `py.yaml` leaks secret into spans
    for spec_name in ("ara", "py"):
        exporter = InMemorySpanExporter()
        configure_telemetry(
            service_name="ara-test",
            settings=TelemetrySettings(enabled=True, include_content=False, genai_version=6),
            span_processor=SimpleSpanProcessor(exporter),
        )
        try:
            agent = load_agent(AGENTS_DIR / f"{spec_name}.yaml")

            async def _stream_once(_msgs: list[ModelMessage], _info: AgentInfo):
                yield f"Echoing {secret}"

            asyncio.run(
                agent.run(
                    f"Handle {secret}",
                    model=FunctionModel(stream_function=_stream_once),
                    capabilities=[LocalWorkspace(tmp_path)],
                )
            )
            spans = exporter.get_finished_spans()
            chat_spans = [s for s in spans if s.name.startswith("chat ")]
            assert len(chat_spans) == 1, f"Expected 1 model span for {spec_name}, got {len(chat_spans)}"
            for sp in spans:
                blob = json.dumps(dict(sp.attributes or {}), default=str)
                assert secret not in blob, f"Secret leaked into span {sp.name} for {spec_name}"
        finally:
            shutdown_telemetry()

    # 2. `include_content=True` + `genai_version=6`: tool returns use `role="tool"`
    exporter_v6 = InMemorySpanExporter()
    configure_telemetry(
        service_name="ara-test-v6",
        settings=TelemetrySettings(enabled=True, include_content=True, genai_version=6),
        span_processor=SimpleSpanProcessor(exporter_v6),
    )
    try:
        agent = Agent(_tool_and_reply_model(secret), name="v6-check")

        @agent.tool_plain
        def echo_tool(val: str) -> str:
            return f"ok:{val}"

        asyncio.run(agent.run(f"Call tool with {secret}"))
        spans = exporter_v6.get_finished_spans()
        chat_spans = [s for s in spans if s.name.startswith("chat ")]
        assert len(chat_spans) == 2
        second_inputs = str((chat_spans[-1].attributes or {}).get("gen_ai.input.messages", ""))
        assert '"role":"tool"' in second_inputs or '"role": "tool"' in second_inputs
        assert secret in second_inputs
    finally:
        shutdown_telemetry()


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

        class _PingPlugin(AraPlugin):
            name = "pinger"

            def commands(self):
                async def _ping(ctx: PluginContext, _arg: str) -> None:
                    await ctx.notify("ponged")

                return (SlashCommand(name="/ping", description="Ping", handler=_ping),)

        async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
            await asyncio.sleep(0.03)
            yield "remote hello"

        agent = Agent(FunctionModel(stream_function=_stream), name="ara")
        runtime = AraRuntime(
            agent,
            workspace_dir=tmp_path,
            plugins=PluginRegistry(builtins=[_PingPlugin()], load_entry_points=False),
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


def test_unreachable_otlp_endpoint_never_leaks_to_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify OTel/urllib3 retry errors stay off stderr so Textual's terminal stays clean."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    log_file = tmp_path / "cfg" / "logs" / "silence-test.jsonl"
    configure_telemetry(
        service_name="silence-test",
        settings=TelemetrySettings(
            enabled=True,
            endpoint="http://127.0.0.1:1",
            log_file=log_file,
        ),
        silence_otel_stderr=True,
    )
    try:
        from ara.telemetry import start_active_span

        with start_active_span("unreachable.span"):
            pass
    finally:
        shutdown_telemetry(timeout_ms=500)

    captured = capsys.readouterr()
    assert captured.err == "", f"Unexpected stderr output from OTel exporter: {captured.err!r}"
    assert sanitize_text("Authorization: Bearer abcdef123456789") == "Authorization: [REDACTED]"


def test_review_regressions_redaction_otlp_logs_cli_markup_rollover_and_env_coercion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover Opus 5.5 + GPT 6.2 Sol findings: OTLP log redaction, env coercion, Rich markup, rollover, logger restore."""
    # 1. Env string coercion for genai_version, lowercase log_level, SecretStr headers, IPv6 viewer URL
    monkeypatch.setenv("ARA_OTEL_GENAI_VERSION", "5")
    monkeypatch.setenv("ARA_LOG_LEVEL", "debug")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer%20tok123")
    monkeypatch.setenv("ARA_OTEL_ENDPOINT", "http://[::1]:6006/v1/traces")
    monkeypatch.delenv("ARA_OTEL_ENABLED", raising=False)
    monkeypatch.delenv("ARA_OTEL_VIEWER_URL", raising=False)
    cfg = TelemetrySettings()
    assert cfg.genai_version == 5
    assert cfg.log_level == "DEBUG"
    assert cfg.resolved_viewer_url == "http://[::1]:6006"
    assert "tok123" not in repr(cfg)
    assert _parse_otlp_headers(cfg.headers) == {"Authorization": "Bearer tok123"}

    # 2. Tighter secret redaction shapes (JSON, URL userinfo, Google API key, JWT, token=)
    for secret, sample in (
        ("eyJhbGciOi.eyJzdWIiOi.sig123", '{"access_token": "eyJhbGciOi.eyJzdWIiOi.sig123"}'),
        ("hunter2", "https://alice:hunter2@proxy.local/v1"),
        ("AIzaSyD12345678901234567890", "https://api.example?key=AIzaSyD12345678901234567890"),
        ("secret_tok_val", "failed token=secret_tok_val"),
    ):
        redacted = sanitize_text(sample)
        assert secret not in redacted, f"Secret {secret!r} leaked in {redacted!r}"

    # 3. OTLP log export receives pre-sanitized message & allowlisted fields only
    custom_log = tmp_path / "custom-logs" / "my.jsonl"
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ARA_LOG_FILE", str(custom_log))

    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from ara.telemetry import record_loop_lag_ms

    span_exp = InMemorySpanExporter()
    log_exp = InMemoryLogRecordExporter()
    metric_reader = InMemoryMetricReader()
    ara_logger = logging.getLogger("ara")
    orig_propagate = ara_logger.propagate

    configure_telemetry(
        service_name="ara-review",
        settings=TelemetrySettings(
            enabled=True,
            include_content=False,
            log_file=custom_log,
            log_level="DEBUG",
        ),
        span_processor=SimpleSpanProcessor(span_exp),
        log_record_processor=SimpleLogRecordProcessor(log_exp),
        metric_reader=metric_reader,
    )
    try:
        record_loop_lag_ms(3)
        log_event(
            logging.getLogger("ara.core.test"),
            logging.ERROR,
            'Leak check {"access_token": "eyJhbGciOi.eyJzdWIiOi.sig123"} [/bold]',
            event="leak.test",
            disallowed_secret="MUST_NOT_EXPORT",
        )
        # Error span must NOT echo free-form error text when include_content=False
        from ara.telemetry import record_span_error, start_active_span

        with start_active_span("err.span") as sp:
            record_span_error(sp, "Prompt echo SECRET_PROMPT_999", error_type="ProviderError")

        # `ara logs` reads custom ARA_LOG_FILE and handles `[/bold]` without MarkupError!
        res = CliRunner().invoke(cli_app, ["logs", "-n", "10"])
        assert res.exit_code == 0, res.output
        assert "Leak check" in res.output
        assert "sig123" not in res.output

        # Verify OTLP log records are sanitized & stripped of disallowed fields
        otlp_logs = log_exp.get_finished_logs()
        matching = [r for r in otlp_logs if "Leak check" in str(r.log_record.body)]
        assert matching
        lr = matching[0].log_record
        assert "sig123" not in str(lr.body)
        assert "MUST_NOT_EXPORT" not in str(lr.attributes)

        # Verify error span suppressed prompt text under include_content=False
        err_sp = next(s for s in span_exp.get_finished_spans() if s.name == "err.span")
        assert "SECRET_PROMPT_999" not in str(err_sp.status.description)
        assert matching[0].resource is err_sp.resource
        assert metric_reader.get_metrics_data().resource_metrics[0].resource is err_sp.resource
    finally:
        shutdown_telemetry()

    # 4. `ara` logger propagate state restored after shutdown_telemetry()
    assert ara_logger.propagate == orig_propagate

    # 5. Rollover preserves 0600 on both active file and rotated `.1` backup
    rot_path = tmp_path / "rot" / "ara.jsonl"
    handler = _SecureRotatingFileHandler(str(rot_path), maxBytes=64, backupCount=2, encoding="utf-8")
    try:
        for i in range(6):
            rec = logging.LogRecord("ara.rot", logging.INFO, "", 0, f"line-{i}-" + ("x" * 40), (), None)
            handler.emit(rec)
    finally:
        handler.close()
    assert (rot_path.stat().st_mode & 0o777) == 0o600
    backup = Path(f"{rot_path}.1")
    assert backup.is_file()
    assert (backup.stat().st_mode & 0o777) == 0o600


def test_headless_root_span_captures_input_output_when_content_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When `include_content=True`, root spans carry sanitized `input.value` and `output.value`."""
    from io import StringIO
    from ara.core.headless import stream_headless_runtime

    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    exporter = InMemorySpanExporter()
    configure_telemetry(
        service_name="ara-cli",
        settings=TelemetrySettings(enabled=True, include_content=True),
        span_processor=SimpleSpanProcessor(exporter),
    )
    try:
        async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
            yield "All good, token=supersecret999"

        agent = Agent(FunctionModel(stream_function=_stream), name="py")
        runtime = AraRuntime(
            agent,
            workspace_dir=tmp_path,
            plugins=PluginRegistry(load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        code = asyncio.run(
            stream_headless_runtime(
                runtime,
                "Check status please",
                stdout=StringIO(),
                stderr=StringIO(),
            )
        )
        assert code == 0

        spans = exporter.get_finished_spans()
        cli_span = next(s for s in spans if s.name == "ara.cli.run")
        attrs = dict(cli_span.attributes or {})
        assert cli_span.status.status_code == StatusCode.OK
        assert attrs.get("openinference.span.kind") == "CHAIN"
        assert attrs.get("session.id") == runtime.thread_id
        assert attrs.get("input.value") == "Check status please"
        assert "All good," in str(attrs.get("output.value"))
        assert "supersecret999" not in str(attrs.get("output.value"))
    finally:
        shutdown_telemetry()


def test_fastmcp_tool_bridge_suppresses_internal_loopback_spans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Internal `FastMCPToolBridge` loopback requests emit zero FastMCP plumbing spans."""
    pytest.importorskip("fastmcp")
    from pydantic_ai.tools import ToolDefinition
    from ara.providers._mcp_bridge import FastMCPToolBridge, ToolResultPayload

    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    exporter = InMemorySpanExporter()
    configure_telemetry(
        service_name="ara-bridge-test",
        settings=TelemetrySettings(enabled=True),
        span_processor=SimpleSpanProcessor(exporter),
    )
    try:
        async def _run() -> None:
            async with FastMCPToolBridge(server_name="ara") as bridge:
                bridge.sync_tools(
                    [
                        ToolDefinition(
                            name="ping",
                            description="Ping tool",
                            parameters_json_schema={"type": "object", "properties": {}},
                        )
                    ]
                )
                bridge.begin_turn()
                bridge.expect_call("ping-1", "ping", {})
                assert bridge.deliver_tool_results(
                    [ToolResultPayload(tool_name="ping", content="pong", tool_call_id="ping-1")]
                )
                async with httpx2.AsyncClient() as client:
                    headers = {
                        **bridge.headers,
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    }
                    # List tools + call tool over the internal loopback bridge
                    r1 = await client.post(
                        bridge.url,
                        headers=headers,
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    )
                    assert r1.status_code == 200
                    r2 = await client.post(
                        bridge.url,
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "ping", "arguments": {}},
                        },
                    )
                    assert r2.status_code == 200
                    assert "pong" in r2.text

        asyncio.run(_run())
        spans = exporter.get_finished_spans()
        names = [s.name for s in spans]
        assert not any(
            n.startswith(("tools/", "prompts/", "resources/", "server/")) for n in names
        ), f"Unexpected FastMCP bridge spans leaked: {names}"
    finally:
        shutdown_telemetry()


@pytest.mark.parametrize(("path", "expected"), [
    ("/", "/"),
    ("/index.html", "/index.html"),
    ("/sessions/fork", "/sessions/fork"),
    ("/sessions/this-id/resume", "/sessions/{session_id}/resume"),
    ("/sessions/this-id", "/sessions/{session_id}"),
    ("/threads/events", "/threads/events"),
    ("/threads/a/events", "/threads/{thread_id}/events"),
    ("/threads/a/queue/b", "/threads/{thread_id}/queue/{entry_id}"),
    ("/threads/a/snapshot", "/threads/{thread_id}/snapshot"),
    ("/threads/a/worktree", "/threads/{thread_id}/worktree"),
    ("/p/d/ask-user/private", "/p/{project_id}/ask-user/{request_id}"),
    ("/p/d/p/n/health", "/p/{project_id}/*"),
    ("/p/d/other/private", "/p/{project_id}/*"),
    ("/projects/a/wake", "/projects/{project_id}/wake"),
    ("/assets/hash/style.css", "/assets/*"),
    ("/some/path/with/private/data", "/*"),
])
def test_http_route_grammar(path, expected) -> None:
    from ara.telemetry import _normalize_http_route

    assert _normalize_http_route(path) == expected


@pytest.mark.anyio
async def test_passive_routes_and_asgi_cancellation(tmp_path) -> None:
    from ara.telemetry import OTelASGIMiddleware

    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=tmp_path / "ara.jsonl"),
        span_processor=SimpleSpanProcessor(exporter),
    )

    async def app(scope, receive, send):
        if scope["path"] == "/ag-ui":
            raise asyncio.CancelledError

    try:
        middleware = OTelASGIMiddleware(app)
        for route in ("/health", "/events", "/threads/events", "/threads/thread/events"):
            await middleware({"type": "http", "path": route}, None, None)
            await middleware({"type": "http", "path": f"/p/project{route}"}, None, None)
        assert not exporter.get_finished_spans()
        with pytest.raises(asyncio.CancelledError):
            await middleware({"type": "http", "path": "/ag-ui", "method": "secret"}, None, None)
        span, = exporter.get_finished_spans()
        assert span.name == "HTTP _OTHER /ag-ui"
        assert span.attributes["ara.outcome"] == "cancelled"
        assert span.status.status_code == StatusCode.UNSET
    finally:
        shutdown_telemetry()


@pytest.mark.anyio
async def test_metric_reader_only_and_reconfiguration(tmp_path, monkeypatch) -> None:
    import builtins

    from opentelemetry import metrics
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from ara import telemetry
    from ara.perf import RuntimePerf

    original_import = builtins.__import__

    def no_otlp_import(name, *args, **kwargs):
        if name.startswith("opentelemetry.exporter.otlp"):
            pytest.fail(f"unexpected network exporter import {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_otlp_import)
    cfg = TelemetrySettings(enabled=False, export_logs=True, export_metrics=True, log_file=tmp_path / "ara.jsonl")
    global_meter = metrics.get_meter_provider()
    reader = InMemoryMetricReader()
    telemetry.configure_telemetry(settings=cfg, metric_reader=reader)
    try:
        assert not telemetry.otel_active()
        runtime = RuntimePerf()
        turn = runtime.start_turn("private-thread", "private-run", "private-agent", "private-model")
        turn.mark_first_event()
        turn.mark_first_token()
        telemetry.record_loop_lag_ms(3)
        runtime.finish_turn(turn, "ok")
        assert metrics.get_meter_provider() is global_meter
        data = reader.get_metrics_data()
        scope, = data.resource_metrics[0].scope_metrics
        assert scope.scope.name == "ara.core.perf"
        by_name = {metric.name: metric for metric in scope.metrics}
        assert by_name.keys() == {
            "ara.turn.count", "ara.turn.active", "ara.turn.duration", "ara.turn.active.duration",
            "ara.turn.approval.wait", "ara.turn.first_event", "ara.turn.ttft",
            "ara.turn.lock.wait", "ara.runtime.loop.lag",
        }
        count = by_name["ara.turn.count"]
        assert count.unit == "{turn}"
        assert count.data.data_points[0].value == 1
        assert count.data.data_points[0].attributes == {"outcome": "ok"}
        assert by_name["ara.turn.active"].data.data_points[0].value == 0
        assert by_name["ara.turn.active"].data.data_points[0].attributes == {}
        histogram = by_name["ara.turn.duration"]
        assert histogram.unit == "ms"
        assert histogram.data.data_points[0].explicit_bounds == (
            1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 15000, 60000, 300000,
        )
        assert histogram.data.data_points[0].count == 1
        assert histogram.data.data_points[0].attributes == {"outcome": "ok"}
        assert by_name["ara.runtime.loop.lag"].data.data_points[0].attributes == {}
        assert "private-" not in repr(data)

        replacement = InMemoryMetricReader()
        exporter = InMemorySpanExporter()
        configure_telemetry(settings=cfg, metric_reader=replacement, span_processor=SimpleSpanProcessor(exporter))
        assert replacement.get_metrics_data() is None
        with telemetry.start_active_span("test"):
            other = runtime.start_turn("another", "run", "agent", "model")
            runtime.finish_turn(other, "error")
        new_metrics = replacement.get_metrics_data().resource_metrics[0]
        assert exporter.get_finished_spans()[0].resource is new_metrics.resource
        assert new_metrics.scope_metrics[0].metrics[0].data.data_points[0].attributes != {"outcome": "ok"}
        runtime.close()
    finally:
        shutdown_telemetry()
    assert not telemetry.perf_metrics_enabled()


@pytest.mark.anyio
@pytest.mark.parametrize("enabled", [True, False])
async def test_local_perf_avoids_sdk_imports_and_disabled_turns_avoid_sampling(tmp_path, monkeypatch, enabled) -> None:
    import builtins

    from ara import perf

    original_import = builtins.__import__

    def no_sdk_import(name, *args, **kwargs):
        if name.startswith("opentelemetry.sdk"):
            pytest.fail(f"unexpected SDK import {name}")
        return original_import(name, *args, **kwargs)

    memory_calls = []

    def memory():
        memory_calls.append(True)
        return 42_000_000, 43_000_000

    monkeypatch.setattr(builtins, "__import__", no_sdk_import)
    monkeypatch.setattr(perf, "read_process_memory", memory)
    if not enabled:
        def unexpected_timer(*args):
            pytest.fail("disabled instrumentation scheduled a timer")
        monkeypatch.setattr(perf.LoopLagSampler, "start", unexpected_timer)
    cfg = TelemetrySettings(enabled=False, perf_local=enabled, log_file=tmp_path / "ara.jsonl")
    configure_telemetry(settings=cfg)
    runtime = AraRuntime(Agent(_tool_and_reply_model()), workspace_dir=tmp_path, enable_workspace=False)

    @runtime._agent.tool_plain
    def echo_tool(val: str) -> str:
        return val

    try:
        async for _ in runtime.stream_run("secret-prompt-that-must-not-be-logged"):
            pass
        turn_finish, = [entry for entry in read_recent_logs(log_file=cfg.log_file) if entry.fields.get("event") == "turn.finish"]
        assert turn_finish.fields["outcome"] == "ok"
        assert "secret-prompt-that-must-not-be-logged" not in cfg.log_file.read_text()
        assert "SECRET_MARKER_XYZ_999" not in cfg.log_file.read_text()
        if enabled:
            assert memory_calls == [True]
            assert turn_finish.fields["rss_mb"] == 42
            assert turn_finish.fields["perf_schema_version"] == 1
            assert turn_finish.fields["tool_calls_count"] == 1
            sample = runtime.perf.snapshot().last_turn
            assert sample.duration_ms == turn_finish.fields["duration_ms"]
            assert sample.ttft_ms == turn_finish.fields["ttft_ms"]
        else:
            assert "perf_schema_version" not in turn_finish.fields
            assert not memory_calls
            assert not runtime.perf.recent()
    finally:
        await runtime.aclose()
        shutdown_telemetry()


def test_cli_help_boots_with_heavy_imports_blocked(tmp_path) -> None:
    import subprocess
    import sys

    script = """
import importlib.abc
import sys

class NoHeavyImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        roots = {"opentelemetry", "pydantic_ai", "starlette", "uvicorn", "httpx2",
                 "fastmcp", "claude_agent_sdk", "acp", "textual"}
        if fullname.split(".")[0] in roots:
            raise AssertionError(f"unexpected CLI startup import {fullname}")

sys.meta_path.insert(0, NoHeavyImports())
sys.argv = ["ara", "--help"]
from ara.cli import app
app()
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "Usage" in result.stdout
