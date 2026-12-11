"""Exercise the checked-in reference Canvas through the same actions a client sends."""

from pathlib import Path
from shutil import copyfile
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from ara.core.mcp_plugin import MCPServerConfig, create_mcp_extension
from ara.core.plugins import PluginRegistry
from ara.core.session import AraRuntime
from ara.mcp.store import WorkbenchStore
from ara.mcp.workbench import WorkbenchSettings, build_workbench_server
from ara.trust import trust_workspace


def _no_generation(messages: Any, info: Any) -> Any:
    raise AssertionError("Workbench actions must run without model calls")


@pytest.mark.anyio
async def test_workbench_canvas(tmp_path: Path, ara_config_dir: Path) -> None:
    template = Path(".ara/canvases/workbench-console.yaml")
    (tmp_path / template.parent).mkdir(parents=True)
    copyfile(Path(__file__).resolve().parents[2] / template, tmp_path / template)
    trust_workspace(tmp_path)
    settings = WorkbenchSettings(database=str(tmp_path / "workbench.db"))
    server = MCPServerConfig(name="workbench", server=build_workbench_server(settings))
    registry = PluginRegistry(
        workspace_dir=tmp_path, builtins=[create_mcp_extension([server])],
        load_entry_points=False, allow_project_code=False,
    )
    runtime = AraRuntime(
        Agent(FunctionModel(_no_generation)), workspace_dir=tmp_path, plugins=registry, allow_extensions=True,
    )
    observer = WorkbenchStore(settings.database)
    await runtime.start()
    try:
        thread = "reference"
        _, tiles, _ = await runtime.apply_canvas_template(
            thread, name="workbench-console", actor="user", wait_for_hydration=True,
        )
        ids = {tile.surface_id: tile.instance_id for tile in tiles}
        assert set(ids) == {"notes_table", "note_editor", "job_runner", "jobs_table"}

        async def click(tile: str, action: str, button: str, **kwargs: Any) -> dict[str, Any]:
            return await runtime.dispatch_model_surface_action(
                thread, ids[tile], action, source_component_id=button, **kwargs,
            )

        form = {"note_id": "draft", "title": "Draft", "body": "First revision"}
        saved = await click("note_editor", "save_note", "save_btn", data_model={"form": form})
        assert saved["ok"], saved
        assert observer.get_note("draft").body == "First revision"

        async def preview() -> dict[str, Any]:
            result = await click("note_editor", "delete_note", "delete_btn", data_model={"form": form})
            assert result["code"] == "confirmation_required", result
            challenge = result["confirmation"]
            assert challenge["preview"]["title"] == "Draft"
            return {
                "confirmed": True,
                "confirmation_token": challenge["confirmationToken"],
                "plan_digest": challenge["planDigest"],
            }

        approval = await preview()
        observer.upsert_note(**{**form, "body": "Second revision"}, tags=[])
        stale = await click("note_editor", "delete_note", "delete_btn", **approval)
        assert not stale["ok"] and "plan_digest_mismatch" in str(stale)
        assert observer.get_note("draft").body == "Second revision"

        approval = await preview()
        deleted = await click("note_editor", "delete_note", "delete_btn", **approval)
        assert deleted["ok"], deleted
        assert observer.get_note("draft") is None
        duplicate = await click("note_editor", "delete_note", "delete_btn", **approval)
        assert duplicate["code"] == "stale_confirmation"

        job = await click("job_runner", "start_job", "run_btn", data_model={"form": {"name": "Index", "steps": 2}})
        assert job["ok"], job
        record = observer.list_jobs().items[0]
        assert record.status == "completed" and record.steps_completed == record.total_steps == 2
    finally:
        observer.close()
        await runtime.aclose()
