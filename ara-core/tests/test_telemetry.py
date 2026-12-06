"""Tests for unified structured logging, OTel GenAI instrumentation, and W3C propagation."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

import httpx2
import pytest
from typer.testing import CliRunner

pytest.importorskip("opentelemetry.sdk")

from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from ara._shims.main._spec import AGENTS_DIR
from ara.cli import app as cli_app
from ara.core.plugins import PluginRegistry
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
from ara.telemetry.laminar_sql import query_laminar_sql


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


@pytest.mark.parametrize("failure", ["exporter", "processor"])
def test_log_bridge_shuts_down_provider_when_construction_fails(
    failure: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry.sdk.logs import LoggerProvider

    from ara.telemetry.log_bridge import build_otel_log_handler

    stopped = []
    original_shutdown = LoggerProvider.shutdown
    problem = RuntimeError(f"failed to create {failure}")

    def track_shutdown(provider):
        stopped.append(provider)
        return original_shutdown(provider)

    def fail(**_kwargs):
        raise problem

    monkeypatch.setattr(LoggerProvider, "shutdown", track_shutdown)
    exporter = "opentelemetry.exporter.otlp.proto.http.log_exporter.OTLPLogExporter"
    if failure == "exporter":
        monkeypatch.setattr(exporter, fail)
    else:
        monkeypatch.setattr(exporter, lambda **kwargs: object())
        monkeypatch.setattr("opentelemetry.sdk.logs.export.BatchLogRecordProcessor", lambda _: fail())
    with pytest.raises(RuntimeError) as error:
        build_otel_log_handler(resource=None, level=logging.INFO, endpoint="http://localhost:4318/v1/logs", headers=None)
    assert error.value is problem
    assert len(stopped) == 1


def test_log_bridge_exports_active_exception() -> None:
    from ara.telemetry.log_bridge import build_otel_log_handler

    exporter = InMemoryLogRecordExporter()
    provider, handler = build_otel_log_handler(
        resource=None, level=logging.INFO, endpoint="", headers=None,
        log_record_processor=SimpleLogRecordProcessor(exporter),
    )
    try:
        try:
            raise ValueError("example exception")
        except ValueError:
            handler.emit(logging.LogRecord("ara.test", logging.ERROR, "", 0, "Failed", (), sys.exc_info()))
        handler.emit(logging.LogRecord("ara.test", logging.INFO, "", 0, "Idle", (), (None, None, None)))
        active, inactive = [entry.log_record for entry in exporter.get_finished_logs()]
        assert active.attributes["exception.type"] == "ValueError"
        assert active.attributes["exception.message"] == "example exception"
        assert "exception.type" not in inactive.attributes
    finally:
        handler.close()
        provider.shutdown()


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


def test_laminar_settings_and_worker_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    local = TelemetrySettings(enabled=True, endpoint="", api_key=None)
    assert local.resolved_endpoint == "http://127.0.0.1:8001"
    assert local.resolved_viewer_url == local.resolved_endpoint

    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "laminar-test-key")
    settings = TelemetrySettings(endpoint=None, enabled=None, headers=None, viewer_url=None)
    assert settings.resolved_enabled
    assert settings.resolved_endpoint == "https://api.lmnr.ai"
    assert settings.resolved_traces_endpoint == "https://api.lmnr.ai/v1/traces"
    assert settings.resolved_logs_endpoint == "https://api.lmnr.ai/v1/logs"
    assert settings.resolved_metrics_endpoint == "https://api.lmnr.ai/v1/metrics"
    assert settings.resolved_viewer_url == "https://laminar.sh"
    assert settings.resolved_headers == {"Authorization": "Bearer laminar-test-key"}
    assert "laminar-test-key" not in settings.model_dump_json()
    assert settings.worker_env(log_file=Path("worker.jsonl"))["ARA_OTEL_API_KEY"] == "laminar-test-key"

    monkeypatch.setenv("LMNR_BASE_URL", "http://127.0.0.1:8001/v1/traces/")
    monkeypatch.setenv("ARA_OTEL_API_KEY", "ara-key")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "authorization=Bearer%20explicit,x-tenant=example")
    settings = TelemetrySettings(enabled=False, viewer_url="http://127.0.0.1:5667/")
    assert not settings.resolved_enabled
    assert settings.resolved_api_base_url == "http://127.0.0.1:8001"
    assert settings.resolved_viewer_url == "http://127.0.0.1:5667"
    assert settings.api_key.get_secret_value() == "ara-key"
    assert settings.resolved_headers == {"authorization": "Bearer explicit", "x-tenant": "example"}
    assert settings.worker_env(log_file=Path("worker.jsonl"))["ARA_OTEL_API_KEY"] == ""


@pytest.mark.anyio
@pytest.mark.parametrize("sql", [
    "", "DROP TABLE spans", "SELECT 1; SELECT 2", "WITH x AS (SELECT 1) DELETE FROM spans",
    "SELECT 1 INTO OUTFILE 'result.txt'",
])
async def test_laminar_sql_rejects_non_select_before_sending(sql: str) -> None:
    def request(_request: httpx2.Request) -> httpx2.Response:
        pytest.fail("Invalid SQL reached the transport")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        with pytest.raises(ValueError, match="single read-only SELECT"):
            await query_laminar_sql(sql, base_url="http://laminar.local", api_key="test", client=client)


@pytest.mark.anyio
@pytest.mark.parametrize("uses_query_field", [False, True])
async def test_laminar_sql_queries_read_only_rows(uses_query_field: bool) -> None:
    sql = "WITH sample AS (SELECT 'a;b' AS name) SELECT * FROM sample;"
    payloads = []

    def request(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == "http://laminar.local/v1/sql/query"
        assert request.method == "POST" and request.headers["Authorization"] == "Bearer test"
        body = json.loads(request.content)
        payloads.append(body)
        if uses_query_field and "sql" in body:
            return httpx2.Response(400, text="Json deserialize error: missing field `query`")
        return httpx2.Response(200, json={"data": [{"name": "a;b"}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        rows = await query_laminar_sql(sql, base_url="http://laminar.local/", api_key="test", client=client)
    assert rows == [{"name": "a;b"}]
    assert payloads == ([{"sql": sql}, {"query": sql}] if uses_query_field else [{"sql": sql}])


def test_perf_cli_sql_and_existing_local_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "test")
    monkeypatch.setenv("ARA_OTEL_ENDPOINT", "http://laminar.local/v1/traces")

    async def query(sql: str, *, base_url: str, api_key: str) -> list[dict[str, int]]:
        assert (sql, base_url, api_key) == ("SELECT 1 AS count", "http://laminar.local", "test")
        return [{"count": 1}]

    monkeypatch.setattr("ara.telemetry.laminar_sql.query_laminar_sql", query)
    runner = CliRunner()
    help_result = runner.invoke(cli_app, ["perf", "--help"])
    assert help_result.exit_code == 0 and "--sql" in help_result.output
    result = runner.invoke(cli_app, ["perf", "--sql", "SELECT 1 AS count", "--json"])
    assert result.exit_code == 0 and json.loads(result.output) == [{"count": 1}]
    local = runner.invoke(cli_app, ["perf", "--since", "24h", "--json"])
    assert local.exit_code == 0 and json.loads(local.output)["source"] == "jsonl"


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
    """When `include_content=True`, root spans carry sanitized Laminar input and output."""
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
        assert cli_span.resource.attributes["ara.project"] == "ara"
        assert attrs.get("session.id") == runtime.thread_id
        assert attrs["gen_ai.conversation.id"] == runtime.thread_id
        assert json.loads(attrs["lmnr.span.input"]) == "Check status please"
        assert json.loads(attrs["lmnr.span.output"]).startswith("All good,")
        assert "supersecret999" not in attrs["lmnr.span.output"]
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
