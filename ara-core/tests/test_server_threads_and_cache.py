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


def _asgi_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


@pytest.mark.anyio
async def test_http_preserves_native_thinking_and_prefix_across_turns(tmp_path: Path) -> None:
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
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )
    app = create_agui_app(runtime, serve_web=False)
    thread_id = "thread-cache-stable-1"

    async with _asgi_client(app) as client:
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
async def test_server_owned_runs_snapshot_queue_and_session_metadata(tmp_path: Path) -> None:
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
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )
    app = create_agui_app(runtime, serve_web=False)
    thread_id = "thread-detached-1"

    async with _asgi_client(app) as client:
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

        # Wait briefly for detached task to finish both turns.
        task = runtime._detached_run_tasks.get(thread_id)
        if task is not None:
            await asyncio.wait_for(task, timeout=5.0)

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
async def test_mid_run_steering_delivers_via_enqueue(tmp_path: Path) -> None:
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
                    if isinstance(p, UserPromptPart) and isinstance(p.content, str):
                        if p.content not in seen_user_texts:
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

    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )
    tid = "thread-steer-1"
    runtime.start_thread_run(tid, prompt="initial task")
    await asyncio.wait_for(tool_entered.wait(), timeout=5.0)

    # Enqueue a steer while tool is executing!
    runtime.enqueue_prompt(tid, "change direction now", kind="steer")
    release_tool.set()

    task = runtime._detached_run_tasks.get(tid)
    if task is not None:
        await asyncio.wait_for(task, timeout=5.0)

    assert "initial task" in seen_user_texts
    assert "change direction now" in seen_user_texts
    await runtime.aclose()


@pytest.mark.anyio
async def test_thread_git_worktree_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    runtime = AraRuntime(
        agent,
        workspace_dir=repo,
        session_store=SessionStore(tmp_path / "sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )
    app = create_agui_app(runtime, serve_web=False)
    async with _asgi_client(app) as client:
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
