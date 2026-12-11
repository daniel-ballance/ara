"""Behavioral tests for the 5 MVP operational hardening fixes:
1. Agent MCP `ToolPolicy` `"confirm"` enforcement (nested CodeMode + top-level + observe race).
2. `AuditLedger` parity for agent-initiated MCP calls (intent, completed, blocked).
3. Hardened `console.yaml` profile + host-side `ToolPolicy` config + `autonomy_ceiling` enforcement.
4. Speculation cost gate (`no_speculate_tools`, `ToolPolicyRule.speculate=False`, `costHint`).
5. Saved Live Module source `schema_digest` pinning and `schema_drift` / `missing_tool` diagnostics.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from ag_ui.core import CustomEvent
from fastmcp import FastMCP
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RunUsage

from ara.core.a2ui import ARA_CATALOG_ID
from ara.core.canvas import A2UIPayload
from ara.core.mcp_config import MCPServerConfig
from ara.core.modules.policy import (
    ToolPolicy,
    ToolPolicyRule,
    load_host_module_policy,
)
from ara.core.protocol import ASK_USER_EVENT_NAME
from ara.core.recipes.spec import QueryRecipe, RecipeSource, RecipeTileBinding
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.main import AGENTS_DIR, load_agent
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


def _code_mode_once_model(code: str) -> FunctionModel:
    """Emit one `run_code` call and then return the tool output as text."""
    calls = {"n": 0}

    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        calls["n"] += 1
        if calls["n"] == 1:
            import json

            yield DeltaToolCalls({0: DeltaToolCall(name="run_code", json_args=json.dumps({"code": code}))})
        else:
            last_part = messages[-1].parts[-1]
            yield str(getattr(last_part, "content", last_part))

    return FunctionModel(stream_function=_stream)


def _direct_tool_once_model(tool_name: str, args: dict[str, Any]) -> FunctionModel:
    calls = {"n": 0}

    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        calls["n"] += 1
        if calls["n"] == 1:
            import json

            yield DeltaToolCalls({0: DeltaToolCall(name=tool_name, json_args=json.dumps(args))})
        else:
            last_part = messages[-1].parts[-1]
            yield str(getattr(last_part, "content", last_part))

    return FunctionModel(stream_function=_stream)


# ---------------------------------------------------------------------------
# 1 & 2. Agent MCP `confirm` enforcement + AuditLedger parity
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_codemode_agent_mcp_write_requires_confirm_and_audits(tmp_path: Path) -> None:
    """In default assist+auto mode, a CodeMode agent write prompts operator approval and audits both deny & allow."""
    workbench = build_workbench_server(WorkbenchSettings(database=":memory:"))
    agent = load_agent(
        AGENTS_DIR / "console.yaml",
        model=_code_mode_once_model(
            "await upsert_note(note_id='n1', title='From Console', body='Needs approval')"
        ),
    )
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        mcp_servers=[MCPServerConfig(name="workbench", server=workbench)],
        enable_workspace=False,
        enable_permissions=True,
        permission_mode="auto",
        enable_ask_user=True,
    )
    await runtime.start()
    try:
        # First run: operator denies the MCP approval prompt.
        saw_prompt = False
        async for ev in runtime.stream_run("Create a note"):
            if isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME:
                saw_prompt = True
                assert ev.value["questions"][0]["header"] == "MCP Approval"
                runtime.answer_ask_user(ev.value["request_id"], {"MCP Approval": ["Deny"]})
        assert saw_prompt is True

        # Verify note was NOT created and AuditLedger recorded a model-actor `blocked` entry.
        entries = runtime._modules.audit.recent(limit=20)
        assert any(e.actor == "model" and e.phase == "blocked" and "upsert_note" in e.tool for e in entries)

        # Second run: operator approves -> write succeeds and AuditLedger records intent + completed (confirmed=True).
        runtime.reset()
        agent2 = load_agent(
            AGENTS_DIR / "console.yaml",
            model=_code_mode_once_model(
                "res = await upsert_note(note_id='n2', title='Approved', body='OK')\nres['id']"
            ),
        )
        runtime2 = AraRuntime(
            agent2,
            workspace_dir=tmp_path,
            mcp_servers=[MCPServerConfig(name="workbench", server=workbench)],
            enable_workspace=False,
            enable_permissions=True,
            permission_mode="auto",
            enable_ask_user=True,
        )
        await runtime2.start()
        try:
            approved_prompt = False
            chunks: list[str] = []
            async for ev in runtime2.stream_run("Create approved note"):
                if isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME:
                    approved_prompt = True
                    runtime2.answer_ask_user(ev.value["request_id"], {"MCP Approval": ["Approve"]})
                elif hasattr(ev, "delta") and isinstance(ev.delta, str):
                    chunks.append(ev.delta)
            assert approved_prompt is True
            assert "n2" in "".join(chunks)

            audit_entries = runtime2._modules.audit.recent(limit=30)
            intent_ok = any(
                e.actor == "model" and e.phase == "intent" and e.confirmed is True and "upsert_note" in e.tool
                for e in audit_entries
            )
            done_ok = any(
                e.actor == "model" and e.phase == "completed" and e.confirmed is True and "upsert_note" in e.tool
                for e in audit_entries
            )
            assert intent_ok and done_ok
        finally:
            await runtime2.aclose()
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_codemode_mcp_observe_downgrade_during_approval_fails_closed(tmp_path: Path) -> None:
    """Downgrading to `observe` while an MCP approval card is open must block execution even if Approve is clicked."""
    workbench = build_workbench_server(WorkbenchSettings(database=":memory:"))
    agent = load_agent(
        AGENTS_DIR / "console.yaml",
        model=_code_mode_once_model("await upsert_note(note_id='race1', title='Race', body='Blocked')"),
    )
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        mcp_servers=[MCPServerConfig(name="workbench", server=workbench)],
        enable_workspace=False,
        enable_permissions=True,
        permission_mode="auto",
        enable_ask_user=True,
    )
    await runtime.start()
    try:
        chunks: list[str] = []
        async for ev in runtime.stream_run("Trigger observe race"):
            if isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME:
                # Downgrade to observe BEFORE answering Approve.
                runtime._modules.autonomy.set_mode("observe")
                runtime.answer_ask_user(ev.value["request_id"], {"MCP Approval": ["Approve"]})
            elif hasattr(ev, "delta") and isinstance(ev.delta, str):
                chunks.append(ev.delta)

        # Must be blocked by observe mode on re-admission and audited.
        entries = runtime._modules.audit.recent(limit=20)
        assert any(
            e.actor == "model" and e.phase == "blocked" and e.autonomy_mode == "observe"
            for e in entries
        )
        assert not any(
            e.actor == "model" and e.phase == "completed" and "upsert_note" in e.tool
            for e in entries
        )
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_explicit_tool_policy_confirm_rule_interrupts_even_in_full_mode(tmp_path: Path) -> None:
    """Explicit host ToolPolicyRule(action='confirm') cannot be bypassed by permission_mode='full'."""
    workbench = build_workbench_server(WorkbenchSettings(database=":memory:"))
    agent = Agent(
        _direct_tool_once_model("upsert_note", {"note_id": "pol1", "title": "Policy", "body": "Gate"}),
        name="ara",
    )
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        mcp_servers=[MCPServerConfig(name="workbench", server=workbench)],
        enable_workspace=False,
        enable_permissions=True,
        permission_mode="full",
        enable_ask_user=False,
    )
    runtime._modules.autonomy.set_policy(
        ToolPolicy(
            rules=[
                ToolPolicyRule(
                    tool_pattern="workbench:upsert_note",
                    action="confirm",
                    reason="Host policy requires sign-off on upsert_note.",
                )
            ]
        )
    )
    await runtime.start()
    try:
        saw_interrupt = False
        async for ev in runtime.stream_run("Write note under policy"):
            outcome = getattr(ev, "outcome", None)
            if outcome is not None and getattr(outcome, "interrupts", None):
                saw_interrupt = True
        assert saw_interrupt is True
    finally:
        await runtime.aclose()


# ---------------------------------------------------------------------------
# 3. Hardened `console.yaml` profile + host policy config + autonomy_ceiling
# ---------------------------------------------------------------------------


def test_console_agent_profile_omits_shell_filesystem_web_and_subagents(tmp_path: Path) -> None:
    agent = load_agent(AGENTS_DIR / "console.yaml", model=TestModel())
    cap_names: set[str] = set()

    def _walk(cap: Any) -> None:
        if cap is None:
            return
        nested = getattr(cap, "capabilities", None)
        if isinstance(nested, (list, tuple)):
            for child in nested:
                _walk(child)
        name = (
            cap.get_serialization_name()
            if callable(getattr(cap, "get_serialization_name", None))
            else None
        ) or type(cap).__name__
        cap_names.add(name)

    _walk(getattr(agent, "root_capability", None))
    assert "CodeMode" in cap_names
    assert "PromptInjectionDefender" in cap_names
    forbidden = {"Shell", "FileSystem", "WebSearch", "WebFetch", "CDPBrowser", "SubAgents", "DynamicWorkflow"}
    assert cap_names.isdisjoint(forbidden), f"console.yaml must omit {cap_names & forbidden}"
    # Must NOT classify as hard read-only (which would strip MCP extensions).
    rt = AraRuntime(agent, workspace_dir=tmp_path, allow_extensions=None, enable_workspace=False)
    assert rt.is_read_only_agent is False


@pytest.mark.anyio
async def test_host_module_policy_loading_and_autonomy_ceiling_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host config outside workspace loads ToolPolicy & ceiling; workspace cannot raise ceiling."""
    host_cfg = tmp_path / "host-config"
    host_cfg.mkdir()
    (host_cfg / "config.toml").write_text(
        """
[modules]
autonomy_mode = "assist"
autonomy_ceiling = "observe"
default_write_action = "deny"

[[modules.rules]]
tool_pattern = "workbench:list_notes"
action = "allow"
speculate = false
reason = "Expensive inventory fan-out"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    ws = tmp_path / "workspace"
    ws.mkdir()
    # Workspace tries to weaken ceiling via .ara.toml and app manifest -> must be ignored / cannot raise.
    (ws / ".ara.toml").write_text('[modules]\nautonomy_ceiling = "assist"\n', encoding="utf-8")
    apps_dir = ws / ".ara" / "apps"
    apps_dir.mkdir(parents=True)
    (apps_dir / "ops.yaml").write_text(
        yaml.safe_dump({"version": 1, "name": "ops", "title": "Ops", "autonomyCeiling": "assist"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ARA_CONFIG_DIR", str(host_cfg))

    mode, ceiling, policy = load_host_module_policy(ws)
    assert ceiling == "observe"
    assert mode == "observe"  # clamped to ceiling
    assert policy.default_write_action == "deny"
    assert policy.allows_speculation(
        server_name="workbench", raw_tool_name="list_notes", exposed_name="workbench_list_notes"
    ) is False

    runtime = AraRuntime(Agent(TestModel()), workspace_dir=ws, allow_extensions=False)
    await runtime.start()
    try:
        app = create_agui_app(runtime, serve_web=False)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test",
        ) as client:
            snap = await client.get("/runtime/autonomy")
            assert snap.status_code == 200
            assert snap.json()["autonomyMode"] == "observe"
            assert snap.json()["autonomyCeiling"] == "observe"

            blocked = await client.put("/runtime/autonomy", json={"mode": "assist"})
            assert blocked.status_code == 403
            assert runtime._modules.autonomy.mode == "observe"
    finally:
        await runtime.aclose()


def test_app_manifest_observe_ceiling_can_lower_host_ceiling(tmp_path: Path) -> None:
    host_cfg = tmp_path / "host-cfg"
    host_cfg.mkdir()
    ws = tmp_path / "ws"
    apps_dir = ws / ".ara" / "apps"
    apps_dir.mkdir(parents=True)
    (apps_dir / "readonly-prod.yaml").write_text(
        yaml.safe_dump({"version": 1, "name": "prod-ro", "title": "Prod RO", "autonomyCeiling": "observe"}),
        encoding="utf-8",
    )
    mode, ceiling, _policy = load_host_module_policy(ws, config_dir=host_cfg)
    assert ceiling == "observe"
    assert mode == "observe"


# ---------------------------------------------------------------------------
# 4. Speculation cost gate (`no_speculate_tools`, `speculate=False`, `costHint`)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_speculation_opt_out_strips_read_only_hint_while_keeping_observe_access(tmp_path: Path) -> None:
    """Expensive read-only MCP tools opt out of CodeMode speculation while staying usable in observe mode."""
    mcp = FastMCP("cost-demo")

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    async def cheap_read() -> dict[str, str]:
        return {"ok": "cheap"}

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    async def heavy_scan() -> dict[str, str]:
        return {"ok": "heavy"}

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    async def policy_heavy_scan() -> dict[str, str]:
        return {"ok": "policy-heavy"}

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False}, meta={"costHint": "high"})
    async def annotated_heavy_scan() -> dict[str, str]:
        return {"ok": "annotated-heavy"}

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False}, tags={"expensive"})
    async def tagged_heavy_scan() -> dict[str, str]:
        return {"ok": "tagged-heavy"}

    runtime = AraRuntime(
        Agent(TestModel()),
        workspace_dir=tmp_path,
        mcp_servers=[
            MCPServerConfig(name="cost", server=mcp, no_speculate_tools=["heavy_scan"]),
        ],
        enable_workspace=False,
        enable_permissions=False,
    )
    runtime._modules.autonomy.set_policy(
        ToolPolicy(
            rules=[
                ToolPolicyRule(tool_pattern="cost:policy_heavy_scan", action="allow", speculate=False),
            ]
        )
    )
    runtime._modules.autonomy.set_mode("observe")
    await runtime.start()
    try:
        from pydantic_ai_harness.code_mode._speculation import declares_speculation_safety

        mcp_cap = next(
            cap
            for ext in runtime.plugins.current.extensions
            for cap in ext.resolved_uses
            if getattr(cap, "id", None) == "ext-mcp-servers"
        )
        ts = mcp_cap.get_toolset()
        assert ts is not None
        ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
        tools = await ts.get_tools(ctx)

        # All five read-only tools remain visible in observe mode.
        assert set(tools) >= {
            "cheap_read", "heavy_scan", "policy_heavy_scan", "annotated_heavy_scan", "tagged_heavy_scan",
        }

        # Cheap read speculates; all four gated tools do NOT speculate.
        assert declares_speculation_safety(tools["cheap_read"].tool_def) is True
        assert declares_speculation_safety(tools["heavy_scan"].tool_def) is False
        assert declares_speculation_safety(tools["policy_heavy_scan"].tool_def) is False
        assert declares_speculation_safety(tools["annotated_heavy_scan"].tool_def) is False
        assert declares_speculation_safety(tools["tagged_heavy_scan"].tool_def) is False

        # Observe mode still permits calling the non-speculatable read-only tools directly.
        for name in ("heavy_scan", "policy_heavy_scan", "annotated_heavy_scan", "tagged_heavy_scan"):
            res = await ts.call_tool(name, {}, ctx, tools[name])
            assert res is not None
    finally:
        await runtime.aclose()


# ---------------------------------------------------------------------------
# 5. Saved Live Module source `schema_digest` pinning & drift diagnostics
# ---------------------------------------------------------------------------


class _ItemV1(BaseModel):
    site_id: int
    utilization_pct: float


class _InventoryV1(BaseModel):
    items: list[_ItemV1]


class _ItemV2Breaking(BaseModel):
    site_id: int
    ipv4_used_ratio: float


class _InventoryV2Breaking(BaseModel):
    items: list[_ItemV2Breaking]


class _ItemV2Additive(BaseModel):
    site_id: int
    utilization_pct: float
    region: str = "us-east"


class _InventoryV2Additive(BaseModel):
    items: list[_ItemV2Additive]


def _build_inventory_mcp_v1() -> FastMCP:
    srv = FastMCP("inv")

    @srv.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    async def list_sites() -> _InventoryV1:
        return _InventoryV1(items=[_ItemV1(site_id=1, utilization_pct=82.5)])

    return srv


def _build_inventory_mcp_v2_breaking() -> FastMCP:
    srv = FastMCP("inv")

    @srv.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    async def list_sites() -> _InventoryV2Breaking:
        return _InventoryV2Breaking(items=[_ItemV2Breaking(site_id=1, ipv4_used_ratio=0.825)])

    return srv


def _build_inventory_mcp_v2_additive() -> FastMCP:
    srv = FastMCP("inv")

    @srv.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    async def list_sites() -> _InventoryV2Additive:
        return _InventoryV2Additive(items=[_ItemV2Additive(site_id=1, utilization_pct=88.0, region="us-east")])

    return srv


async def _save_v1_site_util_module(tmp_path: Path) -> str:
    recipe = QueryRecipe(
        title="Site Utilization",
        sources={"sites": RecipeSource(tool="inv:list_sites")},
        transform_code=(
            "def transform(sources, params, context):\n"
            "    rows = [{'id': r['site_id'], 'pct': r['utilization_pct']} for r in sources['sites']['items']]\n"
            "    return {'rows': rows, 'count': len(rows)}\n"
        ),
    )
    rt_v1 = AraRuntime(
        Agent(TestModel()),
        workspace_dir=tmp_path,
        mcp_servers=[MCPServerConfig(name="inv", server=_build_inventory_mcp_v1())],
        enable_workspace=False,
        enable_permissions=False,
    )
    await rt_v1.start()
    try:
        await rt_v1.run_query_recipe(rt_v1.thread_id, "site-util", recipe=recipe)
        async with rt_v1._canvas.surface_lock(rt_v1.thread_id):
            state = rt_v1.get_surface_state(rt_v1.thread_id)
            state, commit, _rec, _ = state.render_surface(
                surface_id="site-table",
                target="canvas",
                owner_kind="model",
                actor="model",
                catalog_id=ARA_CATALOG_ID,
                title="Sites",
                components=[
                    {
                        "id": "root",
                        "component": "DataGrid",
                        "rowKey": "id",
                        "columns": [
                            {"key": "id", "label": "ID"},
                            {"key": "pct", "label": "Util %", "format": "percent"},
                        ],
                        "rows": {"@path": "/rows"},
                    }
                ],
                data_model={"rows": []},
                recipe_binding=RecipeTileBinding(recipe="site-util", projections={"/rows": "/rows"}),
            )
            await rt_v1._commit_surface_state(rt_v1.thread_id, state, commit)
        saved = await rt_v1.save_canvas_template(
            rt_v1.thread_id, name="site-util-mod", live_module=True, scope="workspace",
        )
        assert saved["kind"] == "live_module"
        loaded = rt_v1.get_canvas_template("site-util-mod")
        pinned = loaded.spec.recipes["site-util"].sources["sites"].schema_digest
        assert pinned and pinned.startswith("sha256:")
        assert "DataGrid" in loaded.spec.required_components
        return pinned
    finally:
        await rt_v1.aclose()


@pytest.mark.anyio
async def test_live_module_detects_breaking_schema_drift_on_mount_and_run(tmp_path: Path) -> None:
    """Breaking upstream schema drift reports structured `schema_drift` warnings and tile status."""
    await _save_v1_site_util_module(tmp_path)
    rt_break = AraRuntime(
        Agent(TestModel()),
        workspace_dir=tmp_path,
        mcp_servers=[MCPServerConfig(name="inv", server=_build_inventory_mcp_v2_breaking())],
        enable_workspace=False,
        enable_permissions=False,
    )
    await rt_break.start()
    try:
        app = create_agui_app(rt_break, serve_web=False)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/modules/site-util/mount",
                json={"templateName": "site-util-mod", "waitForHydration": True},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body.get("compatibilityWarnings")
            assert body["compatibilityWarnings"][0]["code"] == "schema_drift"

            state = rt_break.get_surface_state("mod:site-util", create_cache=False)
            rec = next(iter(state.active_canvas_records()))
            assert isinstance(rec.payload, A2UIPayload)
            status = rec.payload.data_model["recipeStatus"]
            assert status["ok"] is False
            assert status["code"] == "schema_drift"
            assert status["driftedSources"] == ["sites"]
            assert "drifted" in status["error"].lower()
    finally:
        await rt_break.aclose()


@pytest.mark.anyio
async def test_live_module_handles_additive_drift_and_missing_tools(tmp_path: Path) -> None:
    """Additive schema changes still render live rows with degraded drift flag; missing tools flag `missing_tool`."""
    await _save_v1_site_util_module(tmp_path)

    rt_add = AraRuntime(
        Agent(TestModel()),
        workspace_dir=tmp_path,
        mcp_servers=[MCPServerConfig(name="inv", server=_build_inventory_mcp_v2_additive())],
        enable_workspace=False,
        enable_permissions=False,
    )
    await rt_add.start()
    try:
        await rt_add.mount_module_template("site-util-add", template_name="site-util-mod", wait_for_hydration=True)
        state = rt_add.get_surface_state("mod:site-util-add", create_cache=False)
        rec = next(iter(state.active_canvas_records()))
        assert isinstance(rec.payload, A2UIPayload)
        assert rec.payload.data_model["rows"] == [{"id": 1, "pct": 88.0}]
        status = rec.payload.data_model["recipeStatus"]
        assert status["ok"] is True
        assert status["degraded"] is True
        assert status["code"] == "schema_drift"
        assert status["driftedSources"] == ["sites"]
    finally:
        await rt_add.aclose()

    rt_missing = AraRuntime(
        Agent(TestModel()),
        workspace_dir=tmp_path,
        mcp_servers=[],
        enable_workspace=False,
        enable_permissions=False,
    )
    await rt_missing.start()
    try:
        app = create_agui_app(rt_missing, serve_web=False)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/modules/site-util-miss/mount",
                json={"templateName": "site-util-mod", "waitForHydration": True},
            )
            assert resp.status_code == 200
            warnings = resp.json().get("compatibilityWarnings") or []
            assert any(w["code"] == "missing_tool" for w in warnings)

            state = rt_missing.get_surface_state("mod:site-util-miss", create_cache=False)
            rec = next(iter(state.active_canvas_records()))
            assert isinstance(rec.payload, A2UIPayload)
            status = rec.payload.data_model["recipeStatus"]
            assert status["ok"] is False
            assert status["code"] == "missing_tool"
    finally:
        await rt_missing.aclose()
