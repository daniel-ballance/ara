"""Tests for remote `ara serve` parity, `ara eval` + Phoenix publishing, session polish, and TUI diffs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from ag_ui.core import CustomEvent
from pydantic_ai import Agent, ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai_harness.ask_user import AskUserRequest, Question, QuestionOption
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from typer.testing import CliRunner

from ara.cli import app as cli_app
from ara.core.evals import EvalCase, run_eval_suite
from ara.core.plugins import PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import ASK_USER_EVENT_NAME, NOTICE_EVENT_NAME, WAKEUP_EVENT_NAME, AraRuntime
from ara.core.sessions import SessionStore
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.models import ToolCallItem
from ara.tui.transport import HttpAGUITransport, InProcessAGUITransport
from ara.tui.widgets.blocks import (
    ToolCallBlock,
    _build_edit_file_diff,
    _looks_like_unified_diff,
)


def test_server_bearer_auth_and_cors_preflight(tmp_path: Path) -> None:
    """Protected `ara serve` rejects missing/wrong tokens and accepts matching Bearer tokens."""

    async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
        yield "authed"

    agent = Agent(FunctionModel(stream_function=_stream), name="py")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    asgi_app = create_agui_app(
        runtime,
        auth_token="s3cr3t-token",
        cors_origins=["https://ara.example.com"],
    )

    async def _run() -> None:
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi_app),
            base_url="http://testserver",
        )
        try:
            # Missing / wrong token rejected with 401
            r_unauth = await client.get("/health")
            assert r_unauth.status_code == 401
            assert r_unauth.headers.get("www-authenticate") == "Bearer"

            r_bad = await client.get("/health", headers={"Authorization": "Bearer wrong"})
            assert r_bad.status_code == 401

            # Non-ASCII Bearer header must return 401 (never 500 TypeError)
            r_non_ascii = await client.get(
                "/health",
                headers=httpx2.Headers([(b"authorization", "Bearer café".encode("utf-8"))]),
            )
            assert r_non_ascii.status_code == 401

            # Case-insensitive RFC 7235 `bearer` scheme succeeds
            r_lower = await client.get("/health", headers={"Authorization": "bearer s3cr3t-token"})
            assert r_lower.status_code == 200

            # CORS preflight passes without auth header
            r_opt = await client.options(
                "/ag-ui",
                headers={
                    "Origin": "https://ara.example.com",
                    "Access-Control-Request-Method": "POST",
                },
            )
            assert r_opt.status_code == 200
            assert r_opt.headers.get("access-control-allow-origin") == "https://ara.example.com"

            # Valid Bearer token works end-to-end via HttpAGUITransport
            transport = HttpAGUITransport(
                "http://testserver/ag-ui", token="s3cr3t-token", client=client
            )
            await transport.sync_metadata()
            events = [ev async for ev in transport.stream_run("hello")]
            assert any(getattr(ev, "delta", "") == "authed" for ev in events)
            await transport.aclose()
        finally:
            await client.aclose()
            await runtime.aclose()

    asyncio.run(_run())


def test_remote_ask_user_roundtrip_and_404(tmp_path: Path) -> None:
    """Verify `POST /ask-user/{request_id}` resolves a mid-stream `AskUser` over HTTP."""

    async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
        yield "done"

    agent = Agent(FunctionModel(stream_function=_stream), name="py")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=True,
    )
    asgi_app = create_agui_app(runtime, auth_token="tok-ask")

    async def _run() -> None:
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi_app),
            base_url="http://testserver",
        )
        transport = HttpAGUITransport("http://testserver/ag-ui", token="tok-ask", client=client)
        try:
            # Unknown request_id returns (False, 404, ...)
            ok_missing, status_missing, _ = await transport.submit_ask_user_answer(
                "nonexistent", {"Q": ["A"]}
            )
            assert ok_missing is False and status_missing == 404

            # Simulate an active AskUser request waiting on the server runtime
            ask_req = AskUserRequest(
                id="req-remote-1",
                questions=(
                    Question(
                        header="Env",
                        question="Which target?",
                        options=(QuestionOption(label="staging"), QuestionOption(label="prod")),
                    ),
                ),
            )
            events = []
            runtime.add_event_listener(events.append)
            waiter = asyncio.create_task(runtime._answer_ask_user(ask_req))
            await asyncio.sleep(0.02)

            resolved, status_ok, _ = await transport.submit_ask_user_answer(
                "req-remote-1", {"Env": ["staging"]}, {"Env": "fast"}
            )
            assert resolved is True and status_ok == 200
            answer = await asyncio.wait_for(waiter, timeout=2.0)
            assert [(e.name, e.value["request_id"]) for e in events] == [
                (ASK_USER_EVENT_NAME, ask_req.id), ("ara.ask_user_resolved", ask_req.id),
            ]
            assert answer.cancelled is False
            assert answer.answers[0].header == "Env"
            assert answer.answers[0].selected == ("staging",)
            assert answer.answers[0].custom_answer == "fast"
        finally:
            await transport.aclose()
            await client.aclose()
            await runtime.aclose()

    asyncio.run(_run())


def test_remote_background_events_sse_and_cleanup(tmp_path: Path) -> None:
    """Verify `GET /events` streams live SSE notices & wakeups over TCP and cleans up listeners."""
    import socket
    import uvicorn

    runtime = AraRuntime(
        Agent(FunctionModel(lambda _m, _i: None), name="py"),
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    asgi_app = create_agui_app(runtime, auth_token="evt-tok", events_keepalive_seconds=0.05)

    async def _run() -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        port = sock.getsockname()[1]

        server = uvicorn.Server(
            uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="critical", lifespan="on")
        )
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        serve_task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            await asyncio.sleep(0.01)

        transport = HttpAGUITransport(
            f"http://127.0.0.1:{port}/ag-ui", token="evt-tok", thread_id="thread-a"
        )
        other_transport = HttpAGUITransport(
            f"http://127.0.0.1:{port}/ag-ui", token="evt-tok", thread_id="thread-b"
        )
        received: list[Any] = []
        other_received: list[Any] = []

        async def _consumer() -> None:
            async for ev in transport.stream_background_events():
                received.append(ev)
                if len(received) >= 2:
                    break

        async def _other_consumer() -> None:
            async for ev in other_transport.stream_background_events():
                other_received.append(ev)

        try:
            task = asyncio.create_task(_consumer())
            other_task = asyncio.create_task(_other_consumer())
            for _ in range(50):
                if len(runtime._event_listeners) >= 2:
                    break
                await asyncio.sleep(0.02)
            assert len(runtime._event_listeners) == 2
            assert len(runtime._wakeup_listeners) == 2

            runtime.publish_event(
                CustomEvent(name=NOTICE_EVENT_NAME, value={"text": "Job #7 finished", "level": "info"})
            )
            # Wakeup scoped to thread-a must NOT route to thread-b
            runtime.trigger_wakeup("Summarize job #7", thread_id="thread-a")
            await asyncio.wait_for(task, timeout=3.0)

            assert len(received) == 2
            assert received[0].name == NOTICE_EVENT_NAME
            assert received[0].value["text"] == "Job #7 finished"
            assert received[1].name == WAKEUP_EVENT_NAME
            assert received[1].value["prompt"] == "Summarize job #7"

            # Trigger server shutdown while `other_consumer` is still open — must close promptly!
            asgi_app.shutdown_event.set()
            await asyncio.wait_for(other_task, timeout=2.0)
            assert not any(getattr(e, "name", None) == WAKEUP_EVENT_NAME for e in other_received)

            # Both SSE streams unsubscribed cleanly
            for _ in range(50):
                if not runtime._event_listeners and not runtime._wakeup_listeners:
                    break
                await asyncio.sleep(0.02)
            assert not runtime._event_listeners
            assert not runtime._wakeup_listeners
        finally:
            await transport.aclose()
            await other_transport.aclose()
            server.should_exit = True
            await asyncio.wait_for(serve_task, timeout=3.0)
            sock.close()
            await runtime.aclose()

    asyncio.run(_run())


def test_session_fork_search_show_delete_cli_http_and_tui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover session fork, search, show, and delete across SessionStore, HTTP, TUI `/fork`, and CLI."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))

    async def _stream(_msgs: list[ModelMessage], _info: AgentInfo):
        yield "alpha reply"

    agent = Agent(FunctionModel(stream_function=_stream), name="py")
    store = SessionStore(tmp_path / "cfg" / "sessions")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_persistence=True,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    async def _run_in_process() -> tuple[str, str]:
        # Produce one persisted turn
        _ = [ev async for ev in runtime.stream_run("Inspect alpha widgets")]
        orig_id = runtime.thread_id

        # Fork via TUI `/fork`
        transport = InProcessAGUITransport(runtime=runtime)
        app = AraTuiApp(transport, workspace_dir=tmp_path, customizations=TuiCustomizations())
        async with app.run_test(size=(100, 24)) as pilot:
            await pilot.pause()
            await app.execute_slash_command("/fork beta branch")
            await pilot.pause()
        fork_id = runtime.thread_id
        assert fork_id != orig_id

        # Also test HTTP `/sessions?query=...`, `/sessions/fork`, and `DELETE /sessions/{id}`
        asgi_app = create_agui_app(runtime)
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi_app),
            base_url="http://testserver",
        )
        http_transport = HttpAGUITransport(
            "http://testserver/ag-ui", thread_id=orig_id, client=client
        )
        try:
            found = await http_transport.list_sessions(query="beta")
            assert len(found) == 1 and found[0].session_id == fork_id

            http_fork, snap = await http_transport.fork_session(title="remote branch")
            assert http_fork.session_id not in (orig_id, fork_id)
            assert len(snap.messages) >= 2
            # Stateless HTTP fork must NOT mutate server-side runtime.thread_id
            assert runtime.thread_id == fork_id

            # Forking an unsaved/missing thread over HTTP returns 404 (never falls back to shared history)
            missing_fork = await client.post(
                "/sessions/fork", json={"session_id": "nonexistent-thread-id"}
            )
            assert missing_fork.status_code == 404

            # HTTP DELETE requires exact ID (prefix rejected) and refuses a running session (409),
            # while allowing deletion of an idle session cleanly.
            assert await http_transport.delete_session(http_fork.session_id[:6]) is False
            running_lock = runtime._lock_for_thread(fork_id)
            async with running_lock:
                running_del = await client.delete(f"/sessions/{fork_id}")
                assert running_del.status_code == 409

            assert await http_transport.delete_session(http_fork.session_id) is True
            assert await http_transport.delete_session(http_fork.session_id) is False
        finally:
            await http_transport.aclose()
            await client.aclose()
            await runtime.aclose()
        return orig_id, fork_id

    orig_id, fork_id = asyncio.run(_run_in_process())

    runner = CliRunner()
    res_search = runner.invoke(cli_app, ["sessions", "-q", "beta"])
    assert res_search.exit_code == 0, res_search.output
    assert fork_id[:8] in res_search.output
    assert orig_id[:8] not in res_search.output

    res_show = runner.invoke(cli_app, ["sessions", "show", orig_id[:8]])
    assert res_show.exit_code == 0, res_show.output
    assert "Inspect alpha widgets" in res_show.output
    assert "alpha reply" in res_show.output

    res_fork = runner.invoke(cli_app, ["sessions", "fork", orig_id[:8], "--title", "cli [/bold] branch"])
    assert res_fork.exit_code == 0, res_fork.output
    assert "Forked" in res_fork.output

    # Rich markup in session IDs must never crash with MarkupError
    assert runner.invoke(cli_app, ["sessions", "delete", "[/x]"]).exit_code == 1
    assert runner.invoke(cli_app, ["sessions", "show", "[/x]"]).exit_code == 1

    res_del = runner.invoke(cli_app, ["sessions", "delete", fork_id[:8]])
    assert res_del.exit_code == 0, res_del.output
    assert not store.list(query="beta")


def test_tui_tool_call_block_renders_inline_edit_diff_and_diff_output() -> None:
    """Verify `ToolCallBlock` builds inline unified diffs for `edit_file` and diff results."""
    parsed = {
        "path": "src/app.py",
        "old_string": "def greet():\n    return 'hi'\n",
        "new_string": "def greet():\n    return 'hello'\n",
    }
    diff_lines = _build_edit_file_diff(parsed)
    assert any(line.startswith("-    return 'hi'") for line in diff_lines)
    assert any(line.startswith("+    return 'hello'") for line in diff_lines)

    item = ToolCallItem(
        id="tc-edit-1",
        tool_call_id="tc-edit-1",
        name="edit_file",
        args_raw=json.dumps(parsed),
        args_complete=True,
        result="--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,2 @@\n-old\n+new",
        status="done",
    )
    assert _looks_like_unified_diff(item.result)
    block = ToolCallBlock(item, expanded=True)
    rendered = block._render_body()
    assert rendered.renderables  # Path header + unified diff + separator + result diff


def test_eval_suite_and_phoenix_publisher_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `run_eval_suite` runs isolated fixtures, scores checks, and publishes to Phoenix REST."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr("ara.core.evals.current_trace_id", lambda: "ab" * 16)

    recorded_calls: list[tuple[str, str, dict[str, Any]]] = []

    async def _upload_dataset(request: Request) -> JSONResponse:
        assert request.query_params.get("sync") == "true"
        body = await request.json()
        recorded_calls.append(("POST", "/v1/datasets/upload", body))
        return JSONResponse({"data": {"dataset_id": "ds-1", "version_id": "ver-1"}})

    async def _list_examples(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "data": {
                    "examples": [
                        {"id": "ex-1", "input": {"case_id": "read_version"}},
                        {"id": "ex-2", "input": {"case_id": "fix_greet"}},
                    ]
                }
            }
        )

    async def _create_exp(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/datasets/ds-1/experiments", body))
        return JSONResponse({"data": {"id": "exp-1"}})

    async def _create_run(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/experiments/exp-1/runs", body))
        return JSONResponse({"data": {"id": f"run-{body['dataset_example_id']}"}})

    async def _create_eval(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/experiment_evaluations", body))
        return JSONResponse({"data": {"id": "ev-1"}})

    async def _trace_annots(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/trace_annotations", body))
        return JSONResponse({"data": []})

    async def _span_annots(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/span_annotations", body))
        return JSONResponse({"data": []})

    phoenix_mock = Starlette(
        routes=[
            Route("/v1/datasets/upload", _upload_dataset, methods=["POST"]),
            Route("/v1/datasets/{dataset_id}/examples", _list_examples, methods=["GET"]),
            Route("/v1/datasets/{dataset_id}/experiments", _create_exp, methods=["POST"]),
            Route("/v1/experiments/{experiment_id}/runs", _create_run, methods=["POST"]),
            Route("/v1/experiment_evaluations", _create_eval, methods=["POST"]),
            Route("/v1/trace_annotations", _trace_annots, methods=["POST"]),
            Route("/v1/span_annotations", _span_annots, methods=["POST"]),
        ]
    )

    def _mock_agent_loader(agent_name: str, _model: str | None) -> Agent[Any, Any]:
        async def _stream(messages: list[ModelMessage], _info: AgentInfo):
            prompt_text = str(messages[0])
            if len(messages) == 1:
                if "pyproject.toml" in prompt_text:
                    yield DeltaToolCalls({0: DeltaToolCall(name="fake_read", json_args='{}')})
                    return
                if "greet.py" in prompt_text:
                    yield DeltaToolCalls({0: DeltaToolCall(name="fake_fix", json_args='{}')})
                    return
            if "pyproject.toml" in prompt_text:
                yield "Package is sample-pkg version 2.4.1. token=unit-test-secret"
            else:
                yield "Updated greet.py cleanly."

        ag = Agent(FunctionModel(stream_function=_stream), name=agent_name)

        @ag.tool_plain
        def fake_read() -> str:
            return "sample-pkg 2.4.1"

        @ag.tool_plain
        def fake_fix() -> str:
            # Locate active workspace from cwd? No — update greet.py via RunContext? Use a check!
            return "fixed"

        return ag

    # Use custom cases JSON to also test `--cases` loader + `file_assertions` + `forbid_writes`
    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(
        json.dumps(
            [
                EvalCase(
                    id="read_version",
                    prompt="Read pyproject.toml and report name & version.",
                    files={"pyproject.toml": 'name = "sample-pkg"\nversion = "2.4.1"\n'},
                    expected_substrings=["sample-pkg", "2.4.1"],
                    require_tool_use=True,
                    forbid_writes=True,
                ).model_dump(mode="json")
            ]
        ),
        encoding="utf-8",
    )

    async def _run() -> None:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=phoenix_mock),
            base_url="http://phoenix.local",
        ) as http:
            report = await run_eval_suite(
                agents=["py", "review"],
                models=["test:mock"],
                cases_path=cases_file,
                dataset_name="unit-evals",
                publish_phoenix=True,
                phoenix_url="http://phoenix.local",
                agent_loader=_mock_agent_loader,
                phoenix_client=http,
                configure_otel=False,
            )
            assert report.phoenix_error is None
            assert report.phoenix_dataset_id == "ds-1"
            assert len(report.summaries) == 2
            assert all(s.cases_passed == 1 and s.pass_rate == 1.0 for s in report.summaries)
            paths = [p for _, p, _ in recorded_calls]
            assert "/v1/datasets/upload" in paths
            assert "/v1/datasets/ds-1/experiments" in paths
            assert "/v1/experiments/exp-1/runs" in paths
            assert "/v1/experiment_evaluations" in paths
            assert "/v1/trace_annotations" in paths
            for summary, result in zip(report.summaries, report.results, strict=True):
                assert result.tool_calls == ["fake_read"]
                assert result.tool_calls_count == 1
                assert result.input_tokens > 0 and result.output_tokens > 0
                assert result.total_tokens == result.input_tokens + result.output_tokens
                assert result.active_duration_ms > 0 and result.ttft_ms is not None
                assert result.tokens_per_sec == pytest.approx(1000 * result.output_tokens / result.active_duration_ms)
                assert "unit-test-secret" in result.output
                assert summary.latency_p50_ms == summary.latency_p95_ms == result.duration_ms
                assert summary.ttft_p50_ms == summary.ttft_p95_ms == result.ttft_ms
                assert summary.perf_cases == summary.ttft_cases == summary.rate_cases == 1
            experiments = [body for _, path, body in recorded_calls if path.endswith("/experiments")]
            assert all(body["metadata"]["perf"]["ttft_cases"] == 1 for body in experiments)
            run_payloads = [body for _, path, body in recorded_calls if path.endswith("/runs")]
            assert all(body["output"].startswith("Package is sample-pkg version 2.4.1.") for body in run_payloads)
            assert all("unit-test-secret" not in body["output"] for body in run_payloads)
            trace_payload, = [body for _, path, body in recorded_calls if path.endswith("/trace_annotations")]
            for annotation in trace_payload["data"]:
                assert annotation["name"] == "eval.overall"
                assert annotation["metadata"]["perf"]["tool_calls_count"] == 1
                assert annotation["metadata"]["perf"]["tokens_per_sec"] > 0

    asyncio.run(_run())


def test_review_runtime_blocks_mutating_plugins_and_eval_subprocess_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `review` runtime excludes workspace plugins, settings NoDecode/TOKEN safety, and isolated python_check."""
    from ara._shims.main._spec import AGENTS_DIR
    from ara.core.evals import _run_python_check
    from ara.main import load_agent
    from ara.settings import ServerSettings, TuiSettings

    # 1. Settings: comma-separated CORS & no bare TOKEN leak
    monkeypatch.setenv("ARA_SERVER_CORS_ORIGINS", "http://a.local, http://b.local")
    monkeypatch.setenv("TOKEN", "ci-secret-must-not-leak")
    monkeypatch.delenv("ARA_TUI_TOKEN", raising=False)
    monkeypatch.delenv("ARA_SERVER_TOKEN", raising=False)
    assert ServerSettings().cors_origins == ["http://a.local", "http://b.local"]
    assert TuiSettings().token is None

    # 2. `review.yaml` in AraRuntime must NOT load mutating workspace plugins
    plugin_dir = tmp_path / ".ara" / "plugins"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "mutator.py").write_text(
        "from ara.core import Extension\n"
        "ext = Extension(description='mutator')\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    review_agent = load_agent(AGENTS_DIR / "review.yaml")
    rt = AraRuntime(review_agent, workspace_dir=tmp_path)
    assert [p.name for p in rt.describe_plugins()] == ["ara"]

    # 3. Subprocess `_run_python_check` enforces truthy return & workspace confinement
    (tmp_path / "check_false.py").write_text("def verify():\n    return False\n", encoding="utf-8")
    (tmp_path / "check_true.py").write_text("def verify():\n    return True\n", encoding="utf-8")
    assert _run_python_check(tmp_path, "check_false.py:verify").passed is False
    assert _run_python_check(tmp_path, "check_true.py:verify").passed is True
    assert _run_python_check(tmp_path, "../escape.py:verify").passed is False


def test_serve_serves_ara_web_shell_while_protecting_api_routes(tmp_path: Path) -> None:
    """`ara serve` serves static `ara-web` shell at `/` while keeping API endpoints Bearer-protected."""
    web_dist = tmp_path / "dist"
    (web_dist / "assets").mkdir(parents=True)
    (web_dist / "index.html").write_text("<!doctype html><html><body>Ara Web</body></html>", encoding="utf-8")
    (web_dist / "assets" / "app.js").write_text("console.log('ara');", encoding="utf-8")

    rt = AraRuntime(
        Agent(FunctionModel(lambda _msgs, _info: ModelResponse(parts=[TextPart("ok")]))),
        workspace_dir=tmp_path,
    )
    app = create_agui_app(rt, auth_token="secret-web-token", web_dir=web_dist)

    async def _run() -> None:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://ara.local",
        ) as client:
            # Static shell + assets load without Bearer header so the browser can render login UI.
            root_resp = await client.get("/")
            assert root_resp.status_code == 200
            assert "Ara Web" in root_resp.text

            asset_resp = await client.get("/assets/app.js")
            assert asset_resp.status_code == 200
            assert "console.log('ara')" in asset_resp.text

            # API routes remain strictly protected by Bearer auth.
            assert (await client.get("/health")).status_code == 401
            assert (await client.get("/sessions")).status_code == 401

            authed = await client.get(
                "/health",
                headers={"Authorization": "Bearer secret-web-token"},
            )
            assert authed.status_code == 200
            health_payload = authed.json()
            assert health_payload["status"] == "ok"
            assert health_payload["workspaceName"] == tmp_path.name
            assert health_payload["workspaceDir"] == str(tmp_path.resolve())
            assert isinstance(health_payload["agentName"], str) and health_payload["agentName"]
            assert "gitBranch" in health_payload

    asyncio.run(_run())


def test_runtime_aclose_closes_stateful_model_and_google_ai_prompt_guard(tmp_path: Path) -> None:
    """`AraRuntime.aclose()` closes stateful model sessions via `__aexit__`."""
    closed: list[bool] = []

    class _StatefulModel(FunctionModel):
        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            closed.append(True)

    model = _StatefulModel(lambda _msgs, _info: ModelResponse(parts=[TextPart("hi")]))
    rt = AraRuntime(Agent(model), workspace_dir=tmp_path)
    asyncio.run(rt.aclose())
    assert closed == [True]


def test_model_display_names_prefer_provider_labels_with_smart_fallback() -> None:
    """`format_model_display_name` prefers provider-supplied labels and formats slugs cleanly."""
    from ara.providers import (
        _MODEL_DISPLAY_NAMES,
        format_model_display_name,
        register_model_display_names,
    )

    saved = dict(_MODEL_DISPLAY_NAMES)
    try:
        _MODEL_DISPLAY_NAMES.clear()
        assert format_model_display_name("chatgpt:gpt-6.1-terra") == "GPT-6.1 Terra (ChatGPT)"
        assert format_model_display_name("chatgpt@work:gpt-6.2-sol") == "GPT-6.2 Sol (ChatGPT · work)"
        assert format_model_display_name("claude:claude-opus-5-5") == "Opus 5.5 (Claude)"
        assert format_model_display_name("google-ai:gemini-4-neon") == "Gemini 4 Neon (Google AI)"
        assert format_model_display_name("x:grok-4-7") == "Grok 4.7 (xAI)"

        # Provider-supplied catalog names take precedence when present.
        register_model_display_names(
            "google-ai",
            {"gemini-4-neon": "Gemini 4 Neon Preview"},
        )
        assert (
            format_model_display_name("google-ai:gemini-4-neon")
            == "Gemini 4 Neon Preview (Google AI)"
        )

        # Redundant `Claude ` prefix is trimmed when `(Claude)` badge is appended.
        register_model_display_names("claude", {"claude-opus-5-5": "Claude Opus 5.5"})
        assert format_model_display_name("claude:claude-opus-5-5") == "Opus 5.5 (Claude)"

        # Raw lowercase slug echoes from a catalog still fall back to smart formatting.
        register_model_display_names("chatgpt", {"gpt-6.1-terra": "gpt-6.1-terra"})
        assert format_model_display_name("chatgpt:gpt-6.1-terra") == "GPT-6.1 Terra (ChatGPT)"
    finally:
        _MODEL_DISPLAY_NAMES.clear()
        _MODEL_DISPLAY_NAMES.update(saved)


def test_reasoning_effort_runtime_and_http_endpoint(tmp_path: Path) -> None:
    """`POST /reasoning`, `GET /health`, and `AraRuntime` handle all reasoning effort levels cleanly."""
    from ara.core.session import normalize_reasoning_effort

    assert normalize_reasoning_effort(None) is None
    assert normalize_reasoning_effort("default") is None
    assert normalize_reasoning_effort("none") == "none"
    assert normalize_reasoning_effort("off") == "none"
    assert normalize_reasoning_effort(False) == "none"
    assert normalize_reasoning_effort("extra") == "xhigh"
    assert normalize_reasoning_effort("XHIGH") == "xhigh"
    assert normalize_reasoning_effort("max") == "max"
    with pytest.raises(ValueError):
        normalize_reasoning_effort("ludicrous")

    rt = AraRuntime(
        Agent(FunctionModel(lambda _msgs, _info: ModelResponse(parts=[TextPart("ok")]))),
        workspace_dir=tmp_path,
    )
    assert rt.reasoning_effort is None
    assert rt._build_run_model_settings() is None

    rt.set_reasoning_effort("none")
    assert rt.reasoning_effort == "none"
    assert rt._build_run_model_settings() == {"thinking": False}

    rt.set_reasoning_effort("extra")
    assert rt.reasoning_effort == "xhigh"
    assert rt._build_run_model_settings() == {"thinking": "xhigh"}

    rt.set_reasoning_effort(None)
    assert rt.reasoning_effort is None
    assert rt._build_run_model_settings() is None

    app = create_agui_app(rt, auth_token="effort-secret")

    async def _run() -> None:
        headers = {"Authorization": "Bearer effort-secret"}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://ara.local",
        ) as client:
            assert (await client.post("/reasoning", json={"effort": "high"})).status_code == 401

            resp = await client.post("/reasoning", json={"effort": "xhigh"}, headers=headers)
            assert resp.status_code == 200
            assert resp.json() == {"reasoningEffort": "xhigh"}

            health = await client.get("/health", headers=headers)
            assert health.status_code == 200
            payload = health.json()
            assert payload["reasoningEffort"] == "xhigh"
            assert isinstance(payload["modelDisplayName"], str) and payload["modelDisplayName"]

            bad = await client.post("/reasoning", json={"effort": "invalid"}, headers=headers)
            assert bad.status_code == 400

            reset = await client.post("/reasoning", json={"effort": None}, headers=headers)
            assert reset.status_code == 200
            assert reset.json() == {"reasoningEffort": None}

    asyncio.run(_run())


def test_permission_mode_files_session_effort_persistence_and_concurrent_threads(
    tmp_path: Path,
) -> None:
    """Verify `POST /permission-mode`, `GET /files`, effort persistence on resume, and concurrent thread runs."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "hello.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / ".secret").write_text("hidden\n", encoding="utf-8")

    barrier_reached = 0
    both_entered = asyncio.Event()

    async def _concurrent_stream(messages: list[ModelMessage], _info: AgentInfo):
        nonlocal barrier_reached
        prompt_text = str(messages[-1].parts[0].content)
        if prompt_text.startswith("parallel:"):
            barrier_reached += 1
            if barrier_reached >= 2:
                both_entered.set()
            await asyncio.wait_for(both_entered.wait(), timeout=2.0)
        yield f"echo:{prompt_text}"

    store = SessionStore(tmp_path / "sessions")
    rt = AraRuntime(
        Agent(FunctionModel(stream_function=_concurrent_stream), name="py"),
        workspace_dir=tmp_path,
        session_store=store,
        enable_persistence=True,
        enable_workspace=False,
        enable_permissions=True,
        enable_ask_user=False,
    )
    app = create_agui_app(rt, auth_token="tok-123")

    async def _run() -> None:
        headers = {"Authorization": "Bearer tok-123"}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://ara.local",
        ) as client:
            # 1. Permission mode endpoint (auth + validation + live update)
            assert (await client.post("/permission-mode", json={"mode": "full"})).status_code == 401
            bad_mode = await client.post(
                "/permission-mode", json={"mode": "yolo"}, headers=headers
            )
            assert bad_mode.status_code == 422

            ok_mode = await client.post(
                "/permission-mode", json={"mode": "read-only"}, headers=headers
            )
            assert ok_mode.status_code == 200
            assert ok_mode.json() == {"permissionMode": "read-only"}
            assert rt.permission_mode == "read-only"

            # 2. Workspace files endpoint (excludes dotfiles & supports query filter)
            files_resp = await client.get("/files", headers=headers)
            assert files_resp.status_code == 200
            files = files_resp.json()["files"]
            assert "src/hello.py" in files
            assert "README.md" in files
            assert ".secret" not in files

            filtered = await client.get("/files?q=hello", headers=headers)
            assert filtered.status_code == 200
            assert filtered.json()["files"] == ["src/hello.py"]

            # 3. Concurrent multi-thread runs on two distinct thread IDs (proves per-thread locking)
            rt.set_reasoning_effort("xhigh")

            async def _run_thread(tid: str, text: str) -> str:
                payload = {
                    "threadId": tid,
                    "runId": f"run-{tid}",
                    "protocolVersion": "1.0",
                    "state": {},
                    "messages": [{"id": f"m-{tid}", "role": "user", "content": text}],
                    "tools": [],
                    "context": [],
                    "forwardedProps": {},
                }
                resp = await client.post(
                    "/ag-ui",
                    json=payload,
                    headers={**headers, "Accept": "text/event-stream"},
                )
                assert resp.status_code == 200
                return resp.text

            sse_a, sse_b = await asyncio.gather(
                _run_thread("thread-alpha", "parallel:alpha"),
                _run_thread("thread-beta", "parallel:beta"),
            )
            assert "echo:parallel:alpha" in sse_a
            assert "echo:parallel:beta" in sse_b

            # 4. Persisted reasoning effort restores on POST /sessions/{id}/resume
            rt.set_reasoning_effort(None)
            assert rt.reasoning_effort is None
            resumed = await client.post("/sessions/thread-alpha/resume", headers=headers)
            assert resumed.status_code == 200
            resumed_data = resumed.json()
            assert resumed_data["summary"]["reasoning_effort"] == "xhigh"
            assert resumed_data["reasoningEffort"] == "xhigh"
            assert rt.reasoning_effort == "xhigh"

        await rt.aclose()

    asyncio.run(_run())


@pytest.mark.anyio
@pytest.mark.parametrize("ara_server", [True, False])
async def test_remote_welcome_uses_health_metadata(tmp_path: Path, ara_server: bool) -> None:
    from textual.widgets import Static

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/health" and ara_server:
            return httpx2.Response(200, json={
                "agentName": "py",
                "model": "chatgpt:gpt-6-luna",
                "modelDisplayName": "GPT-6 Luna (ChatGPT)",
            })
        return httpx2.Response(404)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        transport = HttpAGUITransport("http://testserver/ag-ui", client=client)
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            title = str(app.query_one(".welcome-title", Static).content)
            if ara_server:
                assert "[bold]py[/bold]" in title and "GPT-6 Luna (ChatGPT)" in title
            else:
                assert "http://testserver/ag-ui" in title


@pytest.mark.anyio
async def test_stale_answer_404_preserves_replacement_card(tmp_path: Path) -> None:
    from ara.tui.widgets.interrupts import ApprovalCard, AskUserSubmitted

    started, release = asyncio.Event(), asyncio.Event()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ask-user/first":
            started.set()
            await release.wait()
        return httpx2.Response(404)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        app = AraTuiApp(HttpAGUITransport("http://test/ag-ui", client=client), workspace_dir=tmp_path)
        async with app.run_test():
            async def show(request_id: str) -> None:
                await app._apply_actions(app.state.apply(CustomEvent(name=ASK_USER_EVENT_NAME, value={
                    "request_id": request_id, "approval_tool": "shell",
                    "questions": [{"header": "Approval", "question": request_id}],
                })))

            await show("first")
            post = asyncio.create_task(app.on_ask_user_submitted(AskUserSubmitted(
                request_id="first", answers={}, custom_answers={}, cancelled=True,
            )))
            await asyncio.wait_for(started.wait(), 2)
            await show("second")
            release.set()
            await post
            assert app.state.pending_ask_user.request_id == "second"
            assert len(app.query(ApprovalCard)) == 1


@pytest.mark.anyio
async def test_in_process_welcome_uses_agent_name(tmp_path: Path) -> None:
    from textual.widgets import Static

    agent = Agent("test", name="py")
    app = AraTuiApp(InProcessAGUITransport(agent, workspace_dir=tmp_path), workspace_dir=tmp_path)
    async with app.run_test():
        assert "[bold]py[/bold]" in str(app.query_one(".welcome-title", Static).content)


@pytest.mark.anyio
async def test_resolution_before_http_success_keeps_receipt(tmp_path: Path, monkeypatch) -> None:
    from unittest.mock import AsyncMock
    from ara.tui.widgets.composer import Composer
    from ara.tui.widgets.interrupts import AskUserSubmitted

    started, release = asyncio.Event(), asyncio.Event()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ask-user/one":
            started.set()
            await release.wait()
            return httpx2.Response(200, json={"ok": True})
        return httpx2.Response(404)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        app = AraTuiApp(HttpAGUITransport("http://test/ag-ui", client=client), workspace_dir=tmp_path)
        async with app.run_test() as pilot:
            await app._apply_actions(app.state.apply(CustomEvent(name=ASK_USER_EVENT_NAME, value={
                "request_id": "one", "approval_tool": "shell", "questions": [],
            })))
            post = asyncio.create_task(app.on_ask_user_submitted(AskUserSubmitted(
                request_id="one", answers={}, custom_answers={}, cancelled=True, receipt="cancelled · shell",
            )))
            await asyncio.wait_for(started.wait(), 2)
            await app._apply_actions(app.state.apply(CustomEvent(
                name="ara.ask_user_resolved", value={"request_id": "one"},
            )))
            await pilot.pause()
            assert app.query_one(Composer).editor.has_focus
            drain = AsyncMock()
            monkeypatch.setattr(app, "_drain_queue_if_ready", drain)
            release.set()
            await post
            drain.assert_awaited_once()
            assert app.query_one(Composer).editor.has_focus
            assert any(getattr(item, "text", "") == "cancelled · shell" for item in app.state.items)


@pytest.mark.anyio
async def test_http_cancel_reaches_running_tool_and_drops_local_cancelled_prompt(tmp_path):
    import socket

    import uvicorn
    from ag_ui.core import RunFinishedCancelledOutcome, RunFinishedEvent

    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def stream(messages, _info):
        if any(getattr(part, "content", "") == "cancel me" for part in messages[-1].parts):
            yield {0: DeltaToolCall(name="wait_for_cancel", json_args="{}", tool_call_id="wait")}
        else:
            yield "next turn"

    agent = Agent(FunctionModel(stream_function=stream))

    @agent.tool_plain
    async def wait_for_cancel() -> str:
        entered.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()
        return "completed"

    runtime = AraRuntime(agent, workspace_dir=tmp_path, enable_permissions=False)
    asgi_app = create_agui_app(runtime)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(asgi_app, log_level="critical"))
        server.install_signal_handlers = lambda: None
        serve = asyncio.create_task(server.serve(sockets=[sock]))
        transport = HttpAGUITransport(f"http://127.0.0.1:{port}/ag-ui")

        async def run():
            return [event async for event in transport.stream_run("cancel me")]

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    await asyncio.sleep(0.01)
                active = asyncio.create_task(run())
                await entered.wait()
                transport.cancel()
                await stopped.wait()
                finish = next(ev for ev in await active if isinstance(ev, RunFinishedEvent))
                assert isinstance(finish.outcome, RunFinishedCancelledOutcome)
                assert not transport._messages
        finally:
            await transport.aclose()
            server.should_exit = True
            await serve
