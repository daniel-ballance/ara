"""Tests and Hypothesis property suite for Ara's server-owned Dynamic Canvas."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from ag_ui.core import CustomEvent
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_core import to_json

from ara.core import (
    CANVAS_COMMIT_EVENT_NAME,
    SURFACE_ACTION_EVENT_NAME,
    AraRuntime,
    Extension,
    Host,
    PluginRegistry,
    SessionStore,
    ui,
)
from ara.core.canvas import (
    A2UIPayload,
    CanvasError,
    ExtensionBinding,
    ThreadSurfaceState,
    TranscriptAnchor,
    apply_rfc6902_patch,
)
from ara.core.server import create_agui_app


# ── Hypothesis Property Suite ────────────────────────────────────────────────

_surface_names = st.from_regex(r"[a-z][a-z0-9_-]{0,12}", fullmatch=True)
_sizes = st.sampled_from(["compact", "normal", "wide"])
_targets = st.sampled_from(["inline", "canvas"])
_text_vals = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-.,!", min_size=1, max_size=40)


def _v1_text(text: str, cid: str = "root") -> dict[str, Any]:
    return {"id": cid, "component": "Text", "text": text}


def _v1_column(texts: list[str]) -> list[dict[str, Any]]:
    ids = [f"t{i}" for i in range(len(texts))]
    return [
        {"id": "root", "component": "Column", "children": ids},
        *[{"id": cid, "component": "Text", "text": t} for cid, t in zip(ids, texts, strict=True)],
    ]


@settings(max_examples=100, derandomize=True)
@given(
    sid=_surface_names,
    title=_text_vals,
    texts=st.lists(_text_vals, min_size=1, max_size=5),
    new_title=_text_vals,
)
def test_property_inline_surfaces_are_strictly_immutable(
    sid: str, title: str, texts: list[str], new_title: str
) -> None:
    """Inline surfaces NEVER mutate content in place; update always fails with `inline_frozen`."""
    comps = _v1_column(texts)
    state = ThreadSurfaceState(thread_id="t-prop")
    state, commit, rec, _ = state.render_surface(
        surface_id=sid,
        target="inline",
        owner_kind="model",
        actor="model",
        title=title,
        components=comps,
    )
    assert commit is not None
    before_hash = to_json(rec.payload.model_dump(mode="json"))

    with pytest.raises(CanvasError) as exc_info:
        state.update_surface(
            surface_ref=sid,
            actor="model",
            expected_content_rev=rec.content_rev,
            title=new_title,
        )
    assert exc_info.value.code == "inline_frozen"
    after_hash = to_json(state.surfaces[rec.instance_id].payload.model_dump(mode="json"))
    assert before_hash == after_hash

    # Recording a user interaction outside frozen payload also preserves content hash & content_rev.
    state2, icommit = state.record_interaction(
        instance_id=rec.instance_id,
        action_id="go",
        label="Go",
        status="sent",
    )
    assert icommit is not None
    assert state2.surfaces[rec.instance_id].content_rev == 1
    assert to_json(state2.surfaces[rec.instance_id].payload.model_dump(mode="json")) == before_hash


@settings(max_examples=100, derandomize=True)
@given(
    ops=st.lists(
        st.one_of(
            st.tuples(st.just("render"), _surface_names, _targets, _sizes, _text_vals),
            st.tuples(st.just("promote"), _surface_names, _sizes),
            st.tuples(st.just("update"), _surface_names, _text_vals),
            st.tuples(st.just("remove"), _surface_names),
        ),
        min_size=1,
        max_size=20,
    )
)
def test_property_layout_order_is_exact_permutation_and_no_canvas_to_inline(ops: list[Any]) -> None:
    """Across arbitrary op sequences, `layout.order` is always a duplicate-free permutation
    of active Canvas `instance_id`s, `canvas_rev` is strictly monotonic, and no surface ever
    transitions from `canvas` back to `inline`."""
    state = ThreadSurfaceState(thread_id="t-seq")
    ever_canvas: set[str] = set()

    for op in ops:
        prev_rev = state.canvas_rev
        try:
            if op[0] == "render":
                _, sid, target, size, title = op
                nxt, commit, rec, _ = state.render_surface(
                    surface_id=sid,
                    target=target,
                    owner_kind="model",
                    actor="model",
                    title=title,
                    components=[_v1_text(title)],
                    size=size,
                )
                state = nxt
                if commit is not None:
                    assert state.canvas_rev == prev_rev + 1
                if rec.placement == "canvas":
                    ever_canvas.add(rec.instance_id)
            elif op[0] == "promote":
                _, sid, size = op
                nxt, commit, rec, _ = state.promote_surface(
                    surface_ref=sid, actor="model", size=size
                )
                state = nxt
                if commit is not None:
                    assert state.canvas_rev == prev_rev + 1
                ever_canvas.add(rec.instance_id)
            elif op[0] == "update":
                _, sid, new_title = op
                active = state.get_active(sid)
                exp_rev = active.content_rev if active else 1
                nxt, commit, _rec = state.update_surface(
                    surface_ref=sid,
                    actor="model",
                    expected_content_rev=exp_rev,
                    title=new_title,
                )
                state = nxt
                assert state.canvas_rev == prev_rev + 1
            elif op[0] == "remove":
                _, sid = op
                nxt, commit, _rec, _undo = state.remove_surface(surface_ref=sid, actor="model")
                state = nxt
                if commit is not None:
                    assert state.canvas_rev == prev_rev + 1
        except CanvasError:
            pass

        # Invariant 1: layout.order has no duplicates and equals exact set of active canvas ids.
        assert len(state.layout.order) == len(set(state.layout.order))
        active_canvas_ids = {
            iid for iid, rec in state.surfaces.items() if rec.placement == "canvas"
        }
        assert set(state.layout.order) == active_canvas_ids

        # Invariant 2: no tile that ever reached Canvas ever returns to inline.
        for iid in ever_canvas:
            if iid in state.surfaces:
                assert state.surfaces[iid].placement != "inline"


@settings(max_examples=100, derandomize=True)
@given(
    prefix=_surface_names,
    local=_surface_names,
)
def test_property_model_cannot_touch_extension_surfaces(prefix: str, local: str) -> None:
    """Model ops never create, update, promote, or remove `:`-namespaced extension surfaces."""
    ext_sid = f"{prefix}:{local}"
    state = ThreadSurfaceState(thread_id="t-ext")
    binding = ExtensionBinding(
        extension_name=prefix,
        runtime_id="rt-1",
        ext_instance_uid="uid-1",
        generation_id=1,
        declared_actions=["run"],
    )

    with pytest.raises(CanvasError) as exc1:
        state.render_surface(
            surface_id=ext_sid,
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Spoof",
            components=[],
        )
    assert exc1.value.code == "reserved_namespace"

    state, _c, rec, _ = state.render_surface(
        surface_id=ext_sid,
        target="canvas",
        owner_kind="extension",
        actor="extension",
        title="Legit",
        components=[_v1_text("ok")],
        extension_binding=binding,
    )

    with pytest.raises(CanvasError) as exc2:
        state.update_surface(surface_ref=ext_sid, actor="model", expected_content_rev=1, title="Hack")
    assert exc2.value.code == "not_owner"

    with pytest.raises(CanvasError) as exc3:
        state.remove_surface(surface_ref=ext_sid, actor="model")
    assert exc3.value.code == "not_owner"


@settings(max_examples=100, derandomize=True)
@given(
    bad_seg=st.sampled_from(["__proto__", "constructor", "prototype"]),
    val=_text_vals,
)
def test_property_rfc6902_blocks_prototype_segments(bad_seg: str, val: str) -> None:
    doc = {"title": "Safe", "components": []}
    with pytest.raises(CanvasError) as exc_info:
        apply_rfc6902_patch(doc, [{"op": "add", "path": f"/{bad_seg}", "value": val}])
    assert exc_info.value.code == "invalid_patch"
    assert doc == {"title": "Safe", "components": []}


# ── Persistence & Turn-N Fork Reconstruction ─────────────────────────────────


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


# ── End-to-End Runtime, Tools, HTTP Endpoints & Reload Hardening ─────────────


def test_runtime_canvas_tools_and_http_lifecycle(tmp_path: Path) -> None:
    """Exercise render (inline & canvas), inline_frozen structured error, promote,
    update by component id, user arrange/user_positioned refusal, dismiss + 10s undo restore,
    and mid-run/idle surface actions over HTTP."""
    tool_outputs: list[dict[str, Any]] = []

    async def stream_fn(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        returns = [
            p
            for m in messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, ToolReturnPart)
        ]
        for r in returns[len(tool_outputs) :]:
            if hasattr(r.content, "model_dump"):
                val = r.content.model_dump()
            elif isinstance(r.content, dict):
                val = r.content
            else:
                val = json.loads(str(r.content))
            tool_outputs.append(val)

        step = len(returns)
        if step == 0:
            # 1. Render inline card
            yield {
                0: DeltaToolCall(
                    name="render_surface",
                    json_args=json.dumps(
                        {
                            "surface_id": "brief",
                            "target": "inline",
                            "title": "Quick Brief",
                            "components": [
                                {"id": "root", "component": "Column", "children": ["t1"]},
                                {"id": "t1", "component": "Text", "text": "v1"},
                            ],
                        }
                    ),
                    tool_call_id="tc-render-inline",
                )
            }
            return
        if step == 1:
            # 2. Attempt illegal update on inline card -> structured error (not ModelRetry!)
            yield {
                0: DeltaToolCall(
                    name="update_surface",
                    json_args=json.dumps(
                        {
                            "surface_id": "brief",
                            "expected_content_rev": 1,
                            "title": "Mutated Inline",
                        }
                    ),
                    tool_call_id="tc-bad-update",
                )
            }
            return
        if step == 2:
            # 3. Promote to Canvas
            yield {
                0: DeltaToolCall(
                    name="promote_surface",
                    json_args=json.dumps({"surface_id": "brief", "size": "wide"}),
                    tool_call_id="tc-promote",
                )
            }
            return
        if step == 3:
            # 4. Update on Canvas by component id
            yield {
                0: DeltaToolCall(
                    name="update_surface",
                    json_args=json.dumps(
                        {
                            "surface_id": "brief",
                            "expected_content_rev": 1,
                            "title": "Live Brief",
                            "components": [{"id": "t1", "component": "Text", "text": "v2 live"}],
                        }
                    ),
                    tool_call_id="tc-update-ok",
                )
            }
            return
        if step == 4:
            # 5. Read canvas inventory
            yield {
                0: DeltaToolCall(
                    name="read_canvas",
                    json_args=json.dumps({}),
                    tool_call_id="tc-read",
                )
            }
            return
        yield "All Canvas operations completed."

    store = SessionStore(tmp_path / "sessions")
    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=stream_fn), name="ara"),
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=True,
    )
    app = create_agui_app(runtime, serve_web=False)

    async def _run() -> None:
        events = [ev async for ev in runtime.stream_run("Build a brief")]
        commits = [
            ev.value
            for ev in events
            if isinstance(ev, CustomEvent) and ev.name == CANVAS_COMMIT_EVENT_NAME
        ]
        assert [c["op"] for c in commits] == ["render", "promote", "update"]
        assert tool_outputs[1]["ok"] is False
        assert tool_outputs[1]["code"] == "inline_frozen"
        assert tool_outputs[2]["ok"] is True
        assert tool_outputs[3]["ok"] is True
        assert tool_outputs[3]["content_rev"] == 2
        assert tool_outputs[4]["total_canvas_tiles"] == 1

        tid = runtime.thread_id
        snap = runtime.get_thread_snapshot(tid)
        assert snap["surfaces"]["canvasRev"] == 3
        instance_id = snap["surfaces"]["layout"]["order"][0]
        rec = snap["surfaces"]["surfaces"][0]
        assert rec["anchor"]["toolCallId"] == "tc-render-inline"
        assert rec["payload"]["title"] == "Live Brief"
        t1_comp = next(c for c in rec["payload"]["components"] if c["id"] == "t1")
        assert t1_comp["text"] == "v2 live"

        # HTTP Canvas routes: arrange (sets userArranged), dismiss + restore (undo), surface-action
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r_get = await client.get(f"/threads/{tid}/surfaces")
            assert r_get.status_code == 200
            assert r_get.json()["canvasRev"] == 3

            r_arr = await client.post(
                f"/threads/{tid}/surfaces/arrange",
                json={"sizes": {instance_id: "compact"}},
            )
            assert r_arr.status_code == 200
            assert r_arr.json()["commit"]["layout"]["userArranged"] is True

            # Model rearrange now rejected with `user_positioned`
            with pytest.raises(CanvasError) as exc_up:
                runtime.get_surface_state(tid).arrange_canvas(actor="model", order=[instance_id])
            assert exc_up.value.code == "user_positioned"

            # User reset-layout clears userArranged
            r_rst = await client.post(f"/threads/{tid}/surfaces/reset-layout", json={})
            assert r_rst.status_code == 200
            assert r_rst.json()["commit"]["layout"]["userArranged"] is False

            # User dismiss + undo restore back to Canvas
            r_del = await client.delete(f"/threads/{tid}/surfaces/{instance_id}")
            assert r_del.status_code == 200
            undo_tok = r_del.json()["undoToken"]
            assert undo_tok
            assert runtime.get_surface_state(tid).active_canvas_records() == []

            r_res = await client.post(
                f"/threads/{tid}/surfaces/{instance_id}/restore",
                json={"undoToken": undo_tok},
            )
            assert r_res.status_code == 200
            assert len(runtime.get_surface_state(tid).active_canvas_records()) == 1

            # Built-in `/plugins` opens directly onto Canvas with revealHint="user"
            plugin_evs = [ev async for ev in runtime.execute_command("/plugins", thread_id=tid)]
            plugin_commits = [
                ev.value
                for ev in plugin_evs
                if isinstance(ev, CustomEvent) and ev.name == CANVAS_COMMIT_EVENT_NAME
            ]
            assert any(
                c["surface"]["surfaceId"] == "ara:plugins"
                and c["surface"]["placement"] == "canvas"
                and c["revealHint"] == "user"
                for c in plugin_commits
            )

        await runtime.aclose()

    asyncio.run(_run())


def test_extension_reload_preserves_untouched_surfaces_and_stales_changed_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reused unchanged extensions keep their Canvas surfaces live across `/reload`;
    changed/reloaded extensions turn `stale=True` and broadcast `op='stale'`."""
    from ara.trust import trust_workspace

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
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


def test_http_surface_action_idle_turn_validation_and_extension_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers C1 (idle model surface action succeeds), C3 (extension handler error surfaces),
    and I9 (thread_id 400 validation, Content-Type 415, GET create_cache=False)."""
    from httpx2 import ASGITransport, AsyncClient
    from ara.core.plugins import Extension, Host
    from ara.core.server import create_agui_app
    from ara.trust import trust_workspace

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    proj = tmp_path / "proj"
    plugins_dir = proj / ".ara" / "plugins"
    plugins_dir.mkdir(parents=True)
    trust_workspace(proj)

    (plugins_dir / "boom.py").write_text(
        """\
from ara.core import Extension, Host, ui

ext = Extension(description="boom")

@ext.command("/boom", "Show boom card")
async def _cmd(host: Host, _arg: str) -> None:
    await host.surface(
        "card",
        title="Boom",
        root=ui.Button(child=ui.Text(text="Fail"), action=ui.Action(event=ui.ActionEvent(name="fail"))),
        target="canvas",
    )

@ext.action("fail")
async def _fail(host: Host, event) -> None:
    raise RuntimeError("kaboom from handler")
""",
        encoding="utf-8",
    )

    seen_prompts: list[str] = []

    async def _stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for msg in messages:
            for part in getattr(msg, "parts", ()):
                content = getattr(part, "content", None)
                if isinstance(content, str):
                    seen_prompts.append(content)
        yield "handled click"

    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=_stream_fn), name="ara"),
        workspace_dir=proj,
        session_store=SessionStore(tmp_path / "sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    app = create_agui_app(runtime, serve_web=False)
    tid = runtime.thread_id

    async def _run() -> None:
        await runtime.start()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # I9: invalid thread_id -> 400
            r_bad_tid = await client.get("/threads/..invalid../surfaces")
            assert r_bad_tid.status_code == 400

            # I9: GET on unknown thread does not populate _thread_surfaces cache
            r_miss = await client.get("/threads/unseen-thread-123/surfaces")
            assert r_miss.status_code == 200
            assert "unseen-thread-123" not in runtime._thread_surfaces

            # I9: missing Content-Type: application/json -> 415
            r_ct = await client.post(
                f"/threads/{tid}/surfaces/reset-layout",
                content="{}",
                headers={"Content-Type": "text/plain"},
            )
            assert r_ct.status_code == 415

            # Seed a model Canvas tile with an interactive button
            st = runtime.get_surface_state(tid)
            st, _c, rec, _ = st.render_surface(
                surface_id="plan",
                target="canvas",
                owner_kind="model",
                actor="model",
                title="Plan",
                components=[
                    {
                        "id": "root",
                        "component": "Button",
                        "child": "btn_txt",
                        "action": {"event": {"name": "approve"}},
                    },
                    {"id": "btn_txt", "component": "Text", "text": "Approve"},
                ],
            )
            runtime._thread_surfaces[tid] = st

            # C1: idle click returns 200 and starts a real detached run (no TypeError on await)
            r_act = await client.post(
                f"/threads/{tid}/surface-action",
                json={
                    "instanceId": rec.instance_id,
                    "surfaceId": "plan",
                    "action": {
                        "name": "approve",
                        "surfaceId": "plan",
                        "sourceComponentId": "root",
                        "timestamp": "2026-01-01T00:00:00Z",
                        "context": {},
                        "userMessage": "Approve",
                    },
                },
            )
            assert r_act.status_code == 200
            body = r_act.json()
            assert body["ok"] is True
            assert body["mode"] == "turn"
            assert body["runId"]

            # Wait for detached task to finish
            task = runtime._detached_run_tasks.get(tid)
            if task is not None:
                await task
            assert any("[[ara:surface-action " in p and "approve" in p for p in seen_prompts)

            # C3: extension handler exception returns 500 and journals error notice
            _ = [ev async for ev in runtime.execute_command("/boom", thread_id=tid)]
            boom_rec = runtime.get_surface_state(tid).get_active("boom:card")
            assert boom_rec is not None
            boom_btn_id = next(
                c["id"] for c in boom_rec.payload.components if c.get("component") == "Button"
            )
            r_boom = await client.post(
                f"/threads/{tid}/surface-action",
                json={
                    "instanceId": boom_rec.instance_id,
                    "surfaceId": "boom:card",
                    "action": {
                        "name": "fail",
                        "surfaceId": "boom:card",
                        "sourceComponentId": boom_btn_id,
                        "timestamp": "2026-01-01T00:00:00Z",
                        "context": {},
                    },
                },
            )
            assert r_boom.status_code == 500
            assert r_boom.json()["ok"] is False
            assert "kaboom from handler" in r_boom.json()["detail"]
            records, _ = runtime.journal_since(after_seq=0, thread_id=tid)
            assert any(
                rec.event.get("name") == "ara.notice"
                and "kaboom from handler" in str(rec.event.get("value"))
                for rec in records
            )

        await runtime.aclose()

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


def test_retired_extension_cannot_render_or_update_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers C5: a retired extension instance cannot overwrite or re-bind surfaces."""
    from ara.core.canvas import CanvasError
    from ara.trust import trust_workspace

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    proj = tmp_path / "proj"
    plugins_dir = proj / ".ara" / "plugins"
    plugins_dir.mkdir(parents=True)
    trust_workspace(proj)

    ext_file = plugins_dir / "oldext.py"
    ext_file.write_text(
        """\
from ara.core import Extension, Host, ui

ext = Extension(description="v1")

@ext.command("/oldext", "Render")
async def _cmd(host: Host, _arg: str) -> None:
    await host.surface("s", title="v1", root=ui.Text(text="v1"), target="canvas")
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
        old_loaded = rt.plugins.current.get("oldext")
        assert old_loaded is not None and old_loaded.host is not None
        old_host = old_loaded.host

        # Modify file and reload -> old_loaded is now retired
        ext_file.write_text(
            ext_file.read_text(encoding="utf-8").replace("v1", "v2"),
            encoding="utf-8",
        )
        await rt.request_reload()

        with pytest.raises(CanvasError) as exc_info:
            await old_host.surface("s", title="Zombie", components=[], target="canvas")
        assert exc_info.value.code == "retired_extension"

        await rt.aclose()

    asyncio.run(_run())


def test_canvas_tool_error_details_preserved_in_result(tmp_path: Path) -> None:
    """Covers I8: SurfaceToolResult preserves current_content_rev and valid_component_ids on errors."""
    rt = AraRuntime(
        Agent(FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(content="ok")])), name="ara"),
        workspace_dir=tmp_path,
        session_store=SessionStore(tmp_path / "sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    tid = rt.thread_id
    cap = rt._build_canvas_capability(tid)

    async def _run() -> None:
        res1, _ = await cap.on_render(
            surface_id="dash",
            target="canvas",
            title="Dash",
            components=[
                {"id": "root", "component": "Column", "children": ["kpi"]},
                {"id": "kpi", "component": "Text", "text": "1"},
            ],
            size="normal",
            after_id=None,
            anchor=None,
            op_id=None,
        )
        assert res1.ok is True

        # Wrong expected_content_rev -> stale_revision with current_content_rev populated
        res_stale, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=99,
            title=None,
            components=[{"id": "kpi", "component": "Text", "text": "2"}],
            remove_component_ids=None,
        )
        assert res_stale.ok is False
        assert res_stale.code == "stale_revision"
        assert res_stale.current_content_rev == 1

        # Unknown component id in remove_component_ids -> component_not_found with valid_component_ids
        res_bad_id, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=1,
            title=None,
            components=None,
            remove_component_ids=["missing"],
        )
        assert res_bad_id.ok is False
        assert res_bad_id.code == "component_not_found"
        assert set(res_bad_id.valid_component_ids) == {"root", "kpi"}

        # A2UI v1.0 reactive data_model_path update + explicit None deletion
        res_dm_set, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=1,
            title=None,
            data_model_path="/count",
            data_model_value=42,
            has_data_model_path=True,
        )
        assert res_dm_set.ok is True
        assert rt.get_surface_state(tid).get_active("dash").payload.data_model == {"count": 42}

        res_dm_del, _ = await cap.on_update(
            surface_id="dash",
            expected_content_rev=2,
            title=None,
            data_model_path="/count",
            data_model_value=None,
            has_data_model_path=True,
        )
        assert res_dm_del.ok is True
        assert rt.get_surface_state(tid).get_active("dash").payload.data_model == {}

        # Invalid Basic Catalog payload returns structured CanvasError (`invalid_payload`)
        res_bad_v1, _ = await cap.on_render(
            surface_id="bad-v1",
            target="canvas",
            title="Bad",
            components=[{"id": "root", "component": "NotACatalogWidget"}],
            size="normal",
            after_id=None,
            anchor=None,
            op_id=None,
        )
        assert res_bad_v1.ok is False
        assert res_bad_v1.code == "invalid_payload"

        await rt.aclose()

    asyncio.run(_run())
