"""Session deletion also retires search, snapshots and recovery events."""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given, settings, strategies as st
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.step_persistence import SqliteStepStore, StepPersistence

from ara._shims.main.conversation_search import build_conversation_search_type
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore
from ara.core.step_retention import idle_session, purge_steps


@settings(max_examples=8, deadline=None)
@given(st.lists(st.sampled_from(["a", "a1", "a_2"]), min_size=1, max_size=5))
def test_retire_only_exact_conversation(ids):
    async def exercise(db):
        store = SqliteStepStore(database=db)
        writer = Agent(TestModel(custom_output_text="same"), capabilities=[StepPersistence(store=store)])
        for sid in ids:
            await writer.run(f"common {sid}", conversation_id=sid)
        before = await store.list_runs()
        purge_steps(db, ids[0])
        purge_steps(db, ids[0])
        assert await store.list_runs() == [r for r in before if r.conversation_id != ids[0]]
        for run in before:
            keep = run.conversation_id != ids[0]
            assert bool(await store.list_snapshots(run_id=run.run_id)) == keep
            assert bool(await store.list_events(run_id=run.run_id)) == keep

    with TemporaryDirectory() as tmp:
        asyncio.run(exercise(Path(tmp) / "steps.db"))


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["sync", "async", "cli"])
async def test_delete_search_and_recovery_together(tmp_path, ara_config_dir, mode):
    store = SessionStore()
    model = TestModel(custom_output_text="shared")
    rt = AraRuntime(Agent(model), workspace_dir=tmp_path, session_store=store, allow_extensions=False)
    try:
        steps = rt._new_step_store("one")
        db = rt.state_layout.steps_db
        writer = Agent(model, capabilities=[StepPersistence(store=steps)])
        for sid in ("one", "one-more"):
            store.save(session_id=sid, workspace_dir=tmp_path, agent_name="ara", model="test", messages=[])
            await writer.run("cobalt " + ("private" if sid == "one" else "retained"), conversation_id=sid)
        reader = build_conversation_search_type().from_spec(database=str(db), scope="all")
        ctx = RunContext(deps=None, model=model, usage=RunUsage(), conversation_id="one-more")
        search = reader.get_toolset().search_conversation_history
        assert "private" in await search(ctx, "cobalt")
        with idle_session(store, "one"), pytest.raises(ValueError, match="actively running"):
            await rt.delete_session_async("one")
        assert store.session_path("one").exists()
        if mode == "async":
            assert await rt.delete_session_async("one")
        elif mode == "sync":
            assert rt.delete_session("one")
        else:
            from ara.cli.sessions import delete_saved_session

            delete_saved_session("one")
        assert not store.session_path("one").exists()
        matches = await search(ctx, "cobalt")
        assert "private" not in matches and "retained" in matches
        with closing(sqlite3.connect(db)) as conn:
            if conn.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]:
                assert not conn.execute(
                    "SELECT rowid FROM conversation_search_fts WHERE conversation_search_fts MATCH 'private'"
                ).fetchall()
    finally:
        await rt.aclose()
