"""Event-gated replays of Canvas tool admission and completion races."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastmcp import FastMCP
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from ara.core.canvas import A2UIPayload
from ara.core.canvas.binding_spec import ToolBinding
from ara.core.codrive.policy import ConfirmationStore
from ara.core.mcp_plugin import MCPServerConfig, create_mcp_extension
from ara.core.mcp_toolset import PersistentMCPToolset, make_direct_run_ctx
from ara.core.plugins import PluginRegistry
from ara.core.protocol import CANVAS_ACTIVITY_EVENT_NAME
from ara.core.server import create_agui_app
from ara.core.sessions import SessionStore
from ara.core.session import AraRuntime
from ara.telemetry import reset_thread_id_context, set_thread_id_context
from ara.trust import trust_workspace


def _extension(*servers: FastMCP):
    return create_mcp_extension([
        MCPServerConfig(
            name=f"server-{index}", server=server, enable_skills=False, enable_resources_prompts=False,
            enable_elicitation=False,
        )
        for index, server in enumerate(servers)
    ])


def _runtime(path: Path, *servers: FastMCP, sessions: bool = False) -> AraRuntime:
    trust_workspace(path)
    return AraRuntime(
        Agent(TestModel()), workspace_dir=path,
        plugins=PluginRegistry(workspace_dir=path, builtins=[_extension(*servers)], load_entry_points=False),
        session_store=SessionStore(path / "sessions") if sessions else None,
    )


async def _mount(runtime: AraRuntime, bindings: dict[str, ToolBinding], *, name: str = "tile") -> str:
    actions = [{"id": "root", "component": "Column", "children": list(bindings)}]
    for action in bindings:
        actions.extend([
            {"id": action, "component": "Button", "child": f"{action}_text", "action": {"event": {"name": action}}},
            {"id": f"{action}_text", "component": "Text", "text": action},
        ])
    thread = runtime.thread_id
    state, commit, record, _ = runtime.get_surface_state(thread).render_surface(
        surface_id=name, owner_kind="model", actor="model", target="canvas",
        components=actions, tool_bindings=bindings,
        data_model={"form": {"input": "stored"}, "rows": [{"result": "initial", "loading": False}], "notes": "initial"},
    )
    await runtime._commit_surface_state(thread, state, commit)
    return record.instance_id


def _data(runtime: AraRuntime, instance_id: str) -> dict[str, Any]:
    record = runtime.get_surface_state(runtime.thread_id).get_active(instance_id)
    assert record is not None and isinstance(record.payload, A2UIPayload)
    return record.payload.data_model


async def _click(runtime: AraRuntime, instance_id: str, action: str = "run", **kwargs: Any):
    return await runtime.dispatch_model_surface_action(
        runtime.thread_id, instance_id, action, source_component_id=action, **kwargs,
    )


def _token(result: dict[str, Any]) -> str:
    assert result["code"] == "confirmation_required"
    assert result["confirmation"]["expiresAt"]
    return result["confirmation"]["confirmationToken"]


def _binding(**overrides: Any) -> ToolBinding:
    return ToolBinding(**{
        "tool": "server-0:operate", "input_map": {"arg": "/form/input"},
        "result_path": "/rows/0/result", "loading_path": "/rows/0/loading", **overrides,
    })


async def _start_agent_call(runtime: AraRuntime) -> asyncio.Task[Any]:
    await runtime.start()
    state = runtime._active_mcp_state()
    conn, exposed_name, tool, _ = await state.resolve_tool("server-0:operate")
    context = set_thread_id_context(runtime.thread_id)
    try:
        return asyncio.create_task(PersistentMCPToolset(conn, state).call_tool(
            exposed_name, {"arg": "agent"}, make_direct_run_ctx(), tool,
        ))
    finally:
        reset_thread_id_context(context)


@pytest.mark.anyio
async def test_confirmation_is_single_use_bound_to_revision_args_and_generation(
    tmp_path: Path, ara_config_dir: Path,
) -> None:
    mcp = FastMCP("approval")
    invocations: list[str] = []

    @mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True})
    async def operate(arg: str) -> str:
        invocations.append(arg)
        return arg

    runtime = _runtime(tmp_path, mcp)
    now = 0.0
    runtime._canvas_bindings._confirmations = ConfirmationStore(clock=lambda: now)
    try:
        iid = await _mount(runtime, {"run": _binding(confirm=False)})
        draft = {"form": {"input": "draft"}}
        original = _token(await _click(runtime, iid, data_model=draft))
        assert original not in str(runtime.get_surface_state(runtime.thread_id).to_client_projection())
        assert original not in str(runtime.journal_since(after_seq=0, thread_id=runtime.thread_id))
        changed = _token(await _click(
            runtime, iid, confirmation_token=original, data_model={"form": {"input": "changed"}},
        ))
        assert changed != original and invocations == []
        # Token-only approval uses the stored draft even though the server form differs.
        assert (await _click(runtime, iid, confirmation_token=original))["ok"]
        assert invocations == ["draft"]
        assert _token(await _click(runtime, iid, confirmation_token=original)) != original

        expired = _token(await _click(runtime, iid))
        now += 120
        replacement = _token(await _click(runtime, iid, confirmation_token=expired))
        assert replacement != expired and invocations == ["draft"]
        await runtime.user_patch_surface_data(runtime.thread_id, iid, patch={"/form/input": "new revision"})
        refreshed = _token(await _click(runtime, iid, confirmation_token=replacement))
        await runtime.request_reload()
        assert _token(await _click(runtime, iid, confirmation_token=refreshed)) != refreshed
        assert invocations == ["draft"]
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_http_confirmation_resubmits_context_without_data_model(
    tmp_path: Path, ara_config_dir: Path, asgi_client,
) -> None:
    mcp = FastMCP("draft")
    invocations = []

    @mcp.tool
    async def operate(arg: str, context_arg: str) -> str:
        invocations.append((arg, context_arg))
        return arg

    runtime = _runtime(tmp_path, mcp)
    try:
        iid = await _mount(runtime, {"run": _binding(confirm_message="Continue?")})
        request = {"instanceId": iid, "actionId": "run", "sourceComponentId": "run"}
        context = {"context_arg": "approved context"}
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            url = f"/threads/{runtime.thread_id}/surface-action"
            issued = (await client.post(url, json={
                **request, "payload": context, "dataModel": {"form": {"input": "local draft"}},
            })).json()
            token = _token(issued)
            assert issued["confirmation"]["destructive"] is True
            assert issued["confirmation"]["reason"] == "Destructive action: Continue?"
            redemption = {**request, "confirmationToken": token}
            conflicting = (await client.post(url, json={
                **redemption, "payload": {"context_arg": "changed"},
            })).json()
            assert _token(conflicting) != token
            assert invocations == []
            approved = (await client.post(url, json={**redemption, "payload": context})).json()
            assert approved["ok"]
            assert invocations == [("local draft", "approved context")]
    finally:
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("edit", ["remove", "prompt", "replace", "dismiss"])
async def test_confirmation_never_falls_through_after_binding_changes(
    edit: str, tmp_path: Path, ara_config_dir: Path, asgi_client,
) -> None:
    mcp = FastMCP("stale")
    invoked = []

    @mcp.tool(annotations={"destructiveHint": True})
    async def operate(arg: str) -> str:
        invoked.append(arg)
        return arg

    @mcp.tool(annotations={"readOnlyHint": True})
    async def replacement() -> str:
        invoked.append("replacement")
        return "replacement"

    runtime = _runtime(tmp_path, mcp)
    try:
        iid = await _mount(runtime, {"run": _binding()})
        token = _token(await _click(runtime, iid))
        if edit == "dismiss":
            await runtime.user_dismiss_surface(runtime.thread_id, iid)
        else:
            state, commit, _ = runtime.get_surface_state(runtime.thread_id).update_surface(
                surface_ref=iid, actor="model",
                tool_bindings={"run": {"tool": "server-0:replacement"}} if edit == "replace" else {},
                handler_code=(
                    "def handle_action(action, state, context):\n    return {'message': 'ran handler'}"
                    if edit == "remove" else None
                ),
            )
            await runtime._commit_surface_state(runtime.thread_id, state, commit)
        request = {"instanceId": iid, "actionId": "run", "sourceComponentId": "run"}
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            url = f"/threads/{runtime.thread_id}/surface-action"
            for confirmation in ({"confirmationToken": token}, {"confirmed": True}):
                response = await client.post(url, json={**request, **confirmation})
                assert response.status_code == 200
                body = response.json()
                assert body["ok"] is False
                if edit == "replace":
                    assert _token(body) != token
                    assert body["confirmation"]["tool"] == "replacement"
                else:
                    assert body["code"] == "stale_confirmation"
        assert invoked == []
        assert runtime.thread_status(runtime.thread_id) == "idle"
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_dismissed_during_tool_resolution_aborts_before_invocation(
    tmp_path: Path, ara_config_dir: Path,
) -> None:
    mcp = FastMCP("dismiss")
    invoked = False

    @mcp.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        nonlocal invoked
        invoked = True
        return arg

    runtime = _runtime(tmp_path, mcp)
    entered, release = asyncio.Event(), asyncio.Event()
    original = runtime._canvas_bindings._resolve

    async def gated_resolution(name: str):
        resolved = await original(name)
        entered.set()
        await release.wait()
        return resolved

    runtime._canvas_bindings._resolve = gated_resolution
    try:
        iid = await _mount(runtime, {"run": _binding()})
        task = asyncio.create_task(_click(runtime, iid))
        await asyncio.wait_for(entered.wait(), 5)
        await runtime.user_dismiss_surface(runtime.thread_id, iid)
        release.set()
        with pytest.raises(LookupError, match="no longer active"):
            await task
        assert not invoked
    finally:
        release.set()
        await runtime.aclose()


@pytest.mark.anyio
async def test_slow_on_load_cannot_clobber_newer_results_loading_or_concurrent_edits(
    tmp_path: Path, ara_config_dir: Path,
) -> None:
    mcp = FastMCP("non-clobber")
    old_entered, old_release, new_entered, new_release = (asyncio.Event() for _ in range(4))

    @mcp.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        entered, release = (old_entered, old_release) if arg == "stored" else (new_entered, new_release)
        entered.set()
        await release.wait()
        return arg

    runtime = _runtime(tmp_path, mcp)
    try:
        iid = await _mount(runtime, {"run": _binding(on_load=True)})
        old = asyncio.create_task(runtime._canvas_bindings.hydrate_on_load(runtime.thread_id, [iid]))
        await asyncio.wait_for(old_entered.wait(), 5)
        await runtime.user_patch_surface_data(runtime.thread_id, iid, patch={"/notes": "draft"})
        latest = asyncio.create_task(_click(runtime, iid, data_model={"form": {"input": "latest"}}))
        await asyncio.wait_for(new_entered.wait(), 5)

        old_release.set()
        await asyncio.wait_for(old, 5)
        assert _data(runtime, iid)["rows"] == [{"result": "initial", "loading": True}]
        new_release.set()
        assert (await asyncio.wait_for(latest, 5))["ok"]
        assert _data(runtime, iid) == {
            "form": {"input": "stored"}, "notes": "draft",
            "rows": [{"result": "latest", "loading": False}],
        }
    finally:
        old_release.set()
        new_release.set()
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("actor", ["agent", "human"])
async def test_cancelled_calls_clear_loading_without_result_success_or_refresh(
    actor: str, tmp_path: Path, ara_config_dir: Path,
) -> None:
    mcp = FastMCP("cancellation")
    entered, release = asyncio.Event(), asyncio.Event()
    refreshed = asyncio.Event()

    @mcp.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        entered.set()
        await release.wait()
        return arg

    @mcp.tool(annotations={"readOnlyHint": True})
    async def refresh() -> str:
        refreshed.set()
        return "refreshed"

    runtime = _runtime(tmp_path, mcp)
    phases = []
    runtime.add_event_listener(lambda event: phases.append(event.value["phase"])
                               if getattr(event, "name", None) == CANVAS_ACTIVITY_EVENT_NAME else None)
    try:
        iid = await _mount(runtime, {
            "run": _binding(),
            "refresh": ToolBinding(tool="server-0:refresh", refresh_on=["server-0:operate"], result_path="/notes"),
        })
        if actor == "agent":
            task = await _start_agent_call(runtime)
        else:
            task = asyncio.create_task(_click(runtime, iid))

        await asyncio.wait_for(entered.wait(), 5)
        assert _data(runtime, iid)["rows"][0]["loading"] is True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _data(runtime, iid)["rows"] == [{"result": "initial", "loading": False}]
        assert phases == ["running", "cancelled"]
        assert not refreshed.is_set()
        assert _data(runtime, iid)["notes"] == "initial"
    finally:
        release.set()
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(("actor", "persist_result"), [("human", True), ("agent", True), ("human", False)])
async def test_cancellation_during_durable_result_write_keeps_committed_activity(
    actor: str, persist_result: bool, tmp_path: Path, ara_config_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp = FastMCP("commit-boundary")
    commit_entered = asyncio.Event()
    release_write = Event()
    loop = asyncio.get_running_loop()

    @mcp.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        return f"result:{arg}"

    runtime = _runtime(tmp_path, mcp, sessions=True)
    phases: dict[str, list[str]] = {}

    def record_activity(event) -> None:
        if getattr(event, "name", None) == CANVAS_ACTIVITY_EVENT_NAME:
            phases.setdefault(event.value["instanceId"], []).append(event.value["phase"])

    runtime.add_event_listener(record_activity)
    store = runtime._session_store
    assert store is not None
    persist = store.save_surfaces

    def gated_persist(state):
        has_result = any(
            isinstance(tile.payload, A2UIPayload) and tile.payload.data_model["rows"][0]["result"].startswith("result:")
            for tile in state.active_canvas_records()
        )
        if has_result and not release_write.is_set():
            loop.call_soon_threadsafe(commit_entered.set)
            assert release_write.wait(timeout=5)
            if not persist_result:
                raise OSError("result sidecar write failed")
        return persist(state)

    monkeypatch.setattr(store, "save_surfaces", gated_persist)
    try:
        first = await _mount(runtime, {"run": _binding()}, name="first")
        if actor == "agent":
            second = await _mount(runtime, {"run": _binding()}, name="second")
            task = await _start_agent_call(runtime)
        else:
            second = None
            task = asyncio.create_task(_click(runtime, first))
        await asyncio.wait_for(commit_entered.wait(), 5)
        assert phases == {iid: ["running"] for iid in (first, second) if iid is not None}
        assert task.cancel()
        await asyncio.sleep(0)
        release_write.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        assert phases[first] == ["running", "completed" if persist_result else "cancelled"]
        result = ("result:agent" if actor == "agent" else "result:stored") if persist_result else "initial"
        assert _data(runtime, first)["rows"] == [{"result": result, "loading": False}]
        disk = SessionStore(tmp_path / "sessions").load_surfaces(runtime.thread_id)
        assert disk.surfaces[first].payload.data_model == _data(runtime, first)
        if second is not None:
            assert phases[second] == ["running", "cancelled"]
            assert _data(runtime, second)["rows"] == [{"result": "initial", "loading": False}]
    finally:
        release_write.set()
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("automatic", [False, True])
async def test_shutdown_drains_direct_calls_before_stopping_pinned_mcp_generation(
    automatic: bool, tmp_path: Path, ara_config_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp = FastMCP("shutdown")
    tool_entered = asyncio.Event()
    cleanup_entered = asyncio.Event()
    release_cleanup = asyncio.Event()

    @mcp.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        tool_entered.set()
        await asyncio.Future()
        return arg

    runtime = _runtime(tmp_path, mcp)
    resolve = runtime._canvas_bindings._resolve

    async def gated_resolution(name: str):
        tool = await resolve(name)
        assert tool is not None and tool.handle is not None

        async def gated_call(args, thread_id):
            try:
                return await tool.handle(args, thread_id)
            finally:
                cleanup_entered.set()
                await release_cleanup.wait()

        return replace(tool, handle=gated_call)

    monkeypatch.setattr(runtime._canvas_bindings, "_resolve", gated_resolution)
    shutdown = None
    try:
        iid = await _mount(runtime, {"run": _binding(on_load=automatic)})
        operation = (
            runtime._canvas_bindings.hydrate_on_load(runtime.thread_id, [iid]) if automatic else _click(runtime, iid)
        )
        call = asyncio.create_task(operation)
        await asyncio.wait_for(tool_entered.wait(), 5)
        generation = runtime.plugins.current
        mcp_state = runtime._active_mcp_state()
        connection = mcp_state.connections["server-0"]
        shutdown = asyncio.create_task(runtime.aclose())
        await asyncio.wait_for(cleanup_entered.wait(), 5)
        assert not shutdown.done() and generation.refcount == 1 and connection.connected
        release_cleanup.set()
        await asyncio.wait_for(shutdown, 5)
        assert generation.refcount == 0 and not connection.connected
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(call, 5)
    finally:
        release_cleanup.set()
        if shutdown is None:
            await runtime.aclose()
        else:
            await asyncio.gather(shutdown, return_exceptions=True)


@pytest.mark.anyio
async def test_admitted_handle_stays_leased_during_real_reload(
    tmp_path: Path, ara_config_dir: Path,
) -> None:
    original, replacement = FastMCP("old"), FastMCP("replacement")
    pinned, release = asyncio.Event(), asyncio.Event()
    executions = []

    @original.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        executions.append("original")
        return f"original:{arg}"

    @replacement.tool(name="operate", annotations={"readOnlyHint": True})
    async def new_handler(arg: str) -> str:
        executions.append("replacement")
        return f"replacement:{arg}"

    runtime = _runtime(tmp_path, original)
    resolve = runtime._canvas_bindings._resolve

    async def gated_handle(name: str):
        info = await resolve(name)
        original_handle = info.handle

        async def after_admission(args: dict, thread_id: str):
            pinned.set()
            await release.wait()
            return await original_handle(args, thread_id)

        return replace(info, handle=after_admission)

    runtime._canvas_bindings._resolve = gated_handle
    try:
        iid = await _mount(runtime, {"run": _binding()})
        task = asyncio.create_task(_click(runtime, iid))
        await asyncio.wait_for(pinned.wait(), 5)
        old = runtime.plugins.current
        core = next(extension for extension in runtime.plugins.builtins if extension.name == "ara")
        runtime.plugins.set_builtins([core, _extension(replacement)])
        await runtime.request_reload()
        assert old.retired and old.refcount == 1
        release.set()
        assert (await asyncio.wait_for(task, 5))["ok"]
        assert executions == ["original"]
        assert _data(runtime, iid)["rows"][0]["result"] == "original:stored"
        assert (await _click(runtime, iid))["ok"]
        assert executions == ["original", "replacement"]
    finally:
        release.set()
        await runtime.aclose()


@pytest.mark.anyio
async def test_automatic_jobs_share_four_slots_and_skip_explicit_confirmation(
    tmp_path: Path, ara_config_dir: Path,
) -> None:
    mcp = FastMCP("hydrate")
    saturated, release = asyncio.Event(), asyncio.Event()
    started: list[str] = []
    active = 0
    peak = 0

    @mcp.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        nonlocal active, peak
        started.append(arg)
        active += 1
        peak = max(peak, active)
        if active == 4:
            saturated.set()
        try:
            await release.wait()
            return arg
        finally:
            active -= 1

    runtime = _runtime(tmp_path, mcp)
    try:
        bindings = {
            f"action_{index}": _binding(
                on_load=True, confirm=index == 7, static_args={"arg": str(index)},
                result_path=f"/results/action_{index}", loading_path=None,
            )
            for index in range(8)
        }
        iid = await _mount(runtime, bindings)
        job = asyncio.create_task(runtime._canvas_bindings.hydrate_on_load(runtime.thread_id, [iid]))
        await asyncio.wait_for(saturated.wait(), 5)
        assert len(started) == 4
        release.set()
        await asyncio.wait_for(job, 5)
        assert sorted(started) == list("0123456")
        assert peak == 4
        assert _data(runtime, iid)["results"] == {f"action_{index}": str(index) for index in range(7)}
    finally:
        release.set()
        await runtime.aclose()


@pytest.mark.anyio
async def test_ambiguous_mutation_requires_canonical_tool_name(tmp_path: Path, ara_config_dir: Path) -> None:
    left, right = FastMCP("left"), FastMCP("right")

    async def operate(arg: str) -> str:
        return arg

    left.tool(operate)
    right.tool(operate)
    runtime = _runtime(tmp_path, left, right)
    try:
        iid = await _mount(runtime, {"run": _binding(tool="operate"), "qualified": _binding()})
        with pytest.raises(ValueError, match="Ambiguous MCP tool"):
            await _click(runtime, iid)
        challenge = await _click(runtime, iid, "qualified")
        assert challenge["confirmation"]["server"] == "server-0"
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_refresh_burst_coalesces_to_one_trailing_run(tmp_path: Path, ara_config_dir: Path) -> None:
    mcp = FastMCP("refresh")
    first, release, settled = (asyncio.Event() for _ in range(3))
    calls = 0

    @mcp.tool(annotations={"readOnlyHint": True})
    async def operate(arg: str) -> str:
        calls_before = calls
        assert arg == "stored"
        return str(calls_before)

    @mcp.tool(annotations={"readOnlyHint": True})
    async def refresh() -> int:
        nonlocal calls
        calls += 1
        sequence = calls
        if sequence == 1:
            first.set()
            await release.wait()
        return sequence

    runtime = _runtime(tmp_path, mcp)
    try:
        iid = await _mount(runtime, {
            "run": _binding(result_path=None, loading_path=None),
            "refresh": ToolBinding(tool="server-0:refresh", refresh_on=["server-0:operate"], result_path="/notes"),
        })

        def observe(_event: Any) -> None:
            if _data(runtime, iid)["notes"] == 2:
                settled.set()

        runtime.add_event_listener(observe)
        assert (await _click(runtime, iid))["ok"]
        await asyncio.wait_for(first.wait(), 5)
        for _ in range(5):
            assert (await _click(runtime, iid))["ok"]
        assert calls == 1
        release.set()
        await asyncio.wait_for(settled.wait(), 5)
        assert calls == 2
    finally:
        release.set()
        await runtime.aclose()
