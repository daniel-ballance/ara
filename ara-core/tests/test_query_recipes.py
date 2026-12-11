"""End-to-end, safety, HTTP, and Hypothesis property tests for Phase 1 Query Recipes & Live Modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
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
    """Independent read sources for notebook owners and paginated background jobs."""

    owner_email: str = "alice@acme.test"
    jobs_unavailable: bool = False
    jobs: list[dict[str, Any]] = field(default_factory=lambda: [
        {"job_id": "job-old-1", "book_id": 1, "status": "FAILED", "at": "2026-06-01T10:00:00Z"},
        {"job_id": "job-ok-2", "book_id": 2, "status": "SUCCESS", "at": "2026-06-01T11:00:00Z"},
    ])


def _recipe_servers(lab: _LabState) -> list[MCPServerConfig]:
    notebooks = FastMCP("notebooks")
    jobs = FastMCP("jobs")
    read = {"readOnlyHint": True, "destructiveHint": False}

    @notebooks.tool(annotations=read)
    async def list_books() -> dict[str, Any]:
        return {"items": [{"book_id": 1, "slug": "drafts"}, {"book_id": 2, "slug": "published"}]}

    @notebooks.tool(annotations=read)
    async def list_contacts() -> dict[str, Any]:
        return {"items": [{"assigned_object_id": 1, "email": lab.owner_email}]}

    @jobs.tool(annotations=read)
    async def list_jobs(state: str, since: str, limit: int, offset: int) -> dict[str, Any]:
        if lab.jobs_unavailable:
            raise ToolError("Jobs temporarily unavailable")
        rows = [j for j in lab.jobs if j["status"] == state and j["at"] >= since]
        end = offset + limit
        return {"items": rows[offset:end], "next_offset": end if end < len(rows) else None}

    return [
        MCPServerConfig(name=name, server=server, enable_skills=False,
                        enable_resources_prompts=False, enable_elicitation=False)
        for name, server in [("notebooks", notebooks), ("jobs", jobs)]
    ]


_NOTEBOOK_RECIPE_TRANSFORM = """
def transform(sources, params, context):
    books = sources["books"]["items"]
    contacts = sources["contacts"]["items"]
    execs = sources["jobs"]["items"]

    owner_by_book = {}
    for c in contacts:
        sid = c.get("assigned_object_id")
        if sid is not None and sid not in owner_by_book:
            owner_by_book[sid] = c.get("email") or c.get("name") or ""

    failed_by_book = {}
    for ex in execs:
        sid = ex.get("book_id")
        if sid is not None:
            failed_by_book.setdefault(sid, []).append(ex["job_id"])

    rows = []
    for s in books:
        sid = s["book_id"]
        failed_ids = failed_by_book.get(sid, [])
        rows.append({
            "book_id": sid,
            "slug": s["slug"],
            "owner_email": owner_by_book.get(sid, ""),
            "failed_count": len(failed_ids),
            "failed_ids": failed_ids,
        })
    return {
        "summary": {
            "booksTotal": len(rows),
            "failedTotal": sum(r["failed_count"] for r in rows),
            "asOf": context["as_of"],
            "jobPages": sources["jobs"]["pages_fetched"],
        },
        "rows": rows,
    }
"""


def _build_notebook_recipe() -> QueryRecipe:
    return QueryRecipe(
        title="Notebook Jobs",
        authored_by="model",
        defaults={"window_hours": 24},
        sources={
            "books": RecipeSource(tool="notebooks:list_books"),
            "contacts": RecipeSource(tool="notebooks:list_contacts"),
            "jobs": RecipeSource(
                tool="jobs:list_jobs",
                args={"state": "FAILED", "since": {"$as_of_minus_hours": "$window_hours"}},
                paginate=True,
                page_size=1,
                max_pages=10,
            ),
        },
        transform_code=_NOTEBOOK_RECIPE_TRANSFORM,
    )


def _kpi_components() -> list[dict[str, Any]]:
    return [
        {"id": "root", "component": "Column", "children": ["headline", "refresh_btn"]},
        {"id": "headline", "component": "Text", "text": "Notebook Jobs"},
        {
            "id": "refresh_btn",
            "component": "Button",
            "child": "refresh_lbl",
            "action": {"event": {"name": "refresh_notebook"}},
        },
        {"id": "refresh_lbl", "component": "Text", "text": "Refresh"},
    ]


def _table_components() -> list[dict[str, Any]]:
    return [
        {"id": "root", "component": "Column", "children": ["tbl_title"]},
        {"id": "tbl_title", "component": "Text", "text": "Correlated Notebooks"},
    ]


def _make_lab_runtime(
    workspace: Path,
    lab: _LabState,
    *,
    model: Model | None = None,
    clock_box: list[datetime] | None = None,
    include_workbench: bool = False,
) -> AraRuntime:
    servers = _recipe_servers(lab)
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


async def _mount_initial_notebook_tiles(rt: AraRuntime, tid: str) -> None:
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
                recipe="notebook_health",
                projections={"/summary": "/summary"},
                refresh_action="refresh_notebook",
            ),
        )
        state, commit2, _r2, _ = state.render_surface(
            surface_id="correlated_books",
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Correlated Notebooks",
            components=_table_components(),
            data_model={"rows": [], "error": ""},
            recipe_binding=RecipeTileBinding(
                recipe="notebook_health",
                projections={"/rows": "/rows"},
                error_path="/error",
            ),
        )
        await rt._commit_surface_state(tid, state, commit1, commit2)


def _mutate_upstream_three_axes(lab: _LabState, clock_box: list[datetime]) -> None:
    """Change ownership, expire old jobs, and add a second page of failures."""
    lab.owner_email = "editor@acme.test"
    clock_box[0] = datetime(2026, 6, 2, 13, 0, tzinfo=UTC)
    lab.jobs.extend([
        {"job_id": "job-p1", "book_id": 2, "status": "FAILED", "at": "2026-06-02T12:00:00Z"},
        {"job_id": "job-p2", "book_id": 1, "status": "FAILED", "at": "2026-06-02T12:30:00Z"},
    ])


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
        await _mount_initial_notebook_tiles(rt1, tid1)
        res1 = await rt1.run_query_recipe(tid1, "notebook_health", recipe=_build_notebook_recipe(), actor="model")
        assert res1.ok is True
        assert res1.degraded is False

        st1 = rt1.get_surface_state(tid1)
        books_rec1 = st1.get_active("correlated_books")
        assert books_rec1 is not None and isinstance(books_rec1.payload, A2UIPayload)
        rows1 = {r["slug"]: r for r in books_rec1.payload.data_model["rows"]}
        assert rows1["drafts"]["owner_email"] == "alice@acme.test"
        assert rows1["drafts"]["failed_ids"] == ["job-old-1"]

        saved = await rt1.save_canvas_template(
            tid1,
            name="notebook-health",
            title="Notebook Jobs",
            description="Live Notes and Jobs correlation module",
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
        assert "notebook_health" in parsed["recipes"]
        # Zero leaked live tenant data in saved YAML
        assert "alice@acme.test" not in yaml_text
        assert "job-old-1" not in yaml_text
        assert "drafts" not in yaml_text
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
            name="notebook-health",
            actor="user",
            wait_for_hydration=True,
        )
        assert commit is not None
        assert len(created) == 2
        assert loaded.spec.kind == "live_module"

        st2 = rt2.get_surface_state(tid2)
        kpi_rec = st2.get_active("summary_kpis")
        books_rec = st2.get_active("correlated_books")
        assert kpi_rec is not None and isinstance(kpi_rec.payload, A2UIPayload)
        assert books_rec is not None and isinstance(books_rec.payload, A2UIPayload)

        summary = kpi_rec.payload.data_model["summary"]
        assert summary["booksTotal"] == 2
        assert summary["failedTotal"] == 2
        assert summary["asOf"] == "2026-06-02T13:00:00Z"
        assert summary["jobPages"] >= 2
        assert kpi_rec.payload.data_model["uiBanner"] == "Static header"
        assert kpi_rec.payload.data_model["recipeStatus"]["degraded"] is False

        rows2 = {r["slug"]: r for r in books_rec.payload.data_model["rows"]}
        assert rows2["drafts"]["owner_email"] == "editor@acme.test"
        assert rows2["drafts"]["failed_ids"] == ["job-p2"]
        assert rows2["published"]["failed_ids"] == ["job-p1"]
        assert forbidden.calls == 0

        # 4. Also prove 0-token manual Refresh button via dispatch_model_surface_action.
        lab.owner_email = "publisher@acme.test"
        action_res = await rt2.dispatch_model_surface_action(
            tid2,
            kpi_rec.instance_id,
            "refresh_notebook",
            source_component_id="refresh_btn",
        )
        assert action_res["ok"] is True
        assert action_res["mode"] == "recipe"
        assert action_res["recipe"] == "notebook_health"

        st2_after = rt2.get_surface_state(tid2)
        books_after = st2_after.get_active("correlated_books")
        assert books_after is not None and isinstance(books_after.payload, A2UIPayload)
        rows_after = {r["slug"]: r for r in books_after.payload.data_model["rows"]}
        assert rows_after["drafts"]["owner_email"] == "publisher@acme.test"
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
        await _mount_initial_notebook_tiles(rt, tid)
        ok_res = await rt.run_query_recipe(tid, "notebook_health", recipe=_build_notebook_recipe())
        assert ok_res.ok is True
        assert ok_res.last_complete_as_of == "2026-06-01T12:00:00Z"

        # Disconnect Jobs and advance clock
        lab.jobs_unavailable = True
        clock_box[0] = datetime(2026, 6, 1, 12, 5, tzinfo=UTC)
        fail_res = await rt.run_query_recipe(tid, "notebook_health")
        assert fail_res.ok is False
        assert fail_res.degraded is True
        assert fail_res.last_complete_as_of == "2026-06-01T12:00:00Z"
        assert fail_res.error and "jobs" in fail_res.error

        st = rt.get_surface_state(tid)
        books_rec = st.get_active("correlated_books")
        assert books_rec is not None and isinstance(books_rec.payload, A2UIPayload)
        rows = {r["slug"]: r for r in books_rec.payload.data_model["rows"]}
        # Prior rows MUST remain intact (never overwritten with empty / 0 failures)
        assert rows["drafts"]["failed_ids"] == ["job-old-1"]
        assert books_rec.payload.data_model["recipeStatus"]["degraded"] is True
        assert books_rec.payload.data_model["recipeStatus"]["lastCompleteAsOf"] == "2026-06-01T12:00:00Z"
        assert "jobs" in books_rec.payload.data_model["error"]
    finally:
        await rt.aclose()


@pytest.mark.anyio
async def test_recipe_rejects_mutating_or_destructive_mcp_tools(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    """Recipes must strictly refuse non-read-only or destructive MCP tools before job."""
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
        st = st.register_recipe("notebook_health", _build_notebook_recipe())
        st, _c2, _r2, _ = st.render_surface(
            surface_id="kpi_tile",
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Live KPIs",
            components=_kpi_components(),
            data_model={"summary": {}},
            recipe_binding=RecipeTileBinding(recipe="notebook_health", projections={"/summary": "/summary"}),
        )
        rt._thread_surfaces[tid] = st

        run_resp = client.post(f"/threads/{tid}/recipes/notebook_health/run", json={})
        assert run_resp.status_code == 200
        run_body = run_resp.json()
        assert run_body["ok"] is True
        assert run_body["output"]["summary"]["booksTotal"] == 2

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
        assert "notebook_health" in detail["recipes"]
        assert detail["tiles"][0]["recipeBinding"]["recipe"] == "notebook_health"


@settings(max_examples=40, deadline=None)
@given(
    window_hours=st.integers(min_value=1, max_value=720),
    offset_minutes=st.integers(min_value=0, max_value=100_000),
    book_slug=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=20),
)
def test_resolve_source_args_clock_and_param_determinism(
    window_hours: int, offset_minutes: int, book_slug: str
) -> None:
    as_of = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=offset_minutes)
    template = {
        "book": "$book_slug",
        "since": {"$as_of_minus_hours": "$window_hours"},
        "nested": [{"now": "$as_of"}],
    }
    resolved = resolve_source_args(
        template,
        params={"window_hours": window_hours, "book_slug": book_slug},
        as_of=as_of,
    )
    expected_since = (as_of - timedelta(hours=window_hours)).isoformat().replace("+00:00", "Z")
    assert resolved["book"] == book_slug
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
