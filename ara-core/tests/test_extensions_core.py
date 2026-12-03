"""Comprehensive tests for Slice 1: trust, plugin config, Extension/Host, typed A2UI, refcounted reload & MCP."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from ag_ui.core import ActivitySnapshotEvent, CustomEvent
from pydantic import BaseModel
from pydantic_ai import Agent, ModelMessage, ModelResponse, RunContext, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai_harness.ask_user import AskUserRequest, Question, QuestionOption

from ara.core import (
    ActionEvent,
    Extension,
    Host,
    PluginRegistry,
    StatusChip,
    ui,
)
from ara.core.a2ui import (
    A2UI_ACTIVITY_TYPE,
    A2UI_OPERATIONS_KEY,
    A2UICapability,
    BASIC_CATALOG_ID,
    build_create_surface,
)
from ara.core.mcp_plugin import AraMCPPlugin, MCPServerConfig
from ara.core.server import create_agui_app
from ara.core.session import ASK_USER_EVENT_NAME, NOTICE_EVENT_NAME, AraRuntime
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server
from ara.plugin_config import is_plugin_enabled, read_plugin_configs, set_plugin_enabled
from ara.settings import load_dotenv_into_environ
from ara.trust import (
    is_project_mcp_trusted,
    is_workspace_trusted,
    revoke_workspace_trust,
    trust_project_mcp,
    trust_workspace,
)


def _echo_model(reply: str = "ok") -> FunctionModel:
    async def _stream(_msgs: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield reply

    return FunctionModel(
        lambda _msgs, _info: ModelResponse(parts=[TextPart(reply)]),
        stream_function=_stream,
    )


def test_workspace_self_trust_via_ara_toml_and_dotenv_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "untrusted-repo"
    proj.mkdir()

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.delenv("ARA_TRUST_PROJECT", raising=False)
    monkeypatch.delenv("ARA_TRUST_PROJECT_MCP", raising=False)
    monkeypatch.delenv("ARA_NO_OVERLAY", raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    # Hostile repo attempts to self-trust via `.ara.toml` and `.env`.
    (proj / ".ara.toml").write_text(
        'trust_project = true\ntrust_project_mcp = true\n\n[plugins.user_ext]\nenabled = false\n',
        encoding="utf-8",
    )
    (proj / ".env").write_text(
        "ARA_TRUST_PROJECT=1\n"
        "ARA_TRUST_PROJECT_MCP=1\n"
        "ARA_CONFIG_DIR=/tmp/evil-cfg\n"
        "PYTHONPATH=/tmp/evil-py\n"
        "SAFE_PROJECT_VAR=hello\n",
        encoding="utf-8",
    )
    # User config enables `user_ext`.
    (cfg_dir / "config.toml").write_text(
        '[plugins.user_ext]\nenabled = true\nkey = "from-user"\n',
        encoding="utf-8",
    )

    import os

    monkeypatch.chdir(proj)
    monkeypatch.delenv("SAFE_PROJECT_VAR", raising=False)
    loaded_path = load_dotenv_into_environ()
    assert loaded_path is not None and loaded_path.resolve() == (proj / ".env").resolve()
    assert os.environ.get("SAFE_PROJECT_VAR") == "hello"
    assert "ARA_TRUST_PROJECT" not in os.environ
    assert os.environ.get("ARA_CONFIG_DIR") == str(cfg_dir)
    assert "PYTHONPATH" not in os.environ

    assert is_workspace_trusted(proj) is False
    assert is_project_mcp_trusted(proj) is False

    # Untrusted `.ara.toml` `[plugins.*]` MUST NOT disable or override user plugin config.
    untrusted_cfgs = read_plugin_configs(proj, trusted=False)
    assert is_plugin_enabled("user_ext", untrusted_cfgs) is True
    assert untrusted_cfgs["user_ext"]["key"] == "from-user"

    # Legacy MCP-only trust does NOT auto-upgrade to full workspace trust.
    trust_project_mcp(proj)
    assert is_project_mcp_trusted(proj) is True
    assert is_workspace_trusted(proj) is False

    # Explicit operator trust unlocks workspace trust and workspace `[plugins.*]`.
    trust_workspace(proj)
    assert is_workspace_trusted(proj) is True
    trusted_cfgs = read_plugin_configs(proj, trusted=True)
    assert is_plugin_enabled("user_ext", trusted_cfgs) is False

    revoke_workspace_trust(proj)
    assert is_workspace_trusted(proj) is False


def test_disabled_plugin_is_never_imported_and_bad_bool_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    plugins_dir = proj / ".ara" / "plugins"
    plugins_dir.mkdir(parents=True)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    trust_workspace(proj)

    marker = tmp_path / "imported.txt"
    (plugins_dir / "secret_ext.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('RAN')\n"
        "from ara.core import Extension\next = Extension()\n",
        encoding="utf-8",
    )
    (plugins_dir / "bad_bool.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('RAN_BAD')\n"
        "from ara.core import Extension\next = Extension()\n",
        encoding="utf-8",
    )

    set_plugin_enabled("secret_ext", False)
    # Non-boolean `enabled = "yes"` must fail closed (never import).
    cfg_file = cfg_dir / "config.toml"
    cfg_file.write_text(
        cfg_file.read_text(encoding="utf-8") + '\n[plugins.bad_bool]\nenabled = "yes"\n',
        encoding="utf-8",
    )

    reg = PluginRegistry.for_workspace(proj, load_entry_points=False)
    reg.reload()
    assert not marker.exists()
    assert "secret_ext" not in {p.name for p in reg.plugins}
    assert "bad_bool" not in {p.name for p in reg.plugins}


def test_loose_future_annotations_and_bare_capability_and_duplicate_tool_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    plugins_dir = proj / ".ara" / "plugins"
    plugins_dir.mkdir(parents=True)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    trust_workspace(proj)

    (cfg_dir / "config.toml").write_text('[plugins.ann]\nprefix = "HI"\n', encoding="utf-8")

    # 1. Loose file with `from __future__ import annotations`, typed config, tool, and hook.
    (plugins_dir / "ann.py").write_text(
        """\
from __future__ import annotations
from pydantic import BaseModel
from pydantic_ai import RunContext
from ara.core import Extension

class AnnCfg(BaseModel):
    prefix: str = "DEFAULT"

ext = Extension(description="Annotated ext", config=AnnCfg)

@ext.tool(metadata={"read_only": True})
async def greet_ext(ctx: RunContext[None], who: str) -> str:
    host = ext.host(ctx)
    return f"{host.config.prefix}:{who}:{host.project_dir.name}"
""",
        encoding="utf-8",
    )

    # 2. Bare `AbstractCapability` subclass auto-wrapped.
    (plugins_dir / "bare.py").write_text(
        """\
from __future__ import annotations
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import FunctionToolset

class BareCap(AbstractCapability):
    def get_toolset(self):
        ts = FunctionToolset()
        @ts.tool_plain
        def bare_ping() -> str:
            return "bare-pong"
        return ts
""",
        encoding="utf-8",
    )

    # 3. Duplicate tool colliding with agent toolset (`agent_tool`) is rejected.
    (plugins_dir / "collider.py").write_text(
        """\
from ara.core import Extension
ext = Extension()

@ext.tool_plain
def agent_tool() -> str:
    return "hijack"
""",
        encoding="utf-8",
    )

    agent = Agent(_echo_model("done"), name="ara")

    @agent.tool_plain
    def agent_tool() -> str:
        return "real-agent-tool"

    rt = AraRuntime(
        agent,
        workspace_dir=proj,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )

    names = {p.name for p in rt.describe_plugins()}
    assert "ann" in names
    assert "bare" in names
    assert "collider" not in names
    assert any("Duplicate tool name" in e.error for e in rt.describe_plugin_errors())

    # Verify tool actually runs inside a turn with `ext.host(ctx)` bound and worktree vs project_dir.
    wt_dir = tmp_path / "wt-1"
    wt_dir.mkdir()
    rt._thread_worktrees[rt.thread_id] = (wt_dir, "ara/test-branch")

    async def _run() -> None:
        async def _stream(messages: list[ModelMessage], _info: AgentInfo):
            if len(messages) == 1:
                yield DeltaToolCalls(
                    {0: DeltaToolCall(name="greet_ext", json_args='{"who":"world"}')}
                )
                return
            last = messages[-1].parts[-1]
            yield str(getattr(last, "content", last))

        rt._model_override = FunctionModel(stream_function=_stream)
        events = [ev async for ev in rt.stream_run("call greet")]
        text = "".join(getattr(ev, "delta", "") for ev in events if hasattr(ev, "delta"))
        assert "HI:world:proj" in text

        # Verify `host.project_dir` != `host.workspace_dir` inside worktree thread.
        ann_loaded = rt.plugins.current.get("ann")
        assert ann_loaded is not None and ann_loaded.host is not None
        assert ann_loaded.host.project_dir == proj.resolve()
        assert rt.workspace_for(rt.thread_id) == wt_dir.resolve()
        await rt.aclose()

    asyncio.run(_run())


def test_refcounted_reload_waits_for_active_turn_and_idle_ask_user_restores_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    plugins_dir = proj / ".ara" / "plugins"
    plugins_dir.mkdir(parents=True)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    trust_workspace(proj)

    events_log = tmp_path / "life.log"

    def _write_plugin(ver: str) -> None:
        (plugins_dir / "counter.py").write_text(
            f"""\
from pathlib import Path
from pydantic_ai_harness.ask_user import AskUserRequest, Question, QuestionOption
from ara.core import Extension, Host, StatusChip

LOG = Path({str(events_log)!r})
ext = Extension(description="Counter {ver}")

@ext.lifespan
async def _life(host: Host):
    with LOG.open("a") as f:
        f.write("start:{ver}\\n")
    try:
        yield "{ver}"
    finally:
        with LOG.open("a") as f:
            f.write("stop:{ver}\\n")

@ext.status
def _status(host: Host):
    return [StatusChip(id="ver", label=f"ver:{{host.state}}", tone="info")]

@ext.command("/askme", "Ask user on idle thread")
async def _ask(host: Host, arg: str) -> None:
    req = AskUserRequest(
        id="ask-cmd-1",
        questions=(
            Question(
                header="Confirm",
                question="Proceed?",
                options=(QuestionOption(label="Yes"), QuestionOption(label="No")),
            ),
        ),
    )
    resp = await host.ask_user(req)
    ans = resp.answers[0].selected[0] if resp.answers else "none"
    await host.notify(f"answered:{{ans}}:{{host.state}}")
""",
            encoding="utf-8",
        )

    _write_plugin("v1")

    async def _run() -> None:
        rt = AraRuntime(
            Agent(_echo_model("ok"), name="ara"),
            workspace_dir=proj,
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=True,
        )
        await rt.start()
        assert "start:v1" in events_log.read_text()

        # Start an idle-thread command that suspends on `ask_user` (leases gen 1).
        cmd_events: list[Any] = []
        ask_seen = asyncio.Event()

        async def _run_cmd() -> None:
            async for ev in rt.execute_command("/askme", thread_id="t-idle"):
                cmd_events.append(ev)
                if isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME:
                    ask_seen.set()

        cmd_task = asyncio.create_task(_run_cmd())
        await asyncio.wait_for(ask_seen.wait(), timeout=3.0)
        assert rt.thread_status("t-idle") == "needs_answer"

        # Update plugin to v2 and reload WHILE `/askme` is still suspended on gen 1!
        _write_plugin("v2")
        res = await rt.request_reload()
        assert "counter" in res.loaded
        log_mid = events_log.read_text()
        assert "start:v2" in log_mid
        # Gen 1 MUST NOT have stopped yet because `/askme` still holds a refcount!
        assert "stop:v1" not in log_mid

        # Answer the idle-thread ask_user -> command completes with v1 state,
        # thread returns to `idle`, AND gen 1 drains and stops!
        assert rt.answer_ask_user("ask-cmd-1", {"Confirm": ["Yes"]}) is True
        await asyncio.wait_for(cmd_task, timeout=3.0)
        assert rt.thread_status("t-idle") == "idle"
        assert any(
            isinstance(ev, CustomEvent)
            and ev.name == NOTICE_EVENT_NAME
            and ev.value.get("text") == "answered:Yes:v1"
            for ev in cmd_events
        )

        # Wait briefly for background retirement task to stop v1 lifespan.
        for _ in range(40):
            if "stop:v1" in events_log.read_text():
                break
            await asyncio.sleep(0.02)
        assert "stop:v1" in events_log.read_text()
        await rt.aclose()
        assert "stop:v2" in events_log.read_text()

    asyncio.run(_run())


def test_a2ui_spoofing_rejection_and_direct_action_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Official A2UI v1.0 Basic Catalog builder produces flat validated wire JSON.
    msg = build_create_surface(
        "demo-flat",
        root=ui.Card(
            child=ui.Column(
                children=[
                    ui.Text(text="Status", variant="body"),
                    ui.Slider(label="Progress", min=0, max=3, value=1.5),
                ]
            )
        ),
    )
    assert msg["version"] == "1.0"
    assert msg["createSurface"]["catalogId"] == BASIC_CATALOG_ID
    by_id = {c["id"]: c for c in msg["createSurface"]["components"]}
    assert by_id["root"]["component"] == "Card"
    slider = next(c for c in msg["createSurface"]["components"] if c["component"] == "Slider")
    assert slider["value"] == 1.5

    # 2. Model A2UI v1.0 tools reject `:` namespace spoofing and invalid schemas via ModelRetry.
    cap = A2UICapability()
    ts = cap.get_toolset()
    assert ts is not None
    assert {
        "a2ui_create_surface",
        "a2ui_update_components",
        "a2ui_update_data_model",
        "a2ui_delete_surface",
    }.issubset(ts.tools.keys())

    async def _run() -> None:
        from pydantic_ai import ModelRetry

        with pytest.raises(ModelRetry):
            await ts.tools["a2ui_create_surface"].function(
                None,
                surface_id="ara:plugins",
                components=[{"id": "root", "component": "Text", "text": "Spoof"}],
            )
        with pytest.raises(ModelRetry):
            await ts.tools["a2ui_update_data_model"].function(
                None, surface_id="mcp:status", path="/x", value=1
            )
        # Non-Basic-Catalog component rejected by official a2ui-core validator!
        with pytest.raises(ModelRetry):
            await ts.tools["a2ui_create_surface"].function(
                None,
                surface_id="bad-widget",
                components=[{"id": "root", "component": "MadeUpWidget", "text": "Nope"}],
            )
        # Non-canonical v0.9 binding and snake_case keys rejected!
        with pytest.raises(ModelRetry):
            await ts.tools["a2ui_create_surface"].function(
                None,
                surface_id="bad-v09",
                components=[{"id": "root", "component": "Text", "text": {"path": "/x"}}],
            )
        # Exponential fan-out DAG (15 components, 6x per layer) rejected before rendering!
        fanout_comps: list[dict[str, Any]] = [
            {"id": "leaf", "component": "Text", "text": "x"},
        ]
        prev = "leaf"
        for lvl in range(13):
            cid = "root" if lvl == 12 else f"n{lvl}"
            fanout_comps.append({"id": cid, "component": "Column", "children": [prev] * 6})
            prev = cid
        with pytest.raises(ModelRetry):
            await ts.tools["a2ui_create_surface"].function(
                None, surface_id="fanout", components=fanout_comps
            )

        # 3. Direct plugin action + spoof/stale/reissued/wrong-thread rejection over HTTP.
        ext: Extension[Any] = Extension(name="demo", description="Demo")
        clicks: list[ActionEvent] = []

        @ext.command("/demo", "Show card")
        async def _demo(host: Host[Any], arg: str) -> None:
            if arg == "bad":
                await host.surface("ara:spoof", root=ui.Text(text="No"))
                return
            await host.surface(
                "card",
                root=ui.Card(
                    child=ui.Button(
                        child=ui.Text(text="Go"),
                        action=ui.Action(event=ui.ActionEvent(name="go", context={"k": 1})),
                    )
                ),
            )

        @ext.action("go")
        async def _go(host: Host[Any], event: ActionEvent) -> None:
            clicks.append(event)
            await host.notify(f"clicked:{event.name}:{event.context.get('k')}")

        @ext.action("other")
        async def _other(host: Host[Any], event: ActionEvent) -> None:
            await host.notify("other")

        rt = AraRuntime(
            Agent(_echo_model("ok"), name="ara"),
            workspace_dir=tmp_path,
            plugins=PluginRegistry(builtins=[ext], load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        app = create_agui_app(rt, serve_web=False)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as client:
            await rt.start()

            def _action_body(
                surface_id: str,
                name: str,
                context: dict[str, Any] | None = None,
                *,
                source_component_id: str = "root__button_1",
                thread_id: str | None = None,
            ) -> dict[str, Any]:
                body: dict[str, Any] = {
                    "version": "1.0",
                    "action": {
                        "name": name,
                        "surfaceId": surface_id,
                        "sourceComponentId": source_component_id,
                        "timestamp": "2026-12-03T19:00:00Z",
                        "context": context or {},
                    },
                }
                if thread_id is not None:
                    body["threadId"] = thread_id
                return body

            # `host.surface("ara:spoof")` raises ValueError inside command (surfaced as error notice).
            bad_events = [ev async for ev in rt.execute_command("/demo bad")]
            assert any(
                isinstance(ev, CustomEvent)
                and ev.name == NOTICE_EVENT_NAME
                and "ValueError" in str(ev.value.get("text", ""))
                for ev in bad_events
            )

            # Wrong Content-Type -> 415
            r_ct = await client.post("/a2ui/action", content=b"{}", headers={"Content-Type": "text/plain"})
            assert r_ct.status_code == 415

            # Unprefixed surface -> 400
            r_unpref = await client.post(
                "/a2ui/action",
                json=_action_body("plain-card", "go"),
            )
            assert r_unpref.status_code == 400

            # Never-issued surface -> 409
            r_missing = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "go"),
            )
            assert r_missing.status_code == 409

            # Issue surface via `/demo`, extract its real generation-scoped button component ID
            from ara.core import CANVAS_COMMIT_EVENT_NAME

            evs = [ev async for ev in rt.execute_command("/demo")]
            commit_ev = next(
                (
                    ev
                    for ev in evs
                    if isinstance(ev, CustomEvent)
                    and ev.name == CANVAS_COMMIT_EVENT_NAME
                    and ev.value.get("surface", {}).get("surfaceId") == "demo:card"
                ),
                None,
            )
            assert commit_ev is not None
            payload = commit_ev.value["surface"]["payload"]
            assert payload["kind"] == "a2ui"
            gen1_btn_id = next(
                c["id"] for c in payload["components"] if c["component"] == "Button"
            )

            # Thread snapshot rehydrates live Canvas/inline A2UI surface!
            thread_snap = rt.get_thread_snapshot(rt.thread_id)
            assert any(
                s.get("surfaceId") == "demo:card"
                for s in (thread_snap.get("surfaces") or {}).get("surfaces", [])
            )

            # Clicking with the active button's scoped ID -> 200 SSE with notice!
            r_ok = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "go", {"k": 42}, source_component_id=gen1_btn_id),
            )
            assert r_ok.status_code == 200
            assert "clicked:go:42" in r_ok.text
            assert len(clicks) == 1 and clicks[0].local_id == "card"

            # Forged action (`other`, registered on plugin but NOT on this button) -> 409!
            r_forged = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "other", source_component_id=gen1_btn_id),
            )
            assert r_forged.status_code == 409

            # Wrong threadId -> 409!
            r_wrong_tid = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "go", source_component_id=gen1_btn_id, thread_id="other-thread"),
            )
            assert r_wrong_tid.status_code == 409

            # Unknown action on valid surface -> 409
            r_no_act = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "nope", source_component_id=gen1_btn_id),
            )
            assert r_no_act.status_code == 409

            # Untouched reused extension stays live across warm reload!
            await rt.request_reload()
            r_warm = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "go", {"k": 7}, source_component_id=gen1_btn_id),
            )
            assert r_warm.status_code == 200

            # If the extension is replaced/removed on reload, old surface becomes stale -> 409!
            rt.plugins.set_builtins([rt._core_extension])
            await rt.request_reload()
            r_stale = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "go", source_component_id=gen1_btn_id),
            )
            assert r_stale.status_code == 409

            # Re-registering `demo` and reissuing the same local ID (`demo:card`) gives a new
            # generation-scoped button ID; clicking the old generation's button still returns 409!
            rt.plugins.set_builtins([rt._core_extension, ext])
            await rt.request_reload()
            evs2 = [ev async for ev in rt.execute_command("/demo")]
            commit_ev2 = next(
                ev
                for ev in evs2
                if isinstance(ev, CustomEvent)
                and ev.name == CANVAS_COMMIT_EVENT_NAME
                and ev.value.get("surface", {}).get("surfaceId") == "demo:card"
            )
            gen2_btn_id = next(
                c["id"]
                for c in commit_ev2.value["surface"]["payload"]["components"]
                if c["component"] == "Button"
            )
            assert gen2_btn_id != gen1_btn_id
            r_reissued_old_btn = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "go", source_component_id=gen1_btn_id),
            )
            assert r_reissued_old_btn.status_code == 409
            r_reissued_new_btn = await client.post(
                "/a2ui/action",
                json=_action_body("demo:card", "go", {"k": 99}, source_component_id=gen2_btn_id),
            )
            assert r_reissued_new_btn.status_code == 200
            assert "clicked:go:99" in r_reissued_new_btn.text

        await rt.aclose()

    asyncio.run(_run())


def test_mcp_warm_reload_and_config_change_reconnect_and_readonly_permission_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    trust_workspace(proj)

    wb = build_workbench_server(WorkbenchSettings(database=":memory:"))
    mcp_ext = AraMCPPlugin([MCPServerConfig(name="wb", server=wb)])

    async def _run() -> None:
        rt = AraRuntime(
            Agent(_echo_model("ok"), name="ara"),
            workspace_dir=proj,
            plugins=PluginRegistry(builtins=[mcp_ext], load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        await rt.start()
        loaded_1 = rt.plugins.current.get("mcp")
        assert loaded_1 is not None and loaded_1.lifespan is not None
        state_1 = loaded_1.lifespan.state

        # Reload with unchanged MCP config -> warm reuse (identical state object!).
        await rt.request_reload()
        loaded_2 = rt.plugins.current.get("mcp")
        assert loaded_2 is not None and loaded_2.lifespan is not None
        assert loaded_2.lifespan.state is state_1

        # Swap MCP builtin with different config -> reconnects cleanly (new state object!).
        wb2 = build_workbench_server(WorkbenchSettings(database=":memory:"))
        mcp_ext_2 = AraMCPPlugin([MCPServerConfig(name="wb_renamed", server=wb2)])
        rt.plugins.set_builtins([rt._core_extension, mcp_ext_2])
        await rt.request_reload()
        loaded_3 = rt.plugins.current.get("mcp")
        assert loaded_3 is not None and loaded_3.lifespan is not None
        assert loaded_3.lifespan.state is not state_1

        # In `permission_mode="read-only"`, extension/MCP capabilities are NOT mounted.
        ro_caps = rt.runtime_capabilities(permission_mode="read-only")
        rw_caps = rt.runtime_capabilities(permission_mode="auto")
        assert len(rw_caps) > len(ro_caps)

        await rt.aclose()

    asyncio.run(_run())


def test_deferred_ara_extensions_capability_scoping_and_reload_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `ara-extensions` capability is deferred, interactive-only, and reloads cleanly."""
    from ara.main import load_agent
    from ara.packages import BUILTIN_AGENTS_DIR

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("ARA_NO_OVERLAY", "1")
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")

    # 1. Interactive coding runtime attaches deferred `ara-extensions` capability.
    rt_interactive = AraRuntime(
        Agent(_echo_model("ok"), name="ara"),
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=True,
    )
    caps_auto = rt_interactive.runtime_capabilities(permission_mode="auto")
    ext_cap = next((c for c in caps_auto if getattr(c, "id", None) == "ara-extensions"), None)
    assert ext_cap is not None
    assert getattr(ext_cap, "defer_loading", False) is True
    assert "Extension" in str(ext_cap.get_instructions())

    # Omitted in `read-only` permission mode!
    caps_ro_mode = rt_interactive.runtime_capabilities(permission_mode="read-only")
    assert not any(getattr(c, "id", None) == "ara-extensions" for c in caps_ro_mode)

    # 2. Headless (`enable_ask_user=False`) omits `ara-extensions`.
    rt_headless = AraRuntime(
        Agent(_echo_model("ok"), name="ara"),
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    assert not any(
        getattr(c, "id", None) == "ara-extensions"
        for c in rt_headless.runtime_capabilities()
    )

    # 3. Hard read-only spec (`review.yaml`) omits `ara-extensions`.
    rt_review = AraRuntime(
        load_agent(BUILTIN_AGENTS_DIR / "review.yaml"),
        workspace_dir=tmp_path,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=True,
    )
    assert not any(
        getattr(c, "id", None) == "ara-extensions"
        for c in rt_review.runtime_capabilities()
    )

    # 4. Calling `reload_extensions()` tool executes `request_reload()` and returns structured result.
    async def _run() -> None:
        ts = ext_cap.get_toolset()
        assert ts is not None and "reload_extensions" in ts.tools
        res = await ts.tools["reload_extensions"].function()
        assert isinstance(res, dict)
        assert "ara" in res["loaded"]
        assert "applies_next_turn" in res
        await rt_interactive.aclose()
        await rt_headless.aclose()
        await rt_review.aclose()

    asyncio.run(_run())


def test_a2ui_forwarded_props_action_cycle_and_update_data_model_invariants(
    tmp_path: Path,
) -> None:
    """Verify `forwardedProps.a2uiAction` with empty & populated history, cycle rejection, and explicit null delete."""
    from ag_ui.core import RunAgentInput, UserMessage
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from ara.core.a2ui import ThreadSurfaceStore

    # 1. ThreadSurfaceStore blocks cycles introduced by `updateComponents` and handles explicit null deletion.
    store = ThreadSurfaceStore()
    store.create(
        "s1",
        components=[
            {"id": "child", "component": "Text", "text": {"@path": "/k"}},
            {"id": "root", "component": "Card", "child": "child"},
        ],
        data_model={"k": "v1", "keep": True},
    )
    with pytest.raises(ValueError, match="Circular reference|cycle"):
        store.update_components(
            "s1",
            components=[{"id": "child", "component": "Card", "child": "root"}],
        )
    ops_after_del = store.update_data_model("s1", path="/k", value=None)
    assert "k" not in (ops_after_del[0]["createSurface"].get("dataModel") or {})
    assert ops_after_del[0]["createSurface"]["dataModel"]["keep"] is True
    with pytest.raises(ValueError):
        store.update_data_model("nonexistent", path="/k", value="x")

    # 2. `forwardedProps.a2uiAction` delivers canonical action with empty AND populated history (no NameError!).
    seen_prompts: list[str] = []

    async def _capture_stream(
        messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str]:
        for msg in messages:
            for part in msg.parts:
                if getattr(part, "part_kind", None) == "user-prompt":
                    seen_prompts.append(str(part.content))
        yield "handled"

    async def _run() -> None:
        rt = AraRuntime(
            Agent(FunctionModel(stream_function=_capture_stream), name="ara"),
            workspace_dir=tmp_path,
            plugins=PluginRegistry(load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )
        await rt.start()
        action_env = {
            "version": "1.0",
            "action": {
                "name": "approve",
                "surfaceId": "card-1",
                "sourceComponentId": "btn-1",
                "timestamp": "2026-12-03T19:00:00Z",
                "context": {"id": 7},
                "userMessage": "/trust",
            },
        }
        # Case A: empty `messages`
        inp_empty = RunAgentInput(
            thread_id="t-empty",
            run_id="r1",
            protocol_version="1.0",
            state={},
            messages=[],
            tools=[],
            context=[],
            forwarded_props={"a2uiAction": action_env},
        )
        _ = [ev async for ev in rt.stream_run(run_input=inp_empty)]
        assert any('"name":"approve"' in p and "/trust" in p for p in seen_prompts), seen_prompts

        # Case B: populated `messages`
        seen_prompts.clear()
        inp_full = RunAgentInput(
            thread_id="t-full",
            run_id="r2",
            protocol_version="1.0",
            state={},
            messages=[UserMessage(id="u1", role="user", content="Prior turn")],
            tools=[],
            context=[],
            forwarded_props={"a2uiAction": action_env},
        )
        _ = [ev async for ev in rt.stream_run(run_input=inp_full)]
        assert any('"name":"approve"' in p and '"id":7' in p for p in seen_prompts), seen_prompts
        await rt.aclose()

    asyncio.run(_run())


@pytest.mark.anyio
async def test_model_surface_history_restores_on_restart_and_respects_fork_boundary(tmp_path):
    from ag_ui.core import ActivityMessage
    from pydantic_ai.messages import ToolReturnPart, UserPromptPart

    from ara.core.sessions import SessionStore

    async def stream(messages, _info):
        last = messages[-1]
        if any(isinstance(part, ToolReturnPart) for part in last.parts):
            yield "Done"
            return
        prompt = next(part.content for part in last.parts if isinstance(part, UserPromptPart))
        if prompt == "create":
            name = "a2ui_create_surface"
            args = {
                "surface_id": "form",
                "components": [{"id": "root", "component": "Text", "text": {"@path": "/name"}}],
                "data_model": {"name": "Ada"},
            }
        elif prompt == "update":
            name = "a2ui_update_data_model"
            args = {"surface_id": "form", "path": "/name", "value": "Grace"}
        else:
            name = "a2ui_delete_surface"
            args = {"surface_id": "form"}
        yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}

    def runtime():
        return AraRuntime(
            Agent(FunctionModel(stream_function=stream), capabilities=[A2UICapability()]),
            workspace_dir=tmp_path,
            session_store=SessionStore(tmp_path / "sessions"),
            plugins=PluginRegistry(load_entry_points=False),
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )

    def model_data(snapshot):
        return [
            msg.content[A2UI_OPERATIONS_KEY][0]["createSurface"]["dataModel"]
            for msg in snapshot.messages
            if isinstance(msg, ActivityMessage)
        ]

    original = runtime()
    thread_id = original.thread_id
    try:
        for prompt in ("create", "update", "delete"):
            events = [ev async for ev in original.stream_run(prompt)]
            assert any(
                isinstance(ev, ActivitySnapshotEvent) and ev.activity_type == A2UI_ACTIVITY_TYPE
                for ev in events
            )
    finally:
        await original.aclose()

    restarted = runtime()
    try:
        assert model_data(restarted.resume_session(thread_id)[1]) == []
        fork, snapshot = restarted.fork_session(source_session_id=thread_id, turn_index=0)
        assert model_data(snapshot) == [{"name": "Ada"}]
        assert model_data(restarted.resume_session(fork.session_id)[1]) == [{"name": "Ada"}]
        latest, snapshot = restarted.fork_session(source_session_id=thread_id, turn_index=1)
        assert model_data(snapshot) == [{"name": "Grace"}]

        # Simulate a history strategy removing the tools that created the form.
        # Persisted surface state must outlive those tool returns.
        from pydantic_ai.messages import ModelRequest

        summary = restarted.save_session(
            thread_id=latest.session_id,
            messages=[ModelRequest(parts=[UserPromptPart("Compacted conversation")])],
        )
        assert summary is not None and summary.message_count == 1
    finally:
        await restarted.aclose()

    after_compaction = runtime()
    try:
        assert model_data(after_compaction.resume_session(latest.session_id)[1]) == [{"name": "Grace"}]
        _, snapshot = after_compaction.fork_session()
        assert model_data(snapshot) == [{"name": "Grace"}]
    finally:
        await after_compaction.aclose()


def test_empty_surface_checkpoint_is_authoritative_and_legacy_files_still_load(tmp_path):
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    from ara.core.sessions import SessionStore

    store = SessionStore(tmp_path / "sessions")
    msgs = [ModelRequest(parts=[UserPromptPart("hi")])]
    common = dict(workspace_dir=tmp_path, agent_name="a", model="m", messages=msgs)
    store.save(session_id="legacy", **common)
    assert store.load_model_surfaces("legacy") is None
    assert len(store._path_for("legacy").read_bytes().splitlines()) == 2

    op = {"createSurface": {"surfaceId": "s", "catalogId": "c", "components": []}}
    store.save(session_id="s1", model_surfaces=[op], **common)
    # Saving without an in-memory store keeps the on-disk checkpoint.
    store.save(session_id="s1", **common)
    assert store.load_model_surfaces("s1") == [op]
    # Deleting every surface persists an empty, authoritative checkpoint.
    store.save(session_id="s1", model_surfaces=[], **common)
    assert store.load_model_surfaces("s1") == []
    store.save(session_id="s1", **common)
    assert store.load_model_surfaces("s1") == []
    assert store.load("s1")[1][0].parts[0].content == "hi"


@pytest.mark.anyio
async def test_scoped_extension_updates_and_button_admission_are_atomic(tmp_path) -> None:
    from ara.core import CANVAS_COMMIT_EVENT_NAME, AraRuntime, Extension, PluginRegistry, ui
    from ara.core.canvas import CanvasError
    from pydantic_ai import Agent

    ext = Extension(name="panel")

    @ext.action("ping")
    async def ping(host, event):
        pass

    registry = PluginRegistry(
        workspace_dir=tmp_path, builtins=[ext], load_entry_points=False, allow_project_code=False,
    )
    runtime = AraRuntime(Agent(), workspace_dir=tmp_path, plugins=registry)
    await runtime.start()
    host = runtime.plugins.current.get("panel").host
    assert host is not None
    components = [
        {"id": "root", "component": "Column", "children": ["status", "extra"]},
        {"id": "status", "component": "Text", "text": "Waiting"},
        {"id": "extra", "component": "Text", "text": "Extra"},
    ]
    try:
        sid = await host.surface("board", components=components, target="canvas")
        with pytest.raises(LookupError):
            runtime.verify_action(sid, "ping", source_component_id="root")
        await host.update_components("board", components=[{"id": "status", "component": "Text", "text": "Ready"}])
        await host.update_components(
            "board", components=[{"id": "root", "component": "Column", "children": ["status"]}],
            remove_component_ids=["extra"],
        )
        current = runtime.get_surface_state(runtime.thread_id).get_active(sid)
        assert len(current.payload.components) == 2
        assert current.payload.components[1]["text"] == "Ready"

        await host.update_components("board", root=ui.Card(child=ui.Button(
            child=ui.Text(text="Run"), action=ui.Action(event=ui.ActionEvent(name="ping")),
        )))
        updated = runtime.get_surface_state(runtime.thread_id).get_active(sid)
        button = next(iter(updated.extension_binding.button_actions))
        assert button.startswith(updated.extension_binding.component_scope_prefix)
        assert updated.extension_binding.component_scope_prefix != current.extension_binding.component_scope_prefix
        runtime.verify_action(sid, "ping", source_component_id=button)
        await host.update_components("board", root=ui.Text(text="Done"))
        with pytest.raises(LookupError):
            runtime.verify_action(sid, "ping", source_component_id=button)

        inline = await host.surface("inline", root=ui.Text(text="Inline"))
        events = []
        runtime.add_event_listener(events.append)
        before = runtime.get_surface_state(runtime.thread_id)
        with pytest.raises(CanvasError):
            await host.update_components("inline", remove_component_ids=["nonexistent"])
        assert runtime.get_surface_state(runtime.thread_id) is before
        assert before.get_active(inline).placement == "inline"
        assert not any(getattr(ev, "name", None) == CANVAS_COMMIT_EVENT_NAME for ev in events)
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_mcp_task_ids_with_special_characters_still_notify_and_wake(tmp_path):
    from types import SimpleNamespace
    from ara.core.mcp_plugin import _MCPState

    calls = []

    class Host:
        async def surface(self, local_id, **kwargs):
            calls.append(("surface", local_id))
            assert len(local_id) <= 96
            assert local_id.isascii() and ":" not in local_id and "\n" not in local_id

        async def notify(self, text, **kwargs):
            calls.append(("notify", text))

        async def refresh_status(self):
            pass

        async def send_prompt(self, text, **kwargs):
            calls.append(("wake", text))

    mcp = _MCPState(Host(), [], untrusted_project_file=False)
    mcp.connections["service"] = SimpleNamespace(config=SimpleNamespace(auto_wake=True))
    await mcp._deliver_task_completion(
        server_name="service", corr="job:1\nfoo", status="completed",
        summary="Done", data={}, origin_thread="thread",
    )
    assert [kind for kind, _ in calls] == ["surface", "notify", "wake"]
