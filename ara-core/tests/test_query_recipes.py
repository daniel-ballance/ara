"""End-to-end, safety, HTTP, and Hypothesis property tests for Phase 1 Query Recipes & Live Modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx2
import pytest
import yaml
from hypothesis import given, settings, strategies as st
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel
from starlette.testclient import TestClient

from ara.core.canvas import A2UIPayload
from ara.core.mcp_plugin import MCPServerConfig, create_mcp_extension
from ara.core.plugins import PluginRegistry
from ara.core.recipes import (
    QueryRecipe,
    RecipeSource,
    RecipeTileBinding,
    resolve_source_args,
    strip_live_recipe_tile_data,
)
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.mcp.kestra import build_kestra_server
from ara.mcp.kestra_client import KestraClient, KestraSettings
from ara.mcp.netbox import build_netbox_server
from ara.mcp.netbox_client import NetBoxClient, NetBoxSettings
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


class _ForbiddenModel(Model):
    """Test model that fails immediately if any LLM call is attempted."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    @property
    def model_name(self) -> str:
        return "forbidden-llm"

    @property
    def system(self) -> str:
        return "test"

    async def request(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise AssertionError("LLM provider must not be invoked during Live Module replay or recipe refresh.")


@dataclass
class _LabState:
    """Mutable in-memory NetBox + Kestra fixture backing real FastMCP 4 BFF servers."""

    nyc_email: str = "alice@acme.test"
    kestra_fail_500: bool = False
    executions: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "id": "exec-old-1",
                "namespace": "ops",
                "flowId": "site-health-audit",
                "flowRevision": 1,
                "state": {"current": "FAILED", "startDate": "2026-06-01T10:00:00Z", "duration": "PT4S"},
                "inputs": {"site_id": 1},
                "labels": [{"key": "site_id", "value": "1"}],
            },
            {
                "id": "exec-ok-2",
                "namespace": "ops",
                "flowId": "site-health-audit",
                "flowRevision": 1,
                "state": {"current": "SUCCESS", "startDate": "2026-06-01T11:00:00Z", "duration": "PT2S"},
                "inputs": {"site_id": 2},
                "labels": [{"key": "site_id", "value": "2"}],
            },
        ]
    )


def _netbox_handler(lab: _LabState):
    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/dcim/sites/":
            return httpx2.Response(
                200,
                json={
                    "count": 2,
                    "next": None,
                    "results": [
                        {"id": 1, "name": "NYC Core", "slug": "nyc-core", "status": {"value": "active"}, "region": {"slug": "us-east"}, "tenant": {"id": 10, "name": "Core Ops"}},
                        {"id": 2, "name": "FRA Edge", "slug": "fra-edge", "status": {"value": "active"}, "region": {"slug": "eu-central"}, "tenant": {"id": 20, "name": "EU Ops"}},
                    ],
                },
            )
        if path == "/api/ipam/prefixes/":
            return httpx2.Response(
                200,
                json={
                    "count": 2,
                    "next": None,
                    "results": [
                        {"id": 100, "prefix": "10.10.0.0/24", "family": {"value": 4}, "status": {"value": "active"}, "scope_type": "dcim.site", "scope_id": 1, "scope": {"id": 1, "name": "NYC Core"}, "_depth": 0},
                        {"id": 101, "prefix": "10.20.0.0/24", "family": {"value": 4}, "status": {"value": "active"}, "scope_type": "dcim.site", "scope_id": 2, "scope": {"id": 2, "name": "FRA Edge"}, "_depth": 0},
                    ],
                },
            )
        if path == "/api/ipam/ip-addresses/":
            return httpx2.Response(200, json={"count": 1, "next": None, "results": [{"id": 1, "address": "10.10.0.10/24"}]})
        if path == "/api/tenancy/contact-assignments/":
            qs = parse_qs(request.url.query.decode("utf-8"))
            obj_filter = (qs.get("object_id") or [None])[0]
            all_assignments = [
                {
                    "id": 1,
                    "object_type": "dcim.site",
                    "object_id": 1,
                    "role": {"name": "Site Owner"},
                    "contact": {"id": 101, "name": "Alice Chen", "email": lab.nyc_email, "phone": "+1-555-0100"},
                },
                {
                    "id": 2,
                    "object_type": "dcim.site",
                    "object_id": 2,
                    "role": {"name": "Site Owner"},
                    "contact": {"id": 102, "name": "Bob Meyer", "email": "bob@acme.test", "phone": "+49-555-0200"},
                },
            ]
            if obj_filter is not None:
                all_assignments = [a for a in all_assignments if str(a["object_id"]) == str(obj_filter)]
            return httpx2.Response(
                200,
                json={"count": len(all_assignments), "next": None, "results": all_assignments},
            )
        if path == "/api/tenancy/contacts/101/":
            return httpx2.Response(
                200,
                json={"id": 101, "name": "Alice Chen", "email": lab.nyc_email, "phone": "+1-555-0100"},
            )
        if path == "/api/tenancy/contacts/102/":
            return httpx2.Response(
                200,
                json={"id": 102, "name": "Bob Meyer", "email": "bob@acme.test", "phone": "+49-555-0200"},
            )
        return httpx2.Response(404, json={"detail": f"Unhandled path {path}"})

    return handler


def _kestra_handler(lab: _LabState):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if lab.kestra_fail_500:
            return httpx2.Response(500, json={"message": "Kestra backend temporarily unavailable"})
        if request.url.path == "/api/v1/main/flows/search":
            return httpx2.Response(200, json={"total": 1, "results": []})
        if request.url.path == "/api/v1/main/executions/search":
            qs = parse_qs(request.url.query.decode("utf-8"))
            state_filter = (qs.get("state") or [None])[0]
            start_filter = (qs.get("startDate") or [None])[0]
            page = int((qs.get("page") or ["1"])[0])
            size = int((qs.get("size") or ["25"])[0])
            rows = list(lab.executions)
            if state_filter:
                rows = [r for r in rows if r["state"]["current"] == state_filter]
            if start_filter:
                cutoff = datetime.fromisoformat(start_filter.replace("Z", "+00:00"))
                rows = [
                    r for r in rows
                    if datetime.fromisoformat(r["state"]["startDate"].replace("Z", "+00:00")) >= cutoff
                ]
            start_idx = (page - 1) * size
            return httpx2.Response(200, json={"total": len(rows), "results": rows[start_idx : start_idx + size]})
        return httpx2.Response(404, json={"message": f"Unhandled {request.url.path}"})

    return handler


_CAPACITY_RECIPE_TRANSFORM = """
def transform(sources, params, context):
    sites = sources["sites"]["items"]
    contacts = sources["contacts"]["items"]
    execs = sources["executions"]["items"]

    owner_by_site = {}
    for c in contacts:
        sid = c.get("assigned_object_id")
        if sid is not None and sid not in owner_by_site:
            owner_by_site[sid] = c.get("email") or c.get("name") or ""

    failed_by_site = {}
    for ex in execs:
        sid = ex.get("site_id")
        if sid is not None:
            failed_by_site.setdefault(sid, []).append(ex["execution_id"])

    rows = []
    for s in sites:
        sid = s["site_id"]
        failed_ids = failed_by_site.get(sid, [])
        rows.append({
            "site_id": sid,
            "slug": s["slug"],
            "owner_email": owner_by_site.get(sid, ""),
            "failed_count": len(failed_ids),
            "failed_ids": failed_ids,
        })
    return {
        "summary": {
            "sitesTotal": len(rows),
            "failedTotal": sum(r["failed_count"] for r in rows),
            "asOf": context["as_of"],
            "executionPages": sources["executions"]["pages_fetched"],
        },
        "rows": rows,
    }
"""


def _build_capacity_recipe() -> QueryRecipe:
    return QueryRecipe(
        title="Capacity & Workflow Health",
        authored_by="model",
        defaults={"window_hours": 24},
        sources={
            "sites": RecipeSource(tool="netbox:list_sites"),
            "contacts": RecipeSource(tool="netbox:list_contacts"),
            "executions": RecipeSource(
                tool="kestra:list_executions",
                args={"state": "FAILED", "since": {"$as_of_minus_hours": "$window_hours"}},
                paginate=True,
                page_size=1,
                max_pages=10,
            ),
        },
        transform_code=_CAPACITY_RECIPE_TRANSFORM,
    )


def _kpi_components() -> list[dict[str, Any]]:
    return [
        {"id": "root", "component": "Column", "children": ["headline", "refresh_btn"]},
        {"id": "headline", "component": "Text", "text": "Capacity Health"},
        {
            "id": "refresh_btn",
            "component": "Button",
            "child": "refresh_lbl",
            "action": {"event": {"name": "refresh_capacity"}},
        },
        {"id": "refresh_lbl", "component": "Text", "text": "Refresh"},
    ]


def _table_components() -> list[dict[str, Any]]:
    return [
        {"id": "root", "component": "Column", "children": ["tbl_title"]},
        {"id": "tbl_title", "component": "Text", "text": "Correlated Sites"},
    ]


def _make_lab_runtime(
    workspace: Path,
    lab: _LabState,
    *,
    model: Model | None = None,
    clock_box: list[datetime] | None = None,
    include_workbench: bool = False,
) -> AraRuntime:
    nb_cfg = NetBoxSettings(url="https://netbox.local", token="nb-secret-token")
    nb_client = NetBoxClient(nb_cfg, transport=httpx2.MockTransport(_netbox_handler(lab)))
    k_cfg = KestraSettings(url="https://kestra.local", username="ops", password="k-secret-password")
    k_client = KestraClient(k_cfg, transport=httpx2.MockTransport(_kestra_handler(lab)))

    servers = [
        MCPServerConfig(
            name="netbox",
            server=build_netbox_server(nb_cfg, client=nb_client),
            enable_skills=False,
            enable_resources_prompts=False,
            enable_elicitation=False,
        ),
        MCPServerConfig(
            name="kestra",
            server=build_kestra_server(k_cfg, client=k_client),
            enable_skills=False,
            enable_resources_prompts=False,
            enable_elicitation=False,
        ),
    ]
    if include_workbench:
        servers.append(
            MCPServerConfig(
                name="workbench",
                server=build_workbench_server(WorkbenchSettings(database=":memory:")),
                enable_skills=False,
                enable_resources_prompts=False,
                enable_elicitation=False,
            )
        )
    registry = PluginRegistry(
        workspace_dir=workspace,
        builtins=[create_mcp_extension(servers)],
        load_entry_points=False,
        allow_project_code=False,
    )
    runtime = AraRuntime(
        Agent(model or TestModel()),
        workspace_dir=workspace,
        plugins=registry,
        allow_extensions=True,
    )
    if clock_box is not None:
        runtime._recipes._clock = lambda: clock_box[0]
    return runtime


async def _mount_initial_capacity_tiles(rt: AraRuntime, tid: str) -> None:
    async with rt._canvas.surface_lock(tid):
        state = rt.get_surface_state(tid)
        state, commit1, _r1, _ = state.render_surface(
            surface_id="summary_kpis",
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Capacity KPIs",
            components=_kpi_components(),
            data_model={"summary": {}, "uiBanner": "Static header"},
            recipe_binding=RecipeTileBinding(
                recipe="capacity_health",
                projections={"/summary": "/summary"},
                refresh_action="refresh_capacity",
            ),
        )
        state, commit2, _r2, _ = state.render_surface(
            surface_id="correlated_sites",
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Correlated Sites",
            components=_table_components(),
            data_model={"rows": [], "error": ""},
            recipe_binding=RecipeTileBinding(
                recipe="capacity_health",
                projections={"/rows": "/rows"},
                error_path="/error",
            ),
        )
        await rt._commit_surface_state(tid, state, commit1, commit2)


def _mutate_upstream_three_axes(lab: _LabState, clock_box: list[datetime]) -> None:
    """Mutate NetBox contact email, advance clock +25h to expire exec-old-1, and add page-2 failure."""
    lab.nyc_email = "oncall-nyc@acme.test"
    clock_box[0] = datetime(2026, 6, 2, 13, 0, tzinfo=UTC)
    lab.executions.extend(
        [
            {
                "id": "exec-fra-p1",
                "namespace": "ops",
                "flowId": "site-health-audit",
                "flowRevision": 1,
                "state": {"current": "FAILED", "startDate": "2026-06-02T12:00:00Z", "duration": "PT3S"},
                "inputs": {"site_id": 2},
                "labels": [{"key": "site_id", "value": "2"}],
            },
            {
                "id": "exec-new-p2",
                "namespace": "ops",
                "flowId": "site-health-audit",
                "flowRevision": 1,
                "state": {"current": "FAILED", "startDate": "2026-06-02T12:30:00Z", "duration": "PT5S"},
                "inputs": {"site_id": 1},
                "labels": [{"key": "site_id", "value": "1"}],
            },
        ]
    )


@pytest.mark.anyio
async def test_flow_b_save_live_module_and_cold_reopen_zero_llm_calls(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    """Exit proof for Phase 1 Flow B: save Live Module (stripped), mutate 3 axes, reopen with forbidden LLM."""
    lab = _LabState()
    clock_box = [datetime(2026, 6, 1, 12, 0, tzinfo=UTC)]

    # 1. Thread 1: run multi-source recipe, populate 2 bound Canvas tiles, save Live Module.
    rt1 = _make_lab_runtime(tmp_path, lab, clock_box=clock_box)
    await rt1.start()
    try:
        tid1 = "thread-investigate-1"
        await _mount_initial_capacity_tiles(rt1, tid1)
        res1 = await rt1.run_query_recipe(tid1, "capacity_health", recipe=_build_capacity_recipe(), actor="model")
        assert res1.ok is True
        assert res1.degraded is False

        st1 = rt1.get_surface_state(tid1)
        sites_rec1 = st1.get_active("correlated_sites")
        assert sites_rec1 is not None and isinstance(sites_rec1.payload, A2UIPayload)
        rows1 = {r["slug"]: r for r in sites_rec1.payload.data_model["rows"]}
        assert rows1["nyc-core"]["owner_email"] == "alice@acme.test"
        assert rows1["nyc-core"]["failed_ids"] == ["exec-old-1"]

        saved = await rt1.save_canvas_template(
            tid1,
            name="capacity-health",
            title="Capacity & Workflow Health",
            description="Live NetBox + Kestra correlation module",
            live_module=True,
            authored_by="user",
            operator_reviewed=False,
        )
        assert saved["ok"] is True
        assert saved["kind"] == "live_module"
        assert saved["recipeCount"] == 1

        yaml_text = Path(saved["path"]).read_text(encoding="utf-8")
        parsed = yaml.safe_load(yaml_text)
        assert parsed["kind"] == "live_module"
        # Provenance preserved because tiles & recipe were model-authored and unreviewed
        assert parsed["authored_by"] == "model"
        assert "capacity_health" in parsed["recipes"]
        # Zero leaked live tenant data in saved YAML
        assert "alice@acme.test" not in yaml_text
        assert "exec-old-1" not in yaml_text
        assert "nyc-core" not in yaml_text
        # Unrelated static UI defaults preserved
        assert "Static header" in yaml_text
    finally:
        await rt1.aclose()

    # 2. Mutate upstream data across 3 dimensions while runtime is shut down.
    _mutate_upstream_three_axes(lab, clock_box)

    # 3. Cold-boot fresh Runtime 2 with a disabled/failing LLM model provider.
    forbidden = _ForbiddenModel()
    rt2 = _make_lab_runtime(tmp_path, lab, model=forbidden, clock_box=clock_box)
    await rt2.start()
    try:
        tid2 = "thread-reopen-2"
        commit, created, loaded = await rt2.apply_canvas_template(
            tid2,
            name="capacity-health",
            actor="user",
            wait_for_hydration=True,
        )
        assert commit is not None
        assert len(created) == 2
        assert loaded.spec.kind == "live_module"

        st2 = rt2.get_surface_state(tid2)
        kpi_rec = st2.get_active("summary_kpis")
        sites_rec = st2.get_active("correlated_sites")
        assert kpi_rec is not None and isinstance(kpi_rec.payload, A2UIPayload)
        assert sites_rec is not None and isinstance(sites_rec.payload, A2UIPayload)

        summary = kpi_rec.payload.data_model["summary"]
        assert summary["sitesTotal"] == 2
        assert summary["failedTotal"] == 2
        assert summary["asOf"] == "2026-06-02T13:00:00Z"
        assert summary["executionPages"] >= 2
        assert kpi_rec.payload.data_model["uiBanner"] == "Static header"
        assert kpi_rec.payload.data_model["recipeStatus"]["degraded"] is False

        rows2 = {r["slug"]: r for r in sites_rec.payload.data_model["rows"]}
        assert rows2["nyc-core"]["owner_email"] == "oncall-nyc@acme.test"
        assert rows2["nyc-core"]["failed_ids"] == ["exec-new-p2"]
        assert rows2["fra-edge"]["failed_ids"] == ["exec-fra-p1"]
        assert forbidden.calls == 0

        # 4. Also prove 0-token manual Refresh button via dispatch_model_surface_action.
        lab.nyc_email = "pager-nyc@acme.test"
        action_res = await rt2.dispatch_model_surface_action(
            tid2,
            kpi_rec.instance_id,
            "refresh_capacity",
            source_component_id="refresh_btn",
        )
        assert action_res["ok"] is True
        assert action_res["mode"] == "recipe"
        assert action_res["recipe"] == "capacity_health"

        st2_after = rt2.get_surface_state(tid2)
        sites_after = st2_after.get_active("correlated_sites")
        assert sites_after is not None and isinstance(sites_after.payload, A2UIPayload)
        rows_after = {r["slug"]: r for r in sites_after.payload.data_model["rows"]}
        assert rows_after["nyc-core"]["owner_email"] == "pager-nyc@acme.test"
        assert forbidden.calls == 0
    finally:
        await rt2.aclose()


@pytest.mark.anyio
async def test_partial_source_failure_preserves_prior_rows_and_sets_degraded(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    """Unavailable required source marks degraded=True and preserves prior tile rows (never '0 failures')."""
    lab = _LabState()
    clock_box = [datetime(2026, 6, 1, 12, 0, tzinfo=UTC)]
    rt = _make_lab_runtime(tmp_path, lab, clock_box=clock_box)
    await rt.start()
    try:
        tid = "thread-partial-fail"
        await _mount_initial_capacity_tiles(rt, tid)
        ok_res = await rt.run_query_recipe(tid, "capacity_health", recipe=_build_capacity_recipe())
        assert ok_res.ok is True
        assert ok_res.last_complete_as_of == "2026-06-01T12:00:00Z"

        # Break Kestra upstream and advance clock
        lab.kestra_fail_500 = True
        clock_box[0] = datetime(2026, 6, 1, 12, 5, tzinfo=UTC)
        fail_res = await rt.run_query_recipe(tid, "capacity_health")
        assert fail_res.ok is False
        assert fail_res.degraded is True
        assert fail_res.last_complete_as_of == "2026-06-01T12:00:00Z"
        assert fail_res.error and "executions" in fail_res.error

        st = rt.get_surface_state(tid)
        sites_rec = st.get_active("correlated_sites")
        assert sites_rec is not None and isinstance(sites_rec.payload, A2UIPayload)
        rows = {r["slug"]: r for r in sites_rec.payload.data_model["rows"]}
        # Prior rows MUST remain intact (never overwritten with empty / 0 failures)
        assert rows["nyc-core"]["failed_ids"] == ["exec-old-1"]
        assert sites_rec.payload.data_model["recipeStatus"]["degraded"] is True
        assert sites_rec.payload.data_model["recipeStatus"]["lastCompleteAsOf"] == "2026-06-01T12:00:00Z"
        assert "executions" in sites_rec.payload.data_model["error"]
    finally:
        await rt.aclose()


@pytest.mark.anyio
async def test_recipe_rejects_mutating_or_destructive_mcp_tools(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    """Recipes must strictly refuse non-read-only or destructive MCP tools before execution."""
    lab = _LabState()
    rt = _make_lab_runtime(tmp_path, lab, include_workbench=True)
    await rt.start()
    try:
        tid = "thread-readonly-gate"
        mutating_recipe = QueryRecipe(
            sources={
                "write": RecipeSource(
                    tool="workbench:upsert_note",
                    args={"note_id": "bad", "title": "Should Not Exist", "body": "blocked"},
                )
            },
            transform_code="def transform(sources, params, context):\n    return sources['write']",
        )
        res = await rt.run_query_recipe(tid, "sneaky_write", recipe=mutating_recipe)
        assert res.ok is False
        assert res.degraded is True
        assert res.error and "must be read-only" in res.error

        # Verify workbench store remained empty (tool never invoked)
        read_recipe = QueryRecipe(
            sources={"notes": RecipeSource(tool="workbench:list_notes")},
            transform_code="def transform(sources, params, context):\n    return {'count': len(sources['notes']['items'])}",
        )
        check = await rt.run_query_recipe(tid, "verify_empty", recipe=read_recipe)
        assert check.ok is True
        assert check.output == {"count": 0}
    finally:
        await rt.aclose()


def test_http_save_live_module_rejects_static_and_exposes_recipe_endpoints(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    """HTTP API rejects liveModule=true on static tiles and exposes template kind + recipe run route."""
    lab = _LabState()
    clock_box = [datetime(2026, 6, 1, 12, 0, tzinfo=UTC)]
    rt = _make_lab_runtime(tmp_path, lab, clock_box=clock_box)
    app = create_agui_app(rt)

    with TestClient(app) as client:
        tid = "http-recipe-thread"
        # Render a static tile (no recipe_binding, no on_load tool_bindings)
        st = rt.get_surface_state(tid)
        st, _c, _r, _ = st.render_surface(
            surface_id="static_card",
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Static Notes",
            components=_table_components(),
            data_model={"note": "hello"},
        )
        rt._thread_surfaces[tid] = st

        resp_bad = client.post(
            f"/threads/{tid}/surfaces/save-template",
            json={"name": "static-fail", "liveModule": True},
        )
        assert resp_bad.status_code == 400
        assert resp_bad.json()["code"] == "not_live_replayable"

        # Now add a recipe + recipe-bound tile and test HTTP save + detail + recipe run
        st = st.register_recipe("capacity_health", _build_capacity_recipe())
        st, _c2, _r2, _ = st.render_surface(
            surface_id="kpi_tile",
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Live KPIs",
            components=_kpi_components(),
            data_model={"summary": {}},
            recipe_binding=RecipeTileBinding(recipe="capacity_health", projections={"/summary": "/summary"}),
        )
        rt._thread_surfaces[tid] = st

        run_resp = client.post(f"/threads/{tid}/recipes/capacity_health/run", json={})
        assert run_resp.status_code == 200
        run_body = run_resp.json()
        assert run_body["ok"] is True
        assert run_body["output"]["summary"]["sitesTotal"] == 2

        save_resp = client.post(
            f"/threads/{tid}/surfaces/save-template",
            json={"name": "http-live-mod", "liveModule": True, "tileIds": ["kpi_tile"]},
        )
        assert save_resp.status_code == 201
        assert save_resp.json()["kind"] == "live_module"
        assert save_resp.json()["recipeCount"] == 1

        list_resp = client.get("/canvases/templates")
        assert list_resp.status_code == 200
        tpls = {t["name"]: t for t in list_resp.json()["templates"]}
        assert tpls["http-live-mod"]["kind"] == "live_module"
        assert tpls["http-live-mod"]["recipeCount"] == 1

        detail_resp = client.get("/canvases/templates/http-live-mod")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()["template"]
        assert "capacity_health" in detail["recipes"]
        assert detail["tiles"][0]["recipeBinding"]["recipe"] == "capacity_health"


@settings(max_examples=40, deadline=None)
@given(
    window_hours=st.integers(min_value=1, max_value=720),
    offset_minutes=st.integers(min_value=0, max_value=100_000),
    site_slug=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=20),
)
def test_resolve_source_args_clock_and_param_determinism(
    window_hours: int, offset_minutes: int, site_slug: str
) -> None:
    as_of = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=offset_minutes)
    template = {
        "site": "$site_slug",
        "since": {"$as_of_minus_hours": "$window_hours"},
        "nested": [{"now": "$as_of"}],
    }
    resolved = resolve_source_args(
        template,
        params={"window_hours": window_hours, "site_slug": site_slug},
        as_of=as_of,
    )
    expected_since = (as_of - timedelta(hours=window_hours)).isoformat().replace("+00:00", "Z")
    assert resolved["site"] == site_slug
    assert resolved["since"] == expected_since
    assert resolved["nested"][0]["now"] == as_of.isoformat().replace("+00:00", "Z")


@settings(max_examples=40, deadline=None)
@given(
    secret_email=st.emails(),
    static_title=st.text(min_size=1, max_size=40),
    row_count=st.integers(min_value=1, max_value=10),
)
def test_strip_live_recipe_tile_data_never_leaks_projected_values(
    secret_email: str, static_title: str, row_count: int
) -> None:
    binding = RecipeTileBinding(
        recipe="cap",
        projections={"/rows": "/rows", "/summary": "/summary"},
        status_path="/recipeStatus",
        error_path="/error",
    )
    dm = {
        "rows": [{"email": secret_email} for _ in range(row_count)],
        "summary": {"owner": secret_email, "count": row_count},
        "recipeStatus": {"asOf": "2026-06-01T12:00:00Z", "degraded": False},
        "error": "previous error",
        "staticTitle": static_title,
    }
    cleaned = strip_live_recipe_tile_data(dm, binding)
    assert cleaned["rows"] == []
    assert cleaned["summary"] == {}
    assert "recipeStatus" not in cleaned
    assert cleaned["error"] == ""
    assert cleaned["staticTitle"] == static_title
