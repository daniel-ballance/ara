"""Tests for HTTP prompt-cache preservation, server-owned runs, replay journal, steering & sessions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ThinkingPart,
    UserPromptPart,
)
from pydantic_ai.models.function import (
    AgentInfo,
    DeltaThinkingCalls,
    DeltaThinkingPart,
    DeltaToolCall,
    DeltaToolCalls,
    FunctionModel,
)

from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore


@pytest.mark.anyio
async def test_http_preserves_native_thinking_and_prefix_across_turns(tmp_path: Path, make_runtime, asgi_client) -> None:
    """HTTP `/ag-ui` turns preserve encrypted ThinkingPart & prefix via manage_message_history='server'."""
    observed_requests: list[list[ModelMessage]] = []

    async def _stream_fn(
        messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | DeltaThinkingCalls]:
        observed_requests.append(list(messages))
        turn_num = len(observed_requests)
        yield {
            0: DeltaThinkingPart(
                content=f"secret thought {turn_num}",
                signature=f"enc_payload_{turn_num}",
            )
        }
        yield f"answer {turn_num}"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream_fn), name="cache-test")
    store = SessionStore(tmp_path / "sessions")
    runtime = make_runtime(tmp_path, agent=agent, sessions=store, enable_a2ui=False)
    app = create_agui_app(runtime, serve_web=False)
    thread_id = "thread-cache-stable-1"

    async with asgi_client(app) as client:
        # Turn 1
        r1 = await client.post(
            "/ag-ui",
            json={
                "threadId": thread_id,
                "runId": "run-1",
                "state": {},
                "messages": [{"id": "u-1", "role": "user", "content": "Hello turn 1"}],
                "tools": [],
                "context": [],
                "forwardedProps": {},
            },
        )
        assert r1.status_code == 200
        assert "answer 1" in r1.text

        # Turn 2: simulate lossy WUI client that only sends text (no ThinkingPart/signature!)
        r2 = await client.post(
            "/ag-ui",
            json={
                "threadId": thread_id,
                "runId": "run-2",
                "state": {},
                "messages": [
                    {"id": "u-1", "role": "user", "content": "Hello turn 1"},
                    {"id": "a-1", "role": "assistant", "content": "answer 1"},
                    {"id": "u-2", "role": "user", "content": "Follow-up turn 2"},
                ],
                "tools": [],
                "context": [],
                "forwardedProps": {},
            },
        )
        assert r2.status_code == 200
        assert "answer 2" in r2.text

    assert len(observed_requests) == 2
    # Turn 2 MUST see the exact canonical ThinkingPart from Turn 1 preserved intact!
    turn2_history = observed_requests[1]
    responses = [m for m in turn2_history if isinstance(m, ModelResponse)]
    assert len(responses) == 1
    thinking_parts = [p for p in responses[0].parts if isinstance(p, ThinkingPart)]
    assert len(thinking_parts) == 1
    assert thinking_parts[0].signature == "enc_payload_1"
    assert thinking_parts[0].content == "secret thought 1"

    await runtime.aclose()


@pytest.mark.anyio
async def test_server_owned_runs_snapshot_queue_and_session_metadata(tmp_path: Path, make_runtime, asgi_client) -> None:
    """`POST /threads/{id}/runs`, replay journal, queue CRUD, PATCH/GET sessions, fork & export."""
    calls: list[str] = []

    async def _stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        last_user = ""
        for m in reversed(messages):
            if isinstance(m, ModelRequest):
                for p in m.parts:
                    if isinstance(p, UserPromptPart) and isinstance(p.content, str):
                        last_user = p.content
                        break
                if last_user:
                    break
        calls.append(last_user)
        yield f"echo: {last_user}"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream_fn), name="detached-test")
    store = SessionStore(tmp_path / "sessions")
    runtime = make_runtime(tmp_path, agent=agent, sessions=store, enable_a2ui=False)
    app = create_agui_app(runtime, serve_web=False)
    thread_id = "thread-detached-1"

    async with asgi_client(app) as client:
        # Enqueue a follow-up BEFORE launching so we test queue CRUD too.
        q_add = await client.post(
            f"/threads/{thread_id}/queue",
            json={"text": "queued draft", "kind": "followUp"},
        )
        assert q_add.status_code == 201
        entry_id = q_add.json()["entry"]["id"]

        q_patch = await client.patch(
            f"/threads/{thread_id}/queue/{entry_id}",
            json={"text": "second prompt", "kind": "followUp"},
        )
        assert q_patch.status_code == 200
        assert q_patch.json()["entry"]["text"] == "second prompt"

        # Start server-owned run — should run turn 1 AND drain queued turn 2 automatically!
        start = await client.post(
            f"/threads/{thread_id}/runs",
            json={"prompt": "first prompt", "messageId": "u-first"},
        )
        assert start.status_code == 202
        assert start.json()["status"] == "running"

        await asyncio.wait_for(runtime.wait_for_detached_runs(thread_id), timeout=5.0)

        assert calls == ["first prompt", "second prompt"]

        # Snapshot should reflect both committed turns & idle status.
        snap = await client.get(f"/threads/{thread_id}/snapshot")
        assert snap.status_code == 200
        snap_data = snap.json()
        assert snap_data["status"] == "idle"
        assert snap_data["lastSeq"] > 0
        assert len(snap_data["snapshot"]["messages"]) == 4

        # Non-mutating GET /sessions/{id} must not change runtime.thread_id
        orig_tid = runtime.thread_id
        get_sess = await client.get(f"/sessions/{thread_id}")
        assert get_sess.status_code == 200
        assert runtime.thread_id == orig_tid

        # PATCH /sessions/{id} updates title, pinned, archived
        patch_sess = await client.patch(
            f"/sessions/{thread_id}",
            json={"title": "Renamed Thread", "pinned": True, "archived": False},
        )
        assert patch_sess.status_code == 200
        assert patch_sess.json()["summary"]["title"] == "Renamed Thread"
        assert patch_sess.json()["summary"]["pinned"] is True

        # List turns & fork at turn 0
        turns_resp = await client.get(f"/threads/{thread_id}/turns")
        assert turns_resp.status_code == 200
        assert len(turns_resp.json()["turns"]) == 2

        fork_resp = await client.post(
            "/sessions/fork",
            json={"session_id": thread_id, "turn_index": 0, "title": "Branch T0"},
        )
        assert fork_resp.status_code == 200
        fork_data = fork_resp.json()
        assert fork_data["summary"]["parent_session_id"] == thread_id
        assert fork_data["summary"]["parent_turn_index"] == 0
        assert len(fork_data["snapshot"]["messages"]) == 2

        # Export HTML & JSONL
        exp_html = await client.get(f"/threads/{thread_id}/export?format=html")
        assert exp_html.status_code == 200
        assert "<!doctype html>" in exp_html.text.lower()
        assert "first prompt" in exp_html.text

        exp_jsonl = await client.get(f"/threads/{thread_id}/export?format=jsonl")
        assert exp_jsonl.status_code == 200
        assert "Renamed Thread" in exp_jsonl.text

    await runtime.aclose()


@pytest.mark.anyio
async def test_mid_run_steering_delivers_via_enqueue(tmp_path: Path, make_runtime) -> None:
    """A `kind='steer'` queued prompt is injected mid-run via `RunContext.enqueue(priority='asap')`."""
    tool_entered = asyncio.Event()
    release_tool = asyncio.Event()
    seen_user_texts: list[str] = []

    async def _stream_fn(
        messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        for m in messages:
            if isinstance(m, ModelRequest):
                for p in m.parts:
                    if (
                        isinstance(p, UserPromptPart)
                        and isinstance(p.content, str)
                        and p.content not in seen_user_texts
                    ):
                        seen_user_texts.append(p.content)
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="slow_step", json_args="{}", tool_call_id="tc-1")}
            return
        yield "steered done"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream_fn), name="steer-test")

    @agent.tool_plain
    async def slow_step() -> str:
        tool_entered.set()
        await asyncio.wait_for(release_tool.wait(), timeout=5.0)
        return "step finished"

    runtime = make_runtime(tmp_path, agent=agent, enable_a2ui=False)
    tid = "thread-steer-1"
    runtime.start_thread_run(tid, prompt="initial task")
    await asyncio.wait_for(tool_entered.wait(), timeout=5.0)

    # Enqueue a steer while tool is executing!
    runtime.enqueue_prompt(tid, "change direction now", kind="steer")
    release_tool.set()

    await asyncio.wait_for(runtime.wait_for_detached_runs(tid), timeout=5.0)

    assert "initial task" in seen_user_texts
    assert "change direction now" in seen_user_texts
    await runtime.aclose()


@pytest.mark.anyio
async def test_thread_git_worktree_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_runtime, asgi_client) -> None:
    """`POST /threads/{id}/worktree` creates an isolated linked git worktree for a thread."""
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@ara.dev"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Ara Test"], cwd=repo, check=True)
    (repo / "hello.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))

    async def _stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        del messages
        yield "ok"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream), name="wt-test")
    runtime = make_runtime(
        repo, agent=agent, sessions=SessionStore(tmp_path / "sessions"), enable_a2ui=False
    )
    app = create_agui_app(runtime, serve_web=False)
    async with asgi_client(app) as client:
        resp = await client.post("/threads/thread-wt-999/worktree", json={"branch": "ara/feat-999"})
        assert resp.status_code == 201
        data = resp.json()
        assert data["branch"] == "ara/feat-999"
        wt_path = Path(data["worktree_path"])
        assert wt_path.is_dir()
        assert (wt_path / "hello.txt").is_file()

    await runtime.aclose()


@pytest.mark.anyio
async def test_journal_cursor_from_previous_process_replays_everything(tmp_path: Path) -> None:
    """A client cursor ahead of `last_seq` (server restarted) is a gap and replays the whole journal."""
    from ag_ui.core import CustomEvent

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=lambda *_: _never()), name="journal-test")
    runtime = AraRuntime(agent, workspace_dir=tmp_path)
    try:
        for n in range(3):
            runtime._record_journal_event("t1", CustomEvent(name="probe", value=n))

        records, gap = runtime.journal_since(after_seq=500, thread_id="t1")
        assert gap
        assert [r.seq for r in records] == [1, 2, 3]

        records, gap = runtime.journal_since(after_seq=2, thread_id="t1")
        assert not gap
        assert [r.seq for r in records] == [3]
    finally:
        await runtime.aclose()


async def _never() -> AsyncIterator[str]:
    yield ""


@pytest.mark.anyio
async def test_prep_error_then_recovery_cleans_active_thread_state(tmp_path, monkeypatch) -> None:
    from ag_ui.core import RunAgentInput, RunErrorEvent

    async def reply(messages, info):
        yield "ok"

    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=reply)), workspace_dir=tmp_path, enable_workspace=False,
    )
    runtime.perf.subscribe(lambda sample: None)
    original = runtime._resolve_run_model

    def fail(model_ref):
        raise ValueError("invalid model during preparation")

    request = RunAgentInput(thread_id="prep", run_id="broken", messages=[])
    monkeypatch.setattr(runtime, "_resolve_run_model", fail)
    events = [event async for event in runtime.stream_run(run_input=request)]
    assert len(events) == 1 and isinstance(events[0], RunErrorEvent)
    assert events[0].message == "invalid model during preparation"
    assert runtime.thread_status("prep") == "error"
    assert runtime.perf.snapshot().last_turn.outcome == "error"
    assert not (
        runtime._active_tokens or runtime._active_queues
        or runtime._thread_active_runs or runtime._thread_live_events or runtime._thread_locks
    )
    monkeypatch.setattr(runtime, "_resolve_run_model", original)
    runtime.start_thread_run("prep", prompt="retry")
    await asyncio.wait_for(runtime.wait_for_detached_runs("prep"), timeout=5)
    assert runtime.thread_status("prep") == "idle"
    assert runtime.perf.snapshot().last_turn.outcome == "ok"
    await runtime.aclose()


@pytest.mark.anyio
async def test_concurrent_turns_serialize_only_on_matching_threads(tmp_path, monkeypatch) -> None:
    from ag_ui.core import RunAgentInput, TextMessageChunkEvent
    from pydantic_ai.models.test import TestModel

    from ara.core.session import AraAGUIAdapter
    from ara.perf import current_turn

    runtime = AraRuntime(
        Agent(TestModel()), workspace_dir=tmp_path, enable_workspace=False, enable_a2ui=False,
    )
    runtime.perf.subscribe(lambda sample: None)
    entered: asyncio.Queue[str] = asyncio.Queue()
    release = {rid: asyncio.Event() for rid in ("a1", "a2", "a3", "b1")}
    turns = {}

    async def stream(adapter, **kwargs):
        rid = adapter.run_input.run_id
        turns[rid] = current_turn()
        entered.put_nowait(rid)
        await release[rid].wait()
        yield TextMessageChunkEvent(delta=rid)

    async def run(tid, rid):
        request = RunAgentInput(thread_id=tid, run_id=rid, messages=[])
        return [event async for event in runtime.stream_run(run_input=request)]

    monkeypatch.setattr(AraAGUIAdapter, "run_stream", stream)
    first = asyncio.create_task(run("a", "a1"))
    other = asyncio.create_task(run("b", "b1"))
    assert {await asyncio.wait_for(entered.get(), 5) for _ in range(2)} == {"a1", "b1"}
    assert runtime.perf.snapshot().active_turns == 2
    assert turns["a1"] is runtime.perf.turn_for_thread("a")
    assert turns["b1"] is runtime.perf.turn_for_thread("b")

    second = asyncio.create_task(run("a", "a2"))
    await asyncio.sleep(0)
    assert entered.empty()
    release["a1"].set()
    await first
    third = asyncio.create_task(run("a", "a3"))
    assert await asyncio.wait_for(entered.get(), 5) == "a2"
    assert entered.empty()
    release["a2"].set()
    assert await asyncio.wait_for(entered.get(), 5) == "a3"
    release["a3"].set()
    release["b1"].set()
    await asyncio.gather(second, third, other)
    assert runtime.perf.snapshot().active_turns == 0
    assert all(turn.closed for turn in turns.values())
    assert {sample.run_id for sample in runtime.perf.recent()} == set(release)
    assert next(sample for sample in runtime.perf.recent() if sample.run_id == "a2").lock_wait_ms > 0
    assert not runtime._thread_locks
    await runtime.aclose()


@pytest.mark.anyio
async def test_queued_follow_up_starts_a_new_trace_root(tmp_path) -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, shutdown_telemetry, start_active_span

    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=tmp_path / "ara.jsonl"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    async def reply(messages, info):
        yield "ok"

    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=reply)), workspace_dir=tmp_path, enable_workspace=False,
    )
    try:
        runtime.enqueue_prompt("follow-up", "queued message", kind="followUp")
        with start_active_span("launch request") as launch:
            result = runtime.start_thread_run("follow-up", prompt="first message")
        await asyncio.wait_for(runtime.wait_for_detached_runs("follow-up"), timeout=5)
        turns = [span for span in exporter.get_finished_spans() if span.name == "ara.core.turn"]
        first, queued = turns
        assert first.attributes["ara.run_id"] == result["runId"]
        assert first.parent.span_id == launch.get_span_context().span_id
        assert queued.parent is None
        assert queued.context.trace_id != first.context.trace_id
    finally:
        await runtime.aclose()
        shutdown_telemetry()


@pytest.mark.anyio
@pytest.mark.parametrize("auth_token", [None, "private-server-token"])
async def test_debug_perf_read_only_and_auth(tmp_path, monkeypatch, auth_token, asgi_client) -> None:
    from pydantic_ai.models.test import TestModel as LocalTestModel

    from ara import telemetry
    from ara.core.plugins import PluginRegistry
    from ara.perf_summary import PerfReport

    runtime = AraRuntime(
        Agent(LocalTestModel()), workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False), enable_persistence=False,
    )

    def forbidden(*args, **kwargs):
        pytest.fail("A passive read tried to subscribe or start an HTTP span")

    monkeypatch.setattr(runtime.perf, "subscribe", forbidden)
    monkeypatch.setattr(telemetry, "perf_enabled", lambda: False)
    monkeypatch.setattr(telemetry, "perf_metrics_enabled", lambda: False)
    monkeypatch.setattr(telemetry._STATE, "otel_active", True)
    monkeypatch.setattr(telemetry, "start_active_span", forbidden)
    assert telemetry._skip_http_route(telemetry._normalize_http_route("/p/project/debug/perf"))

    try:
        async with asgi_client(create_agui_app(runtime, auth_token=auth_token, serve_web=False)) as client:
            headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}
            if auth_token:
                for unauthorized in ({}, {"Authorization": "Bearer wrong"}):
                    resp = await client.get("/debug/perf", headers=unauthorized)
                    assert resp.status_code == 401
                    assert resp.headers["WWW-Authenticate"] == "Bearer"
            for _ in range(2):
                resp = await client.get("/debug/perf?limit=10000", headers=headers)
                assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
                report = PerfReport.model_validate_json(resp.content)
                assert report.source == "runtime"
                assert report.query.limit == 256
                assert report.memory is not None and report.snapshot is not None
                assert not report.snapshot.enabled and report.snapshot.active_turns == 0
                assert report.summary.turns.count == 0
            for query in [
                "since=2026-12-02", "since=123456", "since=0001-01-01T00:00%2B01:00",
                "limit=10001", "slow=-1",
            ]:
                assert (await client.get(f"/debug/perf?{query}", headers=headers)).status_code == 422
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_create_session_persists_immediately_and_updates_title_at_turn_start(
    tmp_path: Path, make_runtime, asgi_client,
) -> None:
    """`POST /sessions` persists immediately, and starting a run titles/persists before completion."""
    turn_entered = asyncio.Event()
    release_turn = asyncio.Event()

    async def _slow_stream(
        _messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str]:
        turn_entered.set()
        await asyncio.wait_for(release_turn.wait(), timeout=5.0)
        yield "done"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_slow_stream), name="immediate-test")
    store = SessionStore(tmp_path / "sessions")
    runtime = make_runtime(tmp_path, agent=agent, sessions=store, enable_a2ui=False)
    app = create_agui_app(runtime, serve_web=False)

    try:
        async with asgi_client(app) as client:
            # 1. POST /sessions creates and persists an empty thread immediately (idempotent).
            created = await client.post("/sessions", json={"sessionId": "thread-fresh-1"})
            assert created.status_code == 201
            summary = created.json()["summary"]
            assert summary["session_id"] == "thread-fresh-1"
            assert summary["title"] == ""
            assert summary["message_count"] == 0

            listed = await client.get("/sessions")
            assert listed.status_code == 200
            assert [s["session_id"] for s in listed.json()["sessions"]] == ["thread-fresh-1"]

            created_again = await client.post("/sessions", json={"sessionId": "thread-fresh-1"})
            assert created_again.status_code == 201
            assert created_again.json()["summary"]["created_at"] == summary["created_at"]

            # 2. Starting a slow run immediately adopts the first prompt as title BEFORE completion.
            start = await client.post(
                "/threads/thread-fresh-1/runs",
                json={"prompt": "Fix the sidebar disappearance", "messageId": "u-1"},
            )
            assert start.status_code == 202
            await asyncio.wait_for(turn_entered.wait(), timeout=5.0)

            mid_list = await client.get("/sessions")
            by_id = {s["session_id"]: s for s in mid_list.json()["sessions"]}
            assert by_id["thread-fresh-1"]["title"] == "Fix the sidebar disappearance"

            # Snapshot mid-run must NOT duplicate the user message between snapshot & liveEvents.
            snap = await client.get("/threads/thread-fresh-1/snapshot")
            assert snap.status_code == 200
            snap_data = snap.json()
            assert snap_data["summary"]["title"] == "Fix the sidebar disappearance"
            assert snap_data["snapshot"]["messages"] == []
            assert any(
                ev.get("type") == "CUSTOM" and ev.get("name") == "ara.user.submitted"
                for ev in snap_data["liveEvents"]
            )

            release_turn.set()
            await asyncio.wait_for(runtime.wait_for_detached_runs("thread-fresh-1"), timeout=5.0)

            # 3. Starting a run on a brand-new thread WITHOUT POST /sessions also persists immediately.
            turn_entered.clear()
            release_turn.clear()
            start2 = await client.post(
                "/threads/thread-direct-2/runs",
                json={"prompt": "Direct landing prompt", "messageId": "u-2"},
            )
            assert start2.status_code == 202
            await asyncio.wait_for(turn_entered.wait(), timeout=5.0)

            mid_list2 = await client.get("/sessions")
            by_id2 = {s["session_id"]: s for s in mid_list2.json()["sessions"]}
            assert "thread-direct-2" in by_id2
            assert by_id2["thread-direct-2"]["title"] == "Direct landing prompt"

            release_turn.set()
            await asyncio.wait_for(runtime.wait_for_detached_runs("thread-direct-2"), timeout=5.0)

            # 4. Explicitly renamed empty session preserves its custom title when first prompt runs.
            c3 = await client.post("/sessions", json={"sessionId": "thread-renamed-3"})
            assert c3.status_code == 201
            p3 = await client.patch("/sessions/thread-renamed-3", json={"title": "Custom Title"})
            assert p3.status_code == 200
            release_turn.set()
            s3 = await client.post(
                "/threads/thread-renamed-3/runs",
                json={"prompt": "Should not overwrite custom title"},
            )
            assert s3.status_code == 202
            await asyncio.wait_for(runtime.wait_for_detached_runs("thread-renamed-3"), timeout=5.0)
            after3 = await client.get("/sessions/thread-renamed-3")
            assert after3.status_code == 200
            assert after3.json()["summary"]["title"] == "Custom Title"
    finally:
        release_turn.set()
        await runtime.aclose()


@pytest.mark.anyio
async def test_server_bearer_auth_and_cors_preflight(tmp_path: Path, make_runtime, asgi_client) -> None:
    """Protected `ara serve` rejects missing/wrong/non-ASCII tokens, accepts RFC 7235 `bearer`, allows CORS preflight."""
    runtime = make_runtime(tmp_path)
    app = create_agui_app(runtime, auth_token="s3cr3t-token", cors_origins=["https://ara.example.com"])
    try:
        async with asgi_client(app) as client:
            missing = await client.get("/health")
            assert missing.status_code == 401
            assert missing.headers.get("www-authenticate") == "Bearer"
            assert (await client.get("/health", headers={"Authorization": "Bearer wrong"})).status_code == 401
            # Non-ASCII Bearer header must return 401 (never 500 TypeError).
            non_ascii = httpx.Headers([(b"authorization", "Bearer café".encode())])
            assert (await client.get("/health", headers=non_ascii)).status_code == 401
            lower = await client.get("/health", headers={"Authorization": "bearer s3cr3t-token"})
            assert lower.status_code == 200

            preflight = await client.options(
                "/ag-ui",
                headers={"Origin": "https://ara.example.com", "Access-Control-Request-Method": "POST"},
            )
            assert preflight.status_code == 200
            assert preflight.headers.get("access-control-allow-origin") == "https://ara.example.com"
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_reasoning_effort_runtime_and_http_endpoint(tmp_path: Path, make_runtime, asgi_client) -> None:
    """`POST /reasoning`, `GET /health`, and `AraRuntime` handle all reasoning effort levels cleanly."""
    from ara.core.session import normalize_reasoning_effort

    for raw, expected in [
        (None, None), ("default", None), ("none", "none"), ("off", "none"), (False, "none"),
        ("extra", "xhigh"), ("XHIGH", "xhigh"), ("max", "max"),
    ]:
        assert normalize_reasoning_effort(raw) == expected, raw
    with pytest.raises(ValueError):
        normalize_reasoning_effort("ludicrous")

    rt = make_runtime(tmp_path)
    for effort, expected_effort, expected_settings in [
        (None, None, None),
        ("none", "none", {"thinking": False}),
        ("extra", "xhigh", {"thinking": "xhigh"}),
        (None, None, None),
    ]:
        rt.set_reasoning_effort(effort)
        assert rt.reasoning_effort == expected_effort
        assert rt._build_run_model_settings() == expected_settings

    headers = {"Authorization": "Bearer effort-secret"}
    try:
        async with asgi_client(create_agui_app(rt, auth_token="effort-secret")) as client:
            assert (await client.post("/reasoning", json={"effort": "high"})).status_code == 401
            resp = await client.post("/reasoning", json={"effort": "xhigh"}, headers=headers)
            assert resp.status_code == 200
            assert resp.json() == {"reasoningEffort": "xhigh"}

            health = (await client.get("/health", headers=headers)).json()
            assert health["reasoningEffort"] == "xhigh"
            assert isinstance(health["modelDisplayName"], str) and health["modelDisplayName"]

            bad = await client.post("/reasoning", json={"effort": "invalid"}, headers=headers)
            assert bad.status_code == 400
            reset = await client.post("/reasoning", json={"effort": None}, headers=headers)
            assert reset.status_code == 200
            assert reset.json() == {"reasoningEffort": None}
    finally:
        await rt.aclose()


@pytest.mark.anyio
async def test_permission_mode_files_session_effort_persistence_and_concurrent_threads(
    tmp_path: Path, make_runtime, asgi_client
) -> None:
    """`POST /permission-mode`, `GET /files`, effort persistence on resume, and concurrent per-thread runs."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "hello.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / ".secret").write_text("hidden\n", encoding="utf-8")

    entered = 0
    both_entered = asyncio.Event()

    async def _concurrent_stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        nonlocal entered
        prompt_text = str(messages[-1].parts[0].content)
        if prompt_text.startswith("parallel:"):
            entered += 1
            if entered >= 2:
                both_entered.set()
            # Each run blocks until BOTH threads are inside the model: proves no cross-thread lock.
            await asyncio.wait_for(both_entered.wait(), timeout=2.0)
        yield f"echo:{prompt_text}"

    rt = make_runtime(
        tmp_path,
        FunctionModel(stream_function=_concurrent_stream),
        name="py",
        sessions=True,
        enable_persistence=True,
        enable_permissions=True,
    )
    headers = {"Authorization": "Bearer tok-123"}
    try:
        async with asgi_client(create_agui_app(rt, auth_token="tok-123")) as client:
            assert (await client.post("/permission-mode", json={"mode": "full"})).status_code == 401
            bad_mode = await client.post("/permission-mode", json={"mode": "yolo"}, headers=headers)
            assert bad_mode.status_code == 422
            ok_mode = await client.post("/permission-mode", json={"mode": "read-only"}, headers=headers)
            assert ok_mode.status_code == 200
            assert ok_mode.json() == {"permissionMode": "read-only"}
            assert rt.permission_mode == "read-only"

            files = (await client.get("/files", headers=headers)).json()["files"]
            assert {"src/hello.py", "README.md"} <= set(files)
            assert ".secret" not in files
            filtered = await client.get("/files?q=hello", headers=headers)
            assert filtered.json()["files"] == ["src/hello.py"]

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
                    "/ag-ui", json=payload, headers={**headers, "Accept": "text/event-stream"}
                )
                assert resp.status_code == 200
                return resp.text

            sse_a, sse_b = await asyncio.gather(
                _run_thread("thread-alpha", "parallel:alpha"),
                _run_thread("thread-beta", "parallel:beta"),
            )
            assert "echo:parallel:alpha" in sse_a
            assert "echo:parallel:beta" in sse_b

            # Persisted reasoning effort restores on POST /sessions/{id}/resume.
            rt.set_reasoning_effort(None)
            resumed = await client.post("/sessions/thread-alpha/resume", headers=headers)
            assert resumed.status_code == 200
            assert resumed.json()["summary"]["reasoning_effort"] == "xhigh"
            assert resumed.json()["reasoningEffort"] == "xhigh"
            assert rt.reasoning_effort == "xhigh"
    finally:
        await rt.aclose()


@pytest.mark.anyio
async def test_runtime_aclose_closes_stateful_model(tmp_path: Path, make_runtime) -> None:
    """`AraRuntime.aclose()` closes stateful (subscription/agentic) model sessions via `__aexit__`."""
    closed: list[bool] = []

    class _StatefulModel(FunctionModel):
        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            closed.append(True)

    rt = make_runtime(tmp_path, _StatefulModel(lambda _msgs, _info: ModelResponse(parts=[])))
    await rt.aclose()
    assert closed == [True]
