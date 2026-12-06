"""Tests and Hypothesis property suite for Ara's server-owned Dynamic Canvas."""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from ag_ui.core import CustomEvent
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from ara.core import (
    CANVAS_COMMIT_EVENT_NAME,
    AraRuntime,
    SessionStore,
)
from ara.core.canvas import (
    CanvasError,
    ThreadSurfaceState,
    TranscriptAnchor,
)
from ara.core.server import create_agui_app


def _v1_text(text: str, cid: str = "root") -> dict[str, Any]:
    return {"id": cid, "component": "Text", "text": text}


def _v1_column(texts: list[str]) -> list[dict[str, Any]]:
    ids = [f"t{i}" for i in range(len(texts))]
    return [
        {"id": "root", "component": "Column", "children": ids},
        *[{"id": cid, "component": "Text", "text": t} for cid, t in zip(ids, texts, strict=True)],
    ]


def _render_model(state: ThreadSurfaceState, sid: str, **kwargs: Any):
    return state.render_surface(
        surface_id=sid, owner_kind="model", actor="model",
        components=[_v1_text("Safe")], **kwargs,
    )


def test_sidecar_persistence_and_turn_n_fork_fidelity(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    state = ThreadSurfaceState(thread_id="sess-1")

    # Turn 0: create an inline card
    state, _, rec0, _ = state.render_surface(
        surface_id="plan",
        target="inline",
        owner_kind="model",
        actor="model",
        title="Plan v1",
        components=[
            {"id": "root", "component": "Column", "children": ["p1"]},
            {"id": "p1", "component": "Text", "text": "step 1"},
        ],
        anchor=TranscriptAnchor(tool_call_id="tc-0", ordinal=0, turn_index=0),
    )
    state = state.record_turn_checkpoint(0)

    # Turn 1: promote to Canvas and update to v2, plus add a second Canvas tile
    state, _, _, _ = state.promote_surface(surface_ref="plan", actor="model", size="wide")
    state, _, _ = state.update_surface(
        surface_ref="plan",
        actor="model",
        expected_content_rev=1,
        title="Plan v2",
        components=[{"id": "p1", "component": "Text", "text": "step 2"}],
    )
    state, _, rec1, _ = state.render_surface(
        surface_id="metrics",
        target="canvas",
        owner_kind="model",
        actor="model",
        title="Metrics",
        components=[_v1_text("99%")],
    )
    state = state.record_turn_checkpoint(1)

    store.save_surfaces(state)
    loaded = store.load_surfaces("sess-1")
    assert loaded.canvas_rev == state.canvas_rev
    assert len(loaded.active_canvas_records()) == 2

    # Turn-0 fork sees ONLY `plan` as inline v1 (never leaks turn-1 promotion or `metrics`!)
    fork0 = loaded.fork_for_thread("sess-fork-0", turn_index=0)
    assert fork0.active_canvas_records() == []
    assert rec0.instance_id in fork0.surfaces
    assert fork0.surfaces[rec0.instance_id].placement == "inline"
    assert fork0.surfaces[rec0.instance_id].payload.title == "Plan v1"
    assert rec1.instance_id not in fork0.surfaces

    # Head fork sees both Canvas tiles at v2
    fork_head = loaded.fork_for_thread("sess-fork-head")
    assert len(fork_head.active_canvas_records()) == 2
    assert fork_head.surfaces[rec0.instance_id].payload.title == "Plan v2"

    # Deleting session cleans up sidecar
    assert store.delete("sess-1", exact=True)
    assert not (tmp_path / "sessions" / "sess-1.surfaces.json").exists()


def test_extension_reload_preserves_untouched_surfaces_and_stales_changed_ones(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    """Reused unchanged extensions keep their Canvas surfaces live across `/reload`;
    changed/reloaded extensions turn `stale=True` and broadcast `op='stale'`."""
    from ara.trust import trust_workspace

    proj = tmp_path / "proj"
    plugins_dir = proj / ".ara" / "plugins"
    plugins_dir.mkdir(parents=True)
    trust_workspace(proj)

    ext_file = plugins_dir / "widget.py"
    ext_file.write_text(
        """\
from ara.core import Extension, Host, ui

ext = Extension(description="v1")

@ext.command("/widget", "Show widget")
async def _cmd(host: Host, _arg: str) -> None:
    await host.surface(
        "board",
        title="Widget v1",
        root=ui.Button(child=ui.Text(text="Ping"), action=ui.Action(event=ui.ActionEvent(name="ping"))),
        target="canvas",
    )

@ext.action("ping")
async def _ping(host: Host, event) -> None:
    await host.notify("pong:v1")
""",
        encoding="utf-8",
    )

    rt = AraRuntime(
        Agent(FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(content="ok")])), name="ara"),
        workspace_dir=proj,
        session_store=SessionStore(tmp_path / "sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    async def _run() -> None:
        await rt.start()
        evs = [ev async for ev in rt.execute_command("/widget")]
        assert any(
            isinstance(ev, CustomEvent)
            and ev.name == CANVAS_COMMIT_EVENT_NAME
            and ev.value["surface"]["surfaceId"] == "widget:board"
            for ev in evs
        )

        # 1. Reload with NO file changes -> `widget` is warmly reused -> surface stays live!
        await rt.request_reload()
        rec_after_warm = rt.get_surface_state(rt.thread_id).get_active("widget:board")
        assert rec_after_warm is not None
        assert rec_after_warm.stale is False
        btn_id = next(
            c["id"] for c in rec_after_warm.payload.components if c.get("component") == "Button"
        )
        pong_evs = [
            ev async for ev in rt.dispatch_action("widget:board", "ping", source_component_id=btn_id)
        ]
        assert any(isinstance(ev, CustomEvent) and "pong:v1" in str(ev.value) for ev in pong_evs)

        # Forged source_component_id is strictly rejected!
        with pytest.raises(LookupError):
            _ = [
                ev
                async for ev in rt.dispatch_action(
                    "widget:board", "ping", source_component_id="forged_btn"
                )
            ]

        # 2. Modify `widget.py` and reload -> new instance_uid -> old surface turns stale!
        ext_file.write_text(
            ext_file.read_text(encoding="utf-8").replace("pong:v1", "pong:v2"),
            encoding="utf-8",
        )
        await rt.request_reload()
        rec_after_change = rt.get_surface_state(rt.thread_id).get_active("widget:board")
        assert rec_after_change is not None
        assert rec_after_change.stale is True
        with pytest.raises(LookupError):
            _ = [
                ev
                async for ev in rt.dispatch_action(
                    "widget:board", "ping", source_component_id=btn_id
                )
            ]

        await rt.aclose()

    asyncio.run(_run())


def test_revision_archive_pruning_and_compaction_rebase() -> None:
    """Covers C4 (bounded archive + unanchored removed pruning) and I6 (compaction rebase)."""
    st = ThreadSurfaceState(thread_id="t-prune")
    st, _, rec, _ = st.render_surface(
        surface_id="live",
        target="canvas",
        owner_kind="model",
        actor="model",
        title="Live",
        components=[
            {"id": "root", "component": "Column", "children": ["t"]},
            {"id": "t", "component": "Text", "text": "v1"},
        ],
    )
    for rev in range(1, 10):
        st, _, rec = st.update_surface(
            surface_ref=rec.instance_id,
            actor="model",
            expected_content_rev=rev,
            components=[{"id": "t", "component": "Text", "text": f"v{rev + 1}"}],
        )
    # Without checkpoints referencing old revisions, revs 1..9 are pruned (only active rev 10 kept)!
    assert set(st.revision_archive.get(rec.instance_id, {}).keys()) == {"10"}

    # Checkpoint pins rev 10; then update to rev 11 -> both 10 (pinned) and 11 (current) remain.
    st = st.record_turn_checkpoint(0)
    st, _, rec = st.update_surface(
        surface_ref=rec.instance_id,
        actor="model",
        expected_content_rev=10,
        components=[{"id": "t", "component": "Text", "text": "v11"}],
    )
    assert set(st.revision_archive.get(rec.instance_id, {}).keys()) == {"10", "11"}

    # Removing an unanchored canvas surface omits it from client projection & prunes it after rebase
    st, _, _, _ = st.remove_surface(surface_ref=rec.instance_id, actor="model")
    proj = st.to_client_projection()
    assert proj["surfaces"] == []

    rebased = st.clear_turn_checkpoints(rebase_turn_index=0)
    assert rebased.revision_archive == {}
    assert len(rebased.turn_checkpoints) == 1
    assert rebased.turn_checkpoints[0].turn_index == 0
    assert rec.instance_id not in rebased.surfaces


def test_inline_limit_removed_projection_and_op_id_conflict() -> None:
    state = ThreadSurfaceState(thread_id="inline")
    for i in range(64):
        state, _, _, _ = _render_model(
            state, f"card-{i}", target="inline", title="Card", data_model={"field": "value"},
            anchor=TranscriptAnchor(), op_id=f"op-{i}",
        )
    with pytest.raises(CanvasError) as limit:
        _render_model(state, "overflow", target="inline")
    assert limit.value.code == "inline_limit_reached"
    with pytest.raises(CanvasError) as conflict:
        _render_model(state, "unrelated", target="inline", op_id="op-1")
    assert conflict.value.code == "op_id_conflict"
    state, _, _, _ = state.remove_surface(surface_ref="card-0", actor="model")
    removed = next(r for r in state.to_client_projection()["surfaces"] if r["surfaceId"] == "card-0")
    assert removed["payload"]["components"] == []
    assert removed["payload"]["dataModel"] == {}
    assert removed["payload"]["title"] == "Card"


def test_cancelled_canvas_write_commits_in_order_and_delete_cannot_resurrect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run():
        store = SessionStore(tmp_path)
        runtime = AraRuntime(Agent(), workspace_dir=tmp_path, session_store=store)
        tid = runtime.thread_id
        await asyncio.to_thread(runtime.save_session, messages=[], thread_id=tid)
        state, _, rec, _ = _render_model(runtime.get_surface_state(tid), "board", target="canvas")
        runtime._thread_surfaces[tid] = state
        write_entered = asyncio.Event()
        write_release = Event()
        loop = asyncio.get_running_loop()
        write = store._write_surfaces

        def gated_write(next_state):
            if next_state.canvas_rev == 2:
                loop.call_soon_threadsafe(write_entered.set)
                assert write_release.wait(timeout=5)
            write(next_state)

        monkeypatch.setattr(store, "_write_surfaces", gated_write)
        seen = []
        runtime.add_event_listener(lambda event: seen.append(event.value["canvasRev"])
                                   if getattr(event, "name", None) == CANVAS_COMMIT_EVENT_NAME else None)
        first = asyncio.create_task(runtime.user_arrange_canvas(tid, sizes={rec.instance_id: "wide"}))
        try:
            await asyncio.wait_for(write_entered.wait(), 5)
            first.cancel()
            newer = asyncio.create_task(runtime.user_arrange_canvas(tid, sizes={rec.instance_id: "compact"}))
            await asyncio.sleep(0)
            assert not newer.done()
        finally:
            write_release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await newer
        assert runtime.get_surface_state(tid).canvas_rev == store.load_surfaces(tid).canvas_rev == 3
        assert seen == [2, 3]
        assert store.save_surfaces(state) is False
        assert SessionStore(tmp_path).save_surfaces(state) is False

        write_entered.clear()
        write_release.clear()

        def gate_delete(next_state):
            loop.call_soon_threadsafe(write_entered.set)
            assert write_release.wait(timeout=5)
            write(next_state)

        monkeypatch.setattr(store, "_write_surfaces", gate_delete)
        in_flight = asyncio.create_task(runtime.user_arrange_canvas(tid, sizes={rec.instance_id: "wide"}))
        try:
            await asyncio.wait_for(write_entered.wait(), 5)
            delete_entered = asyncio.Event()

            def delete():
                loop.call_soon_threadsafe(delete_entered.set)
                return runtime.delete_session(tid, exact=True)

            deleting = asyncio.create_task(asyncio.to_thread(delete))
            await asyncio.wait_for(delete_entered.wait(), 5)
        finally:
            write_release.set()
        await in_flight
        assert await deleting
        assert store.save_surfaces(state) is False
        assert not (tmp_path / f"{tid}.surfaces.json").exists()
        assert tid not in runtime._thread_surfaces
        await runtime.aclose()

    asyncio.run(run())


@pytest.mark.anyio
async def test_background_event_stream_filters_canvas_commits_by_thread(tmp_path: Path) -> None:
    runtime = AraRuntime(Agent(), workspace_dir=tmp_path)
    app = create_agui_app(runtime, serve_web=False)
    chunks = []
    delivered = asyncio.Event()
    request_read = False

    async def receive():
        nonlocal request_read
        if not request_read:
            request_read = True
            return {"type": "http.request", "body": b""}
        await delivered.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] != "http.response.body":
            return
        body = message.get("body", b"")
        chunks.append(body)
        if body == b": connected\n\n":
            for thread in ("other-thread", "t1"):
                runtime.publish_event(CustomEvent(name=CANVAS_COMMIT_EVENT_NAME, value={"threadId": thread}))
        elif b'"threadId":"t1"' in body:
            delivered.set()

    scope = {
        "type": "http", "method": "GET", "path": "/events", "query_string": b"thread_id=t1",
        "headers": [(b"accept", b"text/event-stream")], "asgi": {"spec_version": "2.3"},
    }
    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=5)
        assert delivered.is_set()
        assert b"other-thread" not in b"".join(chunks)
    finally:
        await runtime.aclose()
