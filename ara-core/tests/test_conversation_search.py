"""Exercise the same history tool against persisted runs, including the optional FTS5 path."""

import pytest
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.conversation_search import SnapshotHistorySource, SqliteIndexedHistorySource
from pydantic_ai_harness.step_persistence import SqliteStepStore, StepPersistence

from ara._shims.main import conversation_search


@pytest.mark.anyio
@pytest.mark.parametrize("indexed", [True, False])
async def test_history_scope_refresh_and_run_filter(tmp_path, indexed):
    if indexed and not conversation_search._supports_fts5():
        pytest.skip("SQLite lacks FTS5")
    database = str(tmp_path / "steps.db")
    model = TestModel(custom_output_text="ack")
    writer = Agent(model, capabilities=[StepPersistence(store=SqliteStepStore(database=database))])
    factory = conversation_search.build_conversation_search_type()
    options = {} if indexed else {"indexed": False}
    reader = factory.from_spec(database=database, scope="conversation", **options)
    assert isinstance(reader.source, SqliteIndexedHistorySource if indexed else SnapshotHistorySource)
    search = reader.get_toolset().search_conversation_history
    ctx = RunContext(deps=None, model=model, usage=RunUsage(), conversation_id="first")
    await writer.run("cobalt alpha", conversation_id="first")
    foreign = await writer.run("cobalt beta", conversation_id="second")
    matches = await search(ctx, "cobalt")
    assert "alpha" in matches and "beta" not in matches
    assert "beta" not in await search(ctx, "cobalt", run_id=foreign.run_id)
    await writer.run("cobalt gamma", conversation_id="first")
    assert "gamma" in await search(ctx, "cobalt")
    all_runs = factory.from_spec(database=database, scope="all", **options)
    assert "beta" in await all_runs.get_toolset().search_conversation_history(ctx, "cobalt")


def test_history_scan_compatibility(tmp_path, monkeypatch):
    factory = conversation_search.build_conversation_search_type()
    db = str(tmp_path / "steps.db")
    with pytest.raises(ValueError, match="indexed"):
        factory.from_spec(database=db, scope="conversation", indexed="false")
    for options in ({"bm25_k1": 1.3}, {"bm25_b": 0.4}, {"max_scanned_messages": 5}):
        reader = factory.from_spec(database=db, scope="conversation", **options)
        assert isinstance(reader.source, SnapshotHistorySource)
        assert reader.get_toolset() is not None
    files = factory.from_spec(backend="file", directory=str(tmp_path), scope="conversation")
    assert isinstance(files.source, SnapshotHistorySource)
    monkeypatch.setattr(conversation_search, "_supports_fts5", lambda: False)
    assert isinstance(factory.from_spec(database=db, scope="conversation").source, SnapshotHistorySource)
