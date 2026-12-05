import asyncio
from contextlib import closing
from datetime import UTC, datetime
import sqlite3

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models.test import TestModel

from ara.core.context_store import sync_uploads_mirror
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore


@pytest.mark.anyio
async def test_isolated_chat_profiles_files_context_fork_and_delete(tmp_path, monkeypatch):
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "legacy.txt").touch()
    store = SessionStore()
    model = TestModel(call_tools=[])
    runtime = AraRuntime(
        Agent(model, name="py"), model=model, session_store=store, workspace_dir=scratch,
        is_chats_worker=True, allow_extensions=False, enable_ask_user=False, enable_permissions=False,
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_agui_app(runtime, serve_web=False)),
        base_url="http://ara.local",
    ) as client:
        async def create(thread_id, agent):
            response = await client.post("/sessions", json={"sessionId": thread_id, "agent": agent})
            assert response.status_code == 201
            summary = response.json()["summary"]
            assert summary["project_id"] == "scratch"
            assert summary["workspace_dir"] == str(scratch)
            assert summary["thread_workspace_dir"] == str(tmp_path / "chats" / thread_id)

        await asyncio.gather(create("review-chat", "review"), create("py-chat", "py"))
        review = runtime._resolve_thread_profile("review-chat")
        writable = runtime._resolve_thread_profile("py-chat")
        assert review.name == "review" and review.is_read_only and not review.allow_extensions
        assert writable.name == "py" and not writable.is_read_only
        assert "write_file" not in review.base_tool_names

        def wire(thread_id):
            return {
                "threadId": thread_id, "runId": f"run-{thread_id}", "state": {},
                "messages": [{"role": "user", "content": "hello", "id": f"prompt-{thread_id}"}],
                "tools": [], "context": [], "forwardedProps": {},
            }

        runs = await asyncio.gather(*(client.post("/ag-ui", json=wire(tid)) for tid in ("review-chat", "py-chat")))
        assert all("RUN_FINISHED" in response.text and "RUN_ERROR" not in response.text for response in runs)
        assert store.load_meta("review-chat").agent_name == "review"
        assert store.load_meta("py-chat").agent_name == "py"

        location = runtime.context_location("py-chat")
        (location.workspace / "private.txt").write_text("reference")
        assert (await client.get("/files?threadId=py-chat")).json() == {"files": ["private.txt"]}
        assert (await client.get("/files?threadId=review-chat")).json() == {"files": []}
        assert not runtime.context_location("review-chat").layout.memory_db.exists()
        assert location.layout.steps_db.exists()
        assert (await client.patch("/context/instructions?threadId=py-chat", json={"content": "Instructions"})).is_success
        assert (await client.post("/context/uploads?threadId=py-chat&filename=ref.txt", content=b"ref")).status_code == 201
        sync_uploads_mirror(location.layout.canonical_uploads_dir, location.workspace / "uploads")
        for db in (location.layout.memory_db, location.layout.plan_db):
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("CREATE TABLE items(value TEXT)")
        store.save(
            session_id="py-chat", workspace_dir=scratch, agent_name="py", model="test:test",
            messages=[ModelRequest(parts=[UserPromptPart("prompt")])],
            active_step=("crashed", "prior", datetime.now(UTC)), recovery_notice="prior notice",
        )
        fork = await client.post("/sessions/fork", json={"session_id": "py-chat"})
        assert fork.status_code == 200, fork.text
        summary = fork.json()["summary"]
        target = runtime.context_location(summary["session_id"])
        assert summary["active_step_run_id"] is None and summary["recovery_notice"] is None
        assert summary["agent_name"] == "py"
        assert (target.workspace / "private.txt").read_text() == "reference"
        assert target.layout.instructions_file.read_text() == "Instructions"
        assert (target.layout.canonical_uploads_dir / "ref.txt").read_bytes() == b"ref"
        assert target.layout.memory_db.exists() and target.layout.plan_db.exists()
        assert not target.layout.steps_db.exists()

        store.save(session_id="legacy", workspace_dir=scratch, agent_name="py", model="test:test", messages=[])
        store.save(session_id="foreign", workspace_dir=tmp_path / "other", agent_name="py", model="test:test", messages=[])
        assert (await client.get("/files?threadId=foreign")).status_code == 404
        assert (await client.get("/context?threadId=foreign")).status_code == 404
        assert (await client.get("/threads/foreign/snapshot")).status_code == 404
        assert (await client.get("/threads/foreign/surfaces")).status_code == 404
        assert (await client.get("/context?threadId=unsaved")).status_code == 200
        assert not (tmp_path / "chats" / "unsaved").exists()
        async with runtime._lock_for_thread("py-chat"):
            assert (await client.delete("/sessions/py-chat")).status_code == 409
        assert (await client.delete("/sessions/py-chat")).status_code == 200
        assert not location.workspace.exists() and not location.layout.state_dir.exists()
        assert (await client.delete("/sessions/legacy")).status_code == 200
        assert (scratch / "legacy.txt").is_file()
        assert (await client.post("/threads/review-chat/worktree")).status_code == 400
    await runtime.aclose()
