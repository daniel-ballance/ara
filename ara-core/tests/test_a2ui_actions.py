"""Tests for Tier 1 client-side A2UI actions (`Show`, `setData`/`resetData`/etc.)
and Tier 2 sandboxed Monty surface action handlers (code-only, code+prompt, prompt-only)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ara.core.a2ui import build_create_surface
from ara.core.a2ui_catalog import (
    ARA_CATALOG_ID,
    describe_ui_components,
    search_ui_components,
)
from ara.core.canvas import CanvasError, ThreadSurfaceState
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.surface_runtime import (
    MAX_HANDLER_CODE_BYTES,
    SurfaceHandlerError,
    SurfaceHandlerRunner,
    validate_handler_code,
)

QUIZ_HANDLER_CODE = """
KEY = {"q1": "a", "q2": "b"}

def handle_action(action, state, context):
    if action == "score":
        ans = state.get("answers", {})
        hits = sum(1 for q, right in KEY.items() if ans.get(q) == [right])
        return {
            "data_model": {**state, "scored": True, "score": hits, "summary": f"{hits}/2"},
            "message": f"Scored {hits}/2",
        }
    if action == "reset":
        return {
            "data_model": {"answers": {"q1": [], "q2": []}, "scored": False, "score": 0, "summary": ""},
            "message": "Quiz reset",
        }
    if action == "explain":
        ans = state.get("answers", {})
        return {
            "data_model": {**state, "explained": True},
            "message": "Asking Ara to explain...",
            "prompt": f"Explain why the user got answers={ans}",
        }
    return None
"""


def _quiz_components() -> list[dict[str, Any]]:
    return [
        {"id": "root", "component": "Column", "children": ["q1", "btns", "res_gate"]},
        {
            "id": "q1",
            "component": "ChoicePicker",
            "label": "Question 1",
            "variant": "mutuallyExclusive",
            "value": {"@path": "/answers/q1"},
            "options": [
                {"label": "Option A", "value": "a"},
                {"label": "Option B", "value": "b"},
            ],
        },
        {"id": "btns", "component": "Row", "children": ["btn_score", "btn_reset", "btn_explain", "btn_ask"]},
        {"id": "lbl_score", "component": "Text", "text": "Score"},
        {
            "id": "btn_score",
            "component": "Button",
            "child": "lbl_score",
            "variant": "primary",
            "action": {"event": {"name": "score", "context": {}}},
        },
        {"id": "lbl_reset", "component": "Text", "text": "Reset"},
        {
            "id": "btn_reset",
            "component": "Button",
            "child": "lbl_reset",
            "action": {"event": {"name": "reset", "context": {}}},
        },
        {"id": "lbl_explain", "component": "Text", "text": "Explain"},
        {
            "id": "btn_explain",
            "component": "Button",
            "child": "lbl_explain",
            "action": {"event": {"name": "explain", "context": {}}},
        },
        {"id": "lbl_ask", "component": "Text", "text": "Ask anything"},
        {
            "id": "btn_ask",
            "component": "Button",
            "child": "lbl_ask",
            "action": {"event": {"name": "freeform_ask", "context": {"topic": "q1"}}},
        },
        {
            "id": "res_gate",
            "component": "Show",
            "when": {"@path": "/scored"},
            "child": "res_txt",
            "fallback": "hint_txt",
        },
        {"id": "res_txt", "component": "Text", "text": {"@path": "/summary"}},
        {"id": "hint_txt", "component": "Text", "text": "Submit to see your score."},
    ]


def test_tier1_show_and_client_action_functions_validate_in_ara_catalog() -> None:
    op = build_create_surface(
        "interactive-wizard",
        components=[
            {"id": "root", "component": "Column", "children": ["step_gate", "btn_next", "btn_reset"]},
            {
                "id": "step_gate",
                "component": "Show",
                "when": {"@call": "eq", "args": {"a": {"@path": "/step"}, "b": 2}},
                "child": "step2",
                "fallback": "step1",
            },
            {"id": "step1", "component": "Text", "text": "Step 1"},
            {"id": "step2", "component": "Text", "text": "Step 2"},
            {"id": "lbl_next", "component": "Text", "text": "Next"},
            {
                "id": "btn_next",
                "component": "Button",
                "child": "lbl_next",
                "action": {
                    "functionCall": {
                        "@call": "batch",
                        "args": {
                            "calls": [
                                {"@call": "setData", "args": {"path": "/step", "value": 2}},
                                {"@call": "toggleData", "args": {"path": "/touched"}},
                                {"@call": "mergeData", "args": {"values": {"note": "moved"}}},
                            ]
                        },
                    }
                },
            },
            {"id": "lbl_reset", "component": "Text", "text": "Reset"},
            {
                "id": "btn_reset",
                "component": "Button",
                "child": "lbl_reset",
                "action": {"functionCall": {"@call": "resetData", "args": {}}},
            },
        ],
        data_model={"step": 1, "touched": False},
        validate=True,
    )
    assert op["createSurface"]["catalogId"] == ARA_CATALOG_ID

    matches = search_ui_components("conditional show hide").matches
    assert any(m.name == "Show" for m in matches)
    described = describe_ui_components(["Show"]).components
    assert len(described) == 1
    assert set(described[0].props.keys()) >= {"when", "child", "fallback"}


def test_show_fallback_cycle_is_rejected_by_topology_validator() -> None:
    from ara.core.a2ui import validate_surface_topology

    cyclic = [
        {"id": "root", "component": "Show", "when": False, "child": "ok", "fallback": "wrap"},
        {"id": "wrap", "component": "Column", "children": ["root"]},
        {"id": "ok", "component": "Text", "text": "OK"},
    ]
    with pytest.raises(ValueError, match="cycle"):
        validate_surface_topology(cyclic)
    with pytest.raises(ValueError, match="Circular|cycle"):
        build_create_surface("bad-show", components=cyclic, validate=True)


def test_validate_handler_code_rejects_bad_inputs() -> None:
    assert validate_handler_code("def handle_action(action, state, context):\n    return None\n")
    assert validate_handler_code("def handle_action(*args):\n    return None\n")

    with pytest.raises(SurfaceHandlerError, match="non-empty"):
        validate_handler_code("   ")
    with pytest.raises(SurfaceHandlerError, match="syntax"):
        validate_handler_code("def handle_action(a, b, c):\n    return [")
    with pytest.raises(SurfaceHandlerError, match="top-level"):
        validate_handler_code("x = 1")
    with pytest.raises(SurfaceHandlerError, match="synchronous"):
        validate_handler_code("async def handle_action(a, b, c):\n    return None")
    with pytest.raises(SurfaceHandlerError, match="3 positional"):
        validate_handler_code("def handle_action(action):\n    return None")
    with pytest.raises(SurfaceHandlerError, match="exceeds maximum"):
        validate_handler_code("def handle_action(a, b, c):\n    return None\n" + "#" * (MAX_HANDLER_CODE_BYTES + 10))


def test_surface_handler_runner_blocks_os_io() -> None:
    async def _run() -> None:
        runner = SurfaceHandlerRunner()
        try:
            with pytest.raises(SurfaceHandlerError):
                await runner.execute(
                    "def handle_action(action, state, context):\n    return {'message': open('/etc/passwd').read()}\n",
                    action="pwn",
                    state={},
                    context={},
                )
        finally:
            await runner.aclose()

    asyncio.run(_run())


def test_canvas_wire_omits_handler_code_and_preserves_initial_data_model() -> None:
    st = ThreadSurfaceState(thread_id="t1")
    st, commit, rec, _ = st.render_surface(
        surface_id="quiz",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_quiz_components(),
        data_model={"answers": {"q1": [], "q2": []}, "scored": False, "score": 0, "summary": ""},
        handler_code=QUIZ_HANDLER_CODE,
    )
    assert commit is not None
    wire = commit.to_wire_value()["surface"]
    assert "handlerCode" not in wire["payload"]
    assert wire["payload"]["hasHandlers"] is True
    assert wire["payload"]["initialDataModel"]["scored"] is False

    # Updating data_model preserves initial_data_model and handler_code
    st, upd_commit, _ = st.update_surface(
        surface_ref=rec.instance_id,
        actor="user",
        data_model={"answers": {"q1": ["a"], "q2": ["b"]}, "scored": True, "score": 2, "summary": "2/2"},
    )
    upd_wire = upd_commit.to_wire_value()["surface"]
    assert upd_wire["payload"]["dataModel"]["scored"] is True
    assert upd_wire["payload"]["initialDataModel"]["scored"] is False
    assert upd_wire["payload"]["hasHandlers"] is True
    assert "handlerCode" not in upd_wire["payload"]

    # Invalid handler_code is rejected at render time
    with pytest.raises(CanvasError) as err:
        st.render_surface(
            surface_id="bad",
            target="canvas",
            owner_kind="model",
            actor="model",
            components=[{"id": "root", "component": "Text", "text": "hi"}],
            handler_code="def wrong_name(): pass",
        )
    assert err.value.code == "invalid_handler_code"


def test_dispatch_model_surface_action_three_modes_and_inline_immutability(tmp_path: Path) -> None:
    async def _run() -> None:
        model_calls: list[str] = []

        def _fake_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            last = messages[-1]
            model_calls.append(str(last))
            return ModelResponse(parts=[TextPart(content="Agent follow-up complete.")])

        async def _fake_stream(messages: list[ModelMessage], _info: AgentInfo):
            last = messages[-1]
            model_calls.append(str(last))
            yield "Agent follow-up complete."

        agent = Agent(FunctionModel(_fake_model, stream_function=_fake_stream))
        runtime = AraRuntime(agent, workspace_dir=tmp_path, allow_extensions=False)
        app = create_agui_app(runtime, serve_web=False)
        try:
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
                tid = "thread-quiz"
                # 1) Render Canvas quiz with Monty handler_code
                st = runtime.get_surface_state(tid)
                next_st, commit, rec, _ = st.render_surface(
                    surface_id="quiz",
                    target="canvas",
                    owner_kind="model",
                    actor="model",
                    components=_quiz_components(),
                    data_model={"answers": {"q1": [], "q2": []}, "scored": False, "score": 0, "summary": ""},
                    handler_code=QUIZ_HANDLER_CODE,
                )
                await runtime._commit_surface_state(tid, next_st, commit, via_active_stream=False)

                # Mode 1: Code only ("score") -> 0 LLM calls, Canvas updated atomically
                resp_score = await client.post(
                    f"/threads/{tid}/surface-action",
                    json={
                        "instanceId": rec.instance_id,
                        "surfaceId": "quiz",
                        "dataModel": {"answers": {"q1": ["a"], "q2": ["b"]}, "scored": False},
                        "action": {
                            "name": "score",
                            "surfaceId": "quiz",
                            "sourceComponentId": "btn_score",
                            "timestamp": "2026-12-05T00:00:00Z",
                            "context": {},
                        },
                    },
                )
                assert resp_score.status_code == 200, resp_score.text
                body_score = resp_score.json()
                assert body_score["mode"] == "code"
                assert body_score["message"] == "Scored 2/2"
                assert model_calls == []
                updated = runtime.get_surface_state(tid).get_active(rec.instance_id)
                assert updated is not None
                assert updated.content_rev == 2
                assert updated.payload.data_model["scored"] is True
                assert updated.payload.data_model["summary"] == "2/2"

                # Mode 1b: Code only ("reset") -> resets back to initial blank answers, still 0 LLM calls
                resp_reset = await client.post(
                    f"/threads/{tid}/surface-action",
                    json={
                        "instanceId": rec.instance_id,
                        "surfaceId": "quiz",
                        "dataModel": updated.payload.data_model,
                        "action": {
                            "name": "reset",
                            "surfaceId": "quiz",
                            "sourceComponentId": "btn_reset",
                            "timestamp": "2026-12-05T00:00:01Z",
                            "context": {},
                        },
                    },
                )
                assert resp_reset.status_code == 200, resp_reset.text
                assert resp_reset.json()["mode"] == "code"
                assert model_calls == []
                reset_rec = runtime.get_surface_state(tid).get_active(rec.instance_id)
                assert reset_rec is not None
                assert reset_rec.content_rev == 3
                assert reset_rec.payload.data_model["scored"] is False

                # Mode 2: Code + Prompt ("explain") -> mutates Canvas first AND starts agent turn
                resp_explain = await client.post(
                    f"/threads/{tid}/surface-action",
                    json={
                        "instanceId": rec.instance_id,
                        "surfaceId": "quiz",
                        "dataModel": {"answers": {"q1": ["a"], "q2": ["a"]}, "scored": True},
                        "action": {
                            "name": "explain",
                            "surfaceId": "quiz",
                            "sourceComponentId": "btn_explain",
                            "timestamp": "2026-12-05T00:00:02Z",
                            "context": {},
                        },
                    },
                )
                assert resp_explain.status_code == 200, resp_explain.text
                body_explain = resp_explain.json()
                assert body_explain["mode"] == "code+prompt"
                assert body_explain["message"] == "Asking Ara to explain..."
                assert body_explain.get("runId")
                explained_rec = runtime.get_surface_state(tid).get_active(rec.instance_id)
                assert explained_rec is not None
                assert explained_rec.payload.data_model["explained"] is True
                # Wait for detached run task to finish
                task = runtime._detached_run_tasks.get(tid)
                if task is not None:
                    await task
                assert len(model_calls) == 1
                assert "Explain why the user got" in model_calls[0]

                # Mode 3: Prompt only ("freeform_ask" returns None in handle_action) -> normal turn
                resp_ask = await client.post(
                    f"/threads/{tid}/surface-action",
                    json={
                        "instanceId": rec.instance_id,
                        "surfaceId": "quiz",
                        "action": {
                            "name": "freeform_ask",
                            "surfaceId": "quiz",
                            "sourceComponentId": "btn_ask",
                            "timestamp": "2026-12-05T00:00:03Z",
                            "context": {"topic": "q1"},
                        },
                    },
                )
                assert resp_ask.status_code == 200, resp_ask.text
                assert resp_ask.json()["mode"] == "turn"
                task2 = runtime._detached_run_tasks.get(tid)
                if task2 is not None:
                    await task2
                assert len(model_calls) == 2

                # Inline surface immutability: code handler returns local dataModel without mutating server record
                st_now = runtime.get_surface_state(tid)
                st_inline, inline_commit, inline_rec, _ = st_now.render_surface(
                    surface_id="inline-quiz",
                    target="inline",
                    owner_kind="model",
                    actor="model",
                    components=_quiz_components(),
                    data_model={"answers": {"q1": [], "q2": []}, "scored": False, "score": 0, "summary": ""},
                    handler_code=QUIZ_HANDLER_CODE,
                )
                await runtime._commit_surface_state(tid, st_inline, inline_commit, via_active_stream=False)
                resp_inline = await client.post(
                    f"/threads/{tid}/surface-action",
                    json={
                        "instanceId": inline_rec.instance_id,
                        "surfaceId": "inline-quiz",
                        "dataModel": {"answers": {"q1": ["a"], "q2": ["b"]}, "scored": False},
                        "action": {
                            "name": "score",
                            "surfaceId": "inline-quiz",
                            "sourceComponentId": "btn_score",
                            "timestamp": "2026-12-05T00:00:04Z",
                            "context": {},
                        },
                    },
                )
                assert resp_inline.status_code == 200, resp_inline.text
                body_inline = resp_inline.json()
                assert body_inline["mode"] == "code"
                assert body_inline["dataModel"]["summary"] == "2/2"
                # Server record stayed strictly immutable (content_rev == 1, scored == False)
                frozen = runtime.get_surface_state(tid).get_active(inline_rec.instance_id)
                assert frozen is not None
                assert frozen.content_rev == 1
                assert frozen.payload.data_model["scored"] is False
        finally:
            await runtime.aclose()

    asyncio.run(_run())


def test_describe_ui_components_unwraps_all_basic_catalog_enums_and_types() -> None:
    from ara.core.a2ui_catalog import _COMPONENT_DOCS

    res = describe_ui_components([d.name for d in _COMPONENT_DOCS])
    assert res.ok
    assert res.unknown == []
    by_name = {c.name: c for c in res.components}
    for comp in res.components:
        for prop_name, spec in comp.props.items():
            assert spec and spec != {"required": True}, f"Empty prop spec for {comp.name}.{prop_name}"

    assert by_name["Button"].props["variant"]["enum"] == ["default", "primary", "borderless"]
    assert set(by_name["Text"].props["variant"]["enum"]) == {"body", "caption"}
    assert "smallFeature" in by_name["Image"].props["variant"]["enum"]
    assert "cover" in by_name["Image"].props["fit"]["enum"]
    assert set(by_name["ChoicePicker"].props["variant"]["enum"]) == {"multipleSelection", "mutuallyExclusive"}
    assert by_name["ChoicePicker"].props["value"]["type"] == "array<string> | DataBinding"
    assert "label" in by_name["ChoicePicker"].props["options"]["items"]
    assert by_name["DateTimeInput"].props["min"]["type"] == "DynamicString"


def test_test_surface_action_dry_run_validates_without_mutating_canvas(tmp_path: Path) -> None:
    async def _run() -> None:
        agent = Agent(FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart("ok")])))
        runtime = AraRuntime(agent, workspace_dir=tmp_path, allow_extensions=False)
        try:
            tid = "thread-dryrun"
            st = runtime.get_surface_state(tid)
            next_st, commit, rec, _ = st.render_surface(
                surface_id="quiz",
                target="canvas",
                owner_kind="model",
                actor="model",
                components=_quiz_components(),
                data_model={"answers": {"q1": [], "q2": []}, "scored": False, "score": 0, "summary": ""},
                handler_code=QUIZ_HANDLER_CODE,
            )
            await runtime._commit_surface_state(tid, next_st, commit, via_active_stream=False)

            cap = runtime._build_canvas_capability(tid)
            assert cap.on_test_action is not None

            # Dry-run code-only action
            r_score = await cap.on_test_action(
                surface_id="quiz",
                action="score",
                state={"answers": {"q1": ["a"], "q2": ["b"]}, "scored": False},
            )
            assert r_score.ok and r_score.mode == "code" and r_score.handled and r_score.valid_update
            assert r_score.data_model is not None and r_score.data_model["summary"] == "2/2"

            # Dry-run code+prompt action
            r_explain = await cap.on_test_action(
                surface_id="quiz",
                action="explain",
                state={"answers": {"q1": ["a"], "q2": ["a"]}, "scored": True},
            )
            assert r_explain.ok and r_explain.mode == "code+prompt" and r_explain.prompt

            # Dry-run fallthrough prompt-only action
            r_ask = await cap.on_test_action(surface_id="quiz", action="freeform_ask")
            assert r_ask.ok and r_ask.mode == "prompt" and not r_ask.handled

            # Live Canvas surface MUST remain untouched at content_rev == 1
            live = runtime.get_surface_state(tid).get_active(rec.instance_id)
            assert live is not None
            assert live.content_rev == 1
            assert live.payload.data_model["scored"] is False

            # Dry-run catches invalid component patches returned by a buggy handler
            bad_st = runtime.get_surface_state(tid)
            bad_next, bad_commit, _, _ = bad_st.render_surface(
                surface_id="bad_patch",
                target="canvas",
                owner_kind="model",
                actor="model",
                components=[{"id": "root", "component": "Text", "text": "hi"}],
                handler_code=(
                    "def handle_action(action, state, context):\n"
                    "    return {'components': [{'id': 'bad-id', 'component': 'Text', 'text': 'nope'}]}\n"
                ),
            )
            await runtime._commit_surface_state(tid, bad_next, bad_commit, via_active_stream=False)
            r_bad = await cap.on_test_action(surface_id="bad_patch", action="go")
            assert not r_bad.ok and not r_bad.valid_update and r_bad.error
        finally:
            await runtime.aclose()

    asyncio.run(_run())
