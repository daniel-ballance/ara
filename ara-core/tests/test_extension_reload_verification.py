"""Live-replay regression tests for `ExtensionReload.tla` safety invariants.

Each test replays a TLA+ counterexample discovered against commit `03bc335`
using real `asyncio.Event` suspension gates inside `@ext.lifespan` handlers
(no instant mocks).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from ara.core.plugins import Extension, PluginRegistry
from ara.core.session import AraRuntime
from ara.trust import trust_workspace


def _make_runtime(
    ws: Path,
    *,
    plugins: PluginRegistry | None = None,
) -> AraRuntime:
    return AraRuntime(
        Agent(TestModel(custom_output_text="ok"), name="ara"),
        workspace_dir=ws,
        plugins=plugins,
    )


def test_shared_extension_not_stopped_while_older_generation_leased(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replays `NoActiveLifespanStopped`: Gen 2 retiring must not stop E1 while Gen 1 is leased."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    ws = tmp_path / "ws"
    pdir = ws / ".ara" / "plugins"
    pdir.mkdir(parents=True)
    trust_workspace(ws)

    shared_log = ws / "shared.log"
    (pdir / "shared.py").write_text(
        f"""
from contextlib import asynccontextmanager
from pathlib import Path
from ara.core.plugins import Extension

LOG = Path({str(shared_log)!r})
ext = Extension(description="shared v1")

@ext.lifespan
@asynccontextmanager
async def _ls(host):
    LOG.open("a").write("start:v1\\n")
    try:
        yield "v1"
    finally:
        LOG.open("a").write("stop:v1\\n")
""",
        encoding="utf-8",
    )
    (pdir / "other.py").write_text(
        'from ara.core.plugins import Extension\next = Extension(description="other v1")\n',
        encoding="utf-8",
    )

    async def _run() -> None:
        rt = _make_runtime(ws)
        await rt.start()
        gen1 = rt.plugins.current
        gen1.acquire()  # Active turn holds Gen 1.

        # Reload 1: change only `other.py` -> `shared` v1 warmly reused in Gen 2.
        (pdir / "other.py").write_text(
            'from ara.core.plugins import Extension\next = Extension(description="other v2")\n',
            encoding="utf-8",
        )
        await rt.request_reload()
        gen2 = rt.plugins.current
        assert gen2.get("shared") is gen1.get("shared")

        # Reload 2: replace `shared.py` -> Gen 2 (refcount 0) retires immediately.
        (pdir / "shared.py").write_text(
            f"""
from contextlib import asynccontextmanager
from pathlib import Path
from ara.core.plugins import Extension

LOG = Path({str(shared_log)!r})
ext = Extension(description="shared v2")

@ext.lifespan
@asynccontextmanager
async def _ls(host):
    LOG.open("a").write("start:v2\\n")
    try:
        yield "v2"
    finally:
        LOG.open("a").write("stop:v2\\n")
""",
            encoding="utf-8",
        )
        await rt.request_reload()
        await asyncio.sleep(0.05)

        # Gen 1 is still leased: shared v1 MUST still be running!
        assert "stop:v1" not in shared_log.read_text(encoding="utf-8")

        # Once Gen 1 releases its lease, shared v1 must cleanly stop (no leak).
        gen1.release()
        for _ in range(40):
            if "stop:v1" in shared_log.read_text(encoding="utf-8"):
                break
            await asyncio.sleep(0.02)
        assert "stop:v1" in shared_log.read_text(encoding="utf-8")

        await rt.aclose()
        assert "stop:v2" in shared_log.read_text(encoding="utf-8")

    asyncio.run(_run())


def test_aclose_cancels_inflight_start_and_reload_with_no_orphan_lifespan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replays `NoOrphanLifespanAfterClose`: in-flight start/reload must never leave live lifespans after aclose."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    ws = tmp_path / "ws"
    ws.mkdir()
    trust_workspace(ws)

    async def _run() -> None:
        gate_entered = asyncio.Event()
        gate_proceed = asyncio.Event()
        live = {"alive": 0}

        ext_slow = Extension(name="slow", description="slow")

        @ext_slow.lifespan
        @asynccontextmanager
        async def _slow_ls(host):
            live["alive"] += 1
            gate_entered.set()
            try:
                await gate_proceed.wait()
                yield "slow"
            finally:
                live["alive"] -= 1

        reg = PluginRegistry(
            workspace_dir=ws,
            builtins=[ext_slow],
            load_entry_points=False,
            allow_project_code=False,
        )
        rt = _make_runtime(ws, plugins=reg)

        start_task = asyncio.create_task(rt.start())
        await gate_entered.wait()
        assert live["alive"] == 1

        # Close while start() is suspended inside LifespanHandle.start().
        await rt.aclose()
        gate_proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await start_task

        assert live["alive"] == 0

        # Post-close reload is a safe no-op that starts nothing.
        res = await rt.request_reload()
        assert res.loaded == []
        assert live["alive"] == 0

    asyncio.run(_run())


def test_concurrent_start_and_reload_never_leaks_initial_lifespan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replays `NoDoubleStartOnSameExtension` / loser cleanup on concurrent start() + request_reload()."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    ws = tmp_path / "ws"
    ws.mkdir()
    trust_workspace(ws)

    async def _run() -> None:
        gate_first = asyncio.Event()
        gate_go = asyncio.Event()
        counts = {"started": 0, "alive": 0}

        ext_dup = Extension(name="dup", description="dup")

        @ext_dup.lifespan
        @asynccontextmanager
        async def _dup_ls(host):
            counts["started"] += 1
            counts["alive"] += 1
            if counts["started"] == 1:
                gate_first.set()
                try:
                    await gate_go.wait()
                    yield "v1"
                finally:
                    counts["alive"] -= 1
            else:
                try:
                    yield "v2"
                finally:
                    counts["alive"] -= 1

        reg = PluginRegistry(
            workspace_dir=ws,
            builtins=[ext_dup],
            load_entry_points=False,
            allow_project_code=False,
        )
        rt = _make_runtime(ws, plugins=reg)

        t_start = asyncio.create_task(rt.start())
        await gate_first.wait()

        # Reload runs and commits Gen 2 while initial start() is paused in Gen 1.
        await rt.request_reload()
        assert rt.plugins.current.generation_id == 2

        # Resume initial start(): it must detect it lost the race and stop its Gen 1 lifespan!
        gate_go.set()
        await t_start
        await asyncio.sleep(0.02)

        assert counts["alive"] == 1  # Only Gen 2's lifespan remains alive!
        await rt.aclose()
        assert counts["alive"] == 0

    asyncio.run(_run())


def test_losing_concurrent_reload_never_clobbers_reused_host_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replays `ValidHostGenerationBinding`: losing reload must not break A2UI actions with 409."""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "cfg"))
    ws = tmp_path / "ws"
    ws.mkdir()
    trust_workspace(ws)

    async def _run() -> None:
        ext_shared = Extension(name="shared", description="shared")
        pings: list[str] = []

        @ext_shared.action("ping")
        async def _ping(host, action):
            pings.append(action.surface_id)
            await host.notify("pong")

        reg = PluginRegistry(
            workspace_dir=ws,
            builtins=[ext_shared],
            load_entry_points=False,
            allow_project_code=False,
        )
        rt = _make_runtime(ws, plugins=reg)
        await rt.start()
        shared_loaded = rt.plugins.current.get("shared")
        assert shared_loaded is not None and shared_loaded.started

        orig_start_gen = rt._start_generation
        r1_paused = asyncio.Event()
        r1_resume = asyncio.Event()
        calls = 0

        async def gated_start_gen(gen):
            nonlocal calls
            calls += 1
            if calls == 1:
                r1_paused.set()
                await r1_resume.wait()
            return await orig_start_gen(gen)

        rt._start_generation = gated_start_gen  # type: ignore[method-assign]
        t_r1 = asyncio.create_task(rt.request_reload())
        await r1_paused.wait()

        # r2 commits Gen 3 first.
        await rt.request_reload()
        assert rt.plugins.current.generation_id == 3

        # r1 resumes and loses commit — must NOT overwrite shared_loaded.host._generation_id to 2!
        r1_resume.set()
        await t_r1

        assert shared_loaded.host is not None
        assert shared_loaded.host._generation_id == rt.plugins.current.generation_id == 3

        from ara.core.a2ui import ui

        sid = await shared_loaded.host.surface("panel", root=ui.Card(child=ui.Button(
            child=ui.Text(text="Test"), action=ui.Action(event=ui.ActionEvent(name="ping")),
        )))
        record = rt.get_surface_state(rt.thread_id).get_active(sid)
        button_id = next(iter(record.extension_binding.button_actions))
        events = [ev async for ev in rt.dispatch_action(sid, "ping", source_component_id=button_id)]
        assert pings == ["shared:panel"]
        assert events
        await rt.aclose()

    asyncio.run(_run())


@pytest.mark.anyio
async def test_canvas_reload_admission_fork_and_cancelled_reconciliation(tmp_path, monkeypatch) -> None:
    from ara.core import ui
    from ara.core.canvas import CanvasError

    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    plugin_dir = tmp_path / ".ara" / "plugins"
    plugin_dir.mkdir(parents=True)
    trust_workspace(tmp_path)
    plugin = plugin_dir / "replaced.py"
    source = """
from ara.core import Extension

ext = Extension(description="first")

@ext.action("ping")
async def ping(host, event):
    pass
"""
    plugin.write_text(source)
    warm = Extension(name="warm")
    seen = []

    @warm.action("ping")
    async def ping(host, event):
        seen.append(event.surface_id)

    registry = PluginRegistry(workspace_dir=tmp_path, builtins=[warm], load_entry_points=False)
    runtime = _make_runtime(tmp_path, plugins=registry)
    await runtime.start()
    tid = runtime.thread_id
    warm_host = runtime.plugins.current.get("warm").host
    retired_host = runtime.plugins.current.get("replaced").host
    root = ui.Card(child=ui.Button(
        child=ui.Text(text="Ping"), action=ui.Action(event=ui.ActionEvent(name="ping")),
    ))
    entered, resume, reconciled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = runtime._reconcile_surfaces_after_reload

    async def gate():
        entered.set()
        await resume.wait()
        await original()
        reconciled.set()

    monkeypatch.setattr(runtime, "_reconcile_surfaces_after_reload", gate)
    try:
        await warm_host.surface("tile", root=root, target="canvas")
        await retired_host.surface("tile", root=root, target="canvas")
        await retired_host.surface("stale", root=root, target="canvas")
        before = runtime.get_surface_state(tid)
        warm_button = next(iter(before.get_active("warm:tile").extension_binding.button_actions))
        retired_button = next(iter(before.get_active("replaced:tile").extension_binding.button_actions))
        fork = before.fork_for_thread("child")
        runtime._thread_surfaces["child"] = fork

        plugin.write_text(source.replace("first", "second"))
        reload_task = asyncio.create_task(runtime.request_reload())
        await asyncio.wait_for(entered.wait(), 5)
        assert runtime.get_surface_state(tid).get_active("warm:tile").extension_binding.generation_id < runtime.plugins.current.generation_id
        assert [event async for event in runtime.dispatch_action(
            "warm:tile", "ping", source_component_id=warm_button,
        )]
        assert seen == ["warm:tile"]
        with pytest.raises(LookupError):
            runtime.verify_action("replaced:tile", "ping", source_component_id=retired_button)
        with pytest.raises(LookupError):
            runtime.verify_action("warm:tile", "ping", source_component_id=warm_button, thread_id="child")

        reload_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reload_task
        resume.set()
        await asyncio.wait_for(reconciled.wait(), 5)
        assert runtime.get_surface_state(tid).get_active("replaced:tile").stale
        assert runtime.get_surface_state("child").get_active("warm:tile").stale
        assert runtime.get_surface_state("child").get_active("warm:tile").extension_binding is None

        replacement = runtime.plugins.current.get("replaced").host
        await replacement.surface("tile", root=root, target="canvas")
        with pytest.raises(CanvasError) as rejected:
            await retired_host.delete_surface("tile")
        assert rejected.value.code == "retired_extension"
        assert not runtime.get_surface_state(tid).get_active("replaced:tile").stale
        await replacement.delete_surface("stale")
        assert runtime.get_surface_state(tid).get_active("replaced:stale") is None
        await warm_host.surface("tile", root=root, target="canvas", thread_id="child")
        assert not runtime.get_surface_state("child").get_active("warm:tile").stale
    finally:
        resume.set()
        await runtime.aclose()
