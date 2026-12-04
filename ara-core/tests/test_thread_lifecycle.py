"""Thread lifecycle metadata: settle, snooze, unread, and what runs do to them."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore


def _asgi_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


def _runtime(tmp_path: Path, *, fail_on: str | None = None) -> tuple[AraRuntime, SessionStore]:
    async def _stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        last = messages[-1]
        prompt = ""
        if isinstance(last, ModelRequest):
            for part in last.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    prompt = part.content
        if fail_on is not None and prompt == fail_on:
            raise RuntimeError("model exploded")
        yield "ok"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream_fn), name="lifecycle-test")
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
    return runtime, store


async def _run(client: httpx.AsyncClient, runtime: AraRuntime, thread_id: str, prompt: str) -> None:
    start = await client.post(f"/threads/{thread_id}/runs", json={"prompt": prompt})
    assert start.status_code == 202
    task = runtime._detached_run_tasks.get(thread_id)
    if task is not None:
        await asyncio.wait_for(task, timeout=5.0)


async def _patch(client: httpx.AsyncClient, thread_id: str, body: dict[str, Any]) -> dict[str, Any]:
    resp = await client.patch(f"/sessions/{thread_id}", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["summary"]


@pytest.mark.anyio
async def test_finished_run_is_unread_until_visited(tmp_path: Path) -> None:
    runtime, store = _runtime(tmp_path)
    app = create_agui_app(runtime, serve_web=False)
    async with _asgi_client(app) as client:
        await _run(client, runtime, "t1", "hello")
        meta = store.load_meta("t1", exact=True)
        assert meta.last_run_status == "completed"
        assert meta.last_run_completed_at is not None
        assert meta.last_visited_at is None

        visited = await _patch(client, "t1", {"visited": True})
        assert visited["last_visited_at"] >= visited["last_run_completed_at"]

        unread = await _patch(client, "t1", {"unread": True})
        assert unread["last_visited_at"] < unread["last_run_completed_at"]
    await runtime.aclose()


@pytest.mark.anyio
async def test_failed_run_is_recorded_as_failed(tmp_path: Path) -> None:
    runtime, store = _runtime(tmp_path, fail_on="boom")
    app = create_agui_app(runtime, serve_web=False)
    async with _asgi_client(app) as client:
        await _run(client, runtime, "t1", "boom")
        assert store.load_meta("t1", exact=True).last_run_status == "failed"
    await runtime.aclose()


@pytest.mark.anyio
async def test_settle_and_snooze_exclude_each_other_and_a_new_run_clears_both(tmp_path: Path) -> None:
    runtime, store = _runtime(tmp_path)
    app = create_agui_app(runtime, serve_web=False)
    async with _asgi_client(app) as client:
        await _run(client, runtime, "t1", "hello")

        settled = await _patch(client, "t1", {"settled": True})
        assert settled["settled"] is True
        # Settling acknowledges the finished run: it is no longer unread.
        assert settled["last_visited_at"] >= settled["last_run_completed_at"]
        assert settled["settled_at"] is not None
        # Settling again keeps the original shelf position.
        again = await _patch(client, "t1", {"settled": True})
        assert again["settled_at"] == settled["settled_at"]

        until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        snoozed = await _patch(client, "t1", {"snoozed_until": until})
        assert snoozed["settled"] is False
        assert snoozed["snoozed_until"] is not None

        resettled = await _patch(client, "t1", {"settled": True})
        assert resettled["snoozed_until"] is None

        await _patch(client, "t1", {"snoozed_until": until})
        woken = await _patch(client, "t1", {"snoozed_until": None})
        assert woken["snoozed_until"] is None

        # Messages and unrelated metadata survive lifecycle writes.
        await _patch(client, "t1", {"settled": True, "title": "Kept"})
        _meta, messages = store.load("t1")
        assert len(messages) == 2

        await _run(client, runtime, "t1", "again")
        meta = store.load_meta("t1", exact=True)
        assert meta.title == "Kept"
        assert meta.settled is False
        assert meta.settled_at is None
        assert meta.unsettled_at is not None
        assert meta.snoozed_until is None
        assert meta.message_count == 4
    await runtime.aclose()


@pytest.mark.anyio
async def test_naive_snooze_time_is_rejected(tmp_path: Path) -> None:
    runtime, _store = _runtime(tmp_path)
    app = create_agui_app(runtime, serve_web=False)
    async with _asgi_client(app) as client:
        await _run(client, runtime, "t1", "hello")
        resp = await client.patch("/sessions/t1", json={"snoozed_until": "2030-01-01T09:00:00"})
        assert resp.status_code == 422
    await runtime.aclose()


@pytest.mark.anyio
async def test_run_paused_for_approval_is_not_stamped_as_finished(tmp_path: Path) -> None:
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import DeltaToolCall

    async def _stream_fn(
        messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if any(isinstance(m, ModelResponse) and any(isinstance(p, ToolCallPart) for p in m.parts) for m in messages):
            yield "deleted"
        else:
            yield {0: DeltaToolCall(name="delete_everything", json_args="{}", tool_call_id="call-1")}

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream_fn), name="approval-test")

    @agent.tool_plain(requires_approval=True)
    def delete_everything() -> str:
        return "gone"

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
    async with _asgi_client(app) as client:
        await _run(client, runtime, "t1", "wipe it")
        assert runtime.thread_status("t1") == "needs_approval"
        meta = store.load_meta("t1", exact=True)
        assert meta.last_run_status is None
        assert meta.last_run_completed_at is None
    await runtime.aclose()
