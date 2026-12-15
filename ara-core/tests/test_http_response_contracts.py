"""Live ASGI contract tests validating HTTP response DTOs for Canvas, Modules, PageState, and Autonomy."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from httpx2 import ASGITransport, AsyncClient
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from ara.core.http.responses import (
    AutonomySnapshotResponse,
    ModuleSurfacesResponse,
    MountModuleResponse,
    PageStatePatchResponse,
    PageStateResponse,
    ThreadSurfacesProjectionResponse,
    extract_surfaces_projection,
)
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.anyio
async def test_canvas_and_module_http_responses_match_strict_wire_models(
    tmp_path: Path, ara_config_dir: Path
) -> None:
    del ara_config_dir
    canvases = tmp_path / ".ara" / "canvases"
    canvases.mkdir(parents=True)
    shutil.copyfile(ROOT / ".ara" / "canvases" / "workbench-console.yaml", canvases / "workbench-console.yaml")

    runtime = AraRuntime(Agent(TestModel()), workspace_dir=tmp_path, enable_persistence=False)
    await runtime.start()
    try:
        app = create_agui_app(runtime, serve_web=False)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Bare ThreadSurfacesProjection on GET /threads/{id}/surfaces
            thread_resp = await client.get(f"/threads/{runtime.thread_id}/surfaces")
            assert thread_resp.status_code == 200
            thread_model = ThreadSurfacesProjectionResponse.model_validate(thread_resp.json())
            assert thread_model.thread_id == runtime.thread_id
            assert extract_surfaces_projection(thread_resp.json()) == thread_resp.json()

            # 2. Enveloped MountModuleResponse on POST /modules/{id}/mount
            mount_resp = await client.post(
                "/modules/workbench-console/mount",
                json={"templateName": "workbench-console", "waitForHydration": False},
            )
            assert mount_resp.status_code == 200
            mount_model = MountModuleResponse.model_validate(mount_resp.json())
            assert mount_model.surfaces.thread_id == "mod:workbench-console"
            assert extract_surfaces_projection(mount_resp.json()) == mount_resp.json()["surfaces"]

            # 3. Enveloped ModuleSurfacesResponse on GET /modules/{id}/surfaces
            mod_resp = await client.get("/modules/workbench-console/surfaces")
            assert mod_resp.status_code == 200
            mod_model = ModuleSurfacesResponse.model_validate(mod_resp.json())
            assert mod_model.scope_id == "mod:workbench-console"
            assert extract_surfaces_projection(mod_resp.json()) == mod_resp.json()["surfaces"]

            # 4. PageState GET + PATCH envelopes
            ps_get = await client.get("/scopes/mod:workbench-console/views/win-1/page-state")
            assert ps_get.status_code == 200
            PageStateResponse.model_validate(ps_get.json())

            ps_patch = await client.patch(
                "/scopes/mod:workbench-console/views/win-1/page-state",
                json={"patch": {"/activeRecord": "note-1"}, "deletes": [], "writer": "user"},
            )
            assert ps_patch.status_code == 200
            PageStatePatchResponse.model_validate(ps_patch.json())

            # 5. Autonomy GET + PUT envelopes
            auto_get = await client.get("/runtime/autonomy")
            assert auto_get.status_code == 200
            AutonomySnapshotResponse.model_validate(auto_get.json())

            auto_put = await client.put("/runtime/autonomy", json={"mode": "observe"})
            assert auto_put.status_code == 200
            assert AutonomySnapshotResponse.model_validate(auto_put.json()).autonomy_mode == "observe"
    finally:
        await runtime.aclose()
