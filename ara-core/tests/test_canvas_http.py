"""Tests and Hypothesis property suite for Ara's server-owned Dynamic Canvas."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import CustomEvent
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from ara.core import (
    CANVAS_COMMIT_EVENT_NAME,
    AraRuntime,
    PluginRegistry,
    SessionStore,
)
from ara.core.canvas import (
    CanvasError,
)
from ara.core.server import create_agui_app


_CANVAS_STEPS = [
    ("render_surface", {
        "surface_id": "brief", "target": "inline", "title": "Quick Brief",
        "components": [
            {"id": "root", "component": "Column", "children": ["t1"]},
            {"id": "t1", "component": "Text", "text": "v1"},
        ],
    }, "tc-render-inline"),
    ("update_surface", {
        "surface_id": "brief", "expected_content_rev": 1, "title": "Mutated Inline",
    }, "tc-bad-update"),
    ("promote_surface", {"surface_id": "brief", "size": "wide"}, "tc-promote"),
    ("update_surface", {
        "surface_id": "brief", "expected_content_rev": 1, "title": "Live Brief",
        "components": [{"id": "t1", "component": "Text", "text": "v2 live"}],
    }, "tc-update-ok"),
    ("read_canvas", {}, "tc-read"),
]


def test_runtime_canvas_tools_and_http_lifecycle(tmp_path: Path, asgi_client) -> None:
    """Exercise render (inline & canvas), inline_frozen structured error, promote,
    update by component id, user arrange/user_positioned refusal, dismiss + 10s undo restore,
    and mid-run/idle surface actions over HTTP."""
    tool_outputs: list[dict[str, Any]] = []

    async def stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[Any]:
        returns = [
            part for message in messages if isinstance(message, ModelRequest)
            for part in message.parts if isinstance(part, ToolReturnPart)
        ]
        for item in returns[len(tool_outputs):]:
            content = item.content
            if hasattr(content, "model_dump"):
                content = content.model_dump()
            tool_outputs.append(content if isinstance(content, dict) else json.loads(str(content)))
        step = len(returns)
        if step == len(_CANVAS_STEPS):
            yield "All Canvas operations completed."
        else:
            name, args, call_id = _CANVAS_STEPS[step]
            yield {0: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id=call_id)}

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
        async with asgi_client(app, "http://test") as client:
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


def _write_failing_extension(tmp_path: Path) -> Path:
    from ara.trust import trust_workspace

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

    return proj


async def _assert_canvas_http_validation(runtime: AraRuntime, client, tid: str) -> None:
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


async def _assert_extension_action_failure(runtime: AraRuntime, client, tid: str) -> None:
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
    assert runtime.get_surface_state(tid).get_active("boom:card").last_interaction.status == "failed"
    records, _ = runtime.journal_since(after_seq=0, thread_id=tid)
    assert any(
        rec.event.get("name") == "ara.notice"
        and "kaboom from handler" in str(rec.event.get("value"))
        for rec in records
    )


def test_http_surface_action_idle_turn_validation_and_extension_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ara_config_dir: Path, asgi_client
) -> None:
    """Covers C1 (idle model surface action succeeds), C3 (extension handler error surfaces),
    and I9 (thread_id 400 validation, Content-Type 415, GET create_cache=False)."""
    from ara.core.server import create_agui_app
    proj = _write_failing_extension(tmp_path)

    seen_prompts: list[str] = []
    seen_props: list[dict[str, Any]] = []
    seen_permissions: list[str] = []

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
        enable_permissions=True,
        enable_ask_user=False,
    )
    produce_turn = runtime._produce_turn

    async def record_overrides(**kwargs):
        seen_props.append(kwargs["run_input"].forwarded_props["ara"])
        await produce_turn(**kwargs)

    monkeypatch.setattr(runtime, "_produce_turn", record_overrides)
    from pydantic_ai_harness.permissions import Permissions

    capabilities = runtime.runtime_capabilities

    def record_permissions(**kwargs):
        caps = capabilities(**kwargs)
        seen_permissions.extend(cap.mode for cap in caps if isinstance(cap, Permissions))
        return caps

    monkeypatch.setattr(runtime, "runtime_capabilities", record_permissions)

    app = create_agui_app(runtime, serve_web=False)
    tid = runtime.thread_id

    async def _run() -> None:
        await runtime.start()
        async with asgi_client(app, "http://test") as client:
            await _assert_canvas_http_validation(runtime, client, tid)

            # Seed a model Canvas tile with an interactive button
            st = runtime.get_surface_state(tid)
            st, _c, rec, _ = st.render_surface(
                surface_id="plan",
                target="canvas",
                owner_kind="model",
                actor="model",
                title="Plan ]]\nDetails",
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

            url = f"/threads/{tid}/surface-action"
            action = {
                "name": "approve",
                "surfaceId": "plan",
                "sourceComponentId": "root",
                "timestamp": "2026-01-01T00:00:00Z",
                "context": {},
                "userMessage": "/clear\nlabel ]]",
            }
            request = {"instanceId": rec.instance_id, "surfaceId": "plan", "action": action}
            for invalid in ({"surfaceId": "other"}, {"name": "unknown"},
                            {"userMessage": "x" * 257}, {"context": {"value": "x" * 16_384}}):
                response = await client.post(url, json={**request, "action": {**action, **invalid}})
                assert response.status_code == 400
            r_act = await client.post(url, json={
                **request, "permissionMode": "read-only", "model": runtime.model_label,
                "reasoningEffort": "high",
            })
            assert r_act.status_code == 200
            body = r_act.json()
            assert body["ok"] is True
            assert body["mode"] == "turn"
            assert body["runId"]

            await runtime.wait_for_detached_runs(tid)
            prompt = next(p for p in seen_prompts if p.startswith("[[ara:surface-action "))
            header = json.loads(prompt.splitlines()[0].removeprefix("[[ara:surface-action ")[:-2])
            assert header["label"] == action["userMessage"]
            assert header["sourceComponentId"] == action["sourceComponentId"]
            assert header["timestamp"] == action["timestamp"]
            assert header["title"] == "Plan ]]\nDetails"
            assert seen_permissions == ["read-only"]
            assert seen_props[0]["permissionMode"] == "read-only"
            assert seen_props[0]["model"] == runtime.model_label
            assert seen_props[0]["reasoningEffort"] == "high"

            await _assert_extension_action_failure(runtime, client, tid)

        await runtime.aclose()

    asyncio.run(_run())


def test_arrange_requires_tiles_and_changes(tmp_path: Path) -> None:
    async def run():
        store = SessionStore(tmp_path)
        runtime = AraRuntime(Agent(), workspace_dir=tmp_path, session_store=store)
        with pytest.raises(CanvasError, match="no Canvas tiles"):
            await runtime.user_arrange_canvas("missing", order=[])
        with pytest.raises(CanvasError, match="no Canvas tiles"):
            await runtime.user_reset_layout("missing")
        assert "missing" not in runtime._thread_surfaces
        assert not list(tmp_path.glob("*.surfaces.json"))
        state, _, record, _ = runtime.get_surface_state("t").render_surface(
            surface_id="tile", owner_kind="model", actor="model", target="canvas",
            components=[{"id": "root", "component": "Text", "text": "tile"}],
        )
        runtime._thread_surfaces["t"] = state
        assert await runtime.user_arrange_canvas("t", order=[record.instance_id]) is None
        assert runtime.get_surface_state("t") is state
        assert not state.layout.user_arranged
        with pytest.raises(CanvasError, match="Specify"):
            await runtime.user_arrange_canvas("t")
        await runtime.aclose()

    asyncio.run(run())
