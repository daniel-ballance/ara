"""Tests for Option B Multi-Project Hub, ProjectRegistry, Scratch, and `/p/{project_id}/*` proxy."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ara.core.hub import ChildWorker, ProjectHub
from ara.core.projects import SCRATCH_PROJECT_ID, Project, ProjectRegistry, browse_directories
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore


def _make_runtime(workspace: Path, tag: str) -> AraRuntime:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        del messages
        yield f"from:{tag}:{workspace.name}"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream), name=f"agent-{tag}")
    return AraRuntime(
        agent,
        workspace_dir=workspace,
        session_store=SessionStore(workspace / ".sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )


def test_project_registry_crud_and_directory_browser(tmp_path: Path) -> None:
    proj_a = tmp_path / "alpha"
    proj_b = tmp_path / "beta"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_b / ".git").mkdir()

    reg = ProjectRegistry(
        registry_path=tmp_path / "projects.json",
        scratch_dir=tmp_path / "scratch",
    )
    primary = reg.ensure_workspace(proj_a, agent="ara")
    assert primary.name == "alpha"
    assert reg.registry_path.is_file()

    added = reg.add(str(proj_b), name="Beta App", agent="py")
    assert added.name == "Beta App"
    assert added.agent == "py"

    listed = reg.list(primary_id=primary.id)
    assert listed[0].id == SCRATCH_PROJECT_ID
    assert listed[0].is_scratch is True
    assert listed[0].agent == "py"
    assert [p.name for p in listed[1:]] == ["alpha", "Beta App"]

    updated = reg.update(added.id, name="Beta Renamed")
    assert updated.name == "Beta Renamed"

    with pytest.raises(ValueError):
        reg.remove(SCRATCH_PROJECT_ID)
    with pytest.raises(ValueError):
        reg.remove(primary.id, primary_id=primary.id)

    assert reg.remove(added.id, primary_id=primary.id) is True
    assert reg.get(added.id) is None

    listing = browse_directories(str(tmp_path))
    names = {e["name"]: e["isGit"] for e in listing["entries"]}
    assert names["alpha"] is False
    assert names["beta"] is True


@pytest.mark.anyio
async def test_hub_proxies_primary_secondary_and_scratch_concurrently(tmp_path: Path) -> None:
    proj_a = tmp_path / "repo-a"
    proj_b = tmp_path / "repo-b"
    scratch_dir = tmp_path / "scratch-ws"
    proj_a.mkdir()
    proj_b.mkdir()

    primary_rt = _make_runtime(proj_a, "primary")
    child_runtimes: list[AraRuntime] = []

    async def _factory(proj: Project) -> ChildWorker:
        rt = _make_runtime(Path(proj.path), proj.id)
        child_runtimes.append(rt)
        child_app = create_agui_app(rt, auth_token="child-secret", serve_web=False)
        return ChildWorker(
            project_id=proj.id,
            base_url=f"http://child-{proj.id}.local",
            token="child-secret",
            asgi_app=child_app,
        )

    reg = ProjectRegistry(registry_path=tmp_path / "projects.json", scratch_dir=scratch_dir)
    hub = ProjectHub(primary_workspace=proj_a, registry=reg, child_factory=_factory)
    app = create_agui_app(primary_rt, serve_web=False, hub=hub)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://hub.local",
    ) as client:
        # Health advertises hub + Scratch + primary project
        h = await client.get("/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["hubEnabled"] is True
        primary_id = hdata["primaryProjectId"]
        assert any(p["id"] == SCRATCH_PROJECT_ID for p in hdata["projects"])

        # Register project B via API
        add_resp = await client.post("/projects", json={"path": str(proj_b), "name": "Repo B"})
        assert add_resp.status_code == 201
        proj_b_id = add_resp.json()["project"]["id"]

        # Primary via `/p/{primary_id}/health` routes in-process without spawning a child
        p_health = await client.get(f"/p/{primary_id}/health")
        assert p_health.status_code == 200
        assert p_health.json()["workspaceName"] == "repo-a"
        assert len(child_runtimes) == 0

        # Proxy SSE runs across primary, secondary project B, and Scratch concurrently!
        async def _post_run(prefix: str, tid: str) -> str:
            r = await client.post(
                f"{prefix}/ag-ui",
                json={
                    "threadId": tid,
                    "runId": f"run-{tid}",
                    "state": {},
                    "messages": [{"id": f"u-{tid}", "role": "user", "content": "hi"}],
                    "tools": [],
                    "context": [],
                    "forwardedProps": {},
                },
            )
            assert r.status_code == 200
            return r.text

        res_a, res_b, res_s = await asyncio.gather(
            _post_run(f"/p/{primary_id}", "t-a"),
            _post_run(f"/p/{proj_b_id}", "t-b"),
            _post_run(f"/p/{SCRATCH_PROJECT_ID}", "t-s"),
        )
        assert "from:primary:repo-a" in res_a
        assert f"from:{proj_b_id}:repo-b" in res_b
        assert f"from:{SCRATCH_PROJECT_ID}:scratch-ws" in res_s

        # Directory browser API works
        dirs = await client.get("/fs/dirs", params={"path": str(tmp_path)})
        assert dirs.status_code == 200
        assert any(e["name"] == "repo-b" for e in dirs.json()["entries"])

        # Removing project B cleans up its worker
        del_resp = await client.delete(f"/projects/{proj_b_id}")
        assert del_resp.status_code == 200
        assert proj_b_id not in hub._workers

    await hub.aclose()
    await primary_rt.aclose()
    for rt in child_runtimes:
        await rt.aclose()
