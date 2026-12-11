"""Exercise revision checks and replay through independent Workbench MCP connections."""

from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


@pytest.mark.anyio
async def test_guarded_delete_drift_and_durable_replay(tmp_path: Path) -> None:
    settings = WorkbenchSettings(database=str(tmp_path / "notes.db"))
    note = {"note_id": "release", "title": "Release", "body": "original"}
    args = {"note_id": "release", "confirm": True}
    async with Client(build_workbench_server(settings)) as first, Client(build_workbench_server(settings)) as second:
        await first.call_tool("upsert_note", note)
        plan = (await first.call_tool("preview_note_delete", args)).structured_content
        assert plan["title"] == "Release" and "body" not in plan
        assert "Release" in plan["summary"] and plan["updated_at"] in plan["summary"]
        await second.call_tool("upsert_note", {**note, "body": "edited"})
        request = {**args, "plan_digest": plan["plan_digest"], "idempotency_key": "request-1"}
        with pytest.raises(ToolError, match="plan_digest_mismatch"):
            await first.call_tool("delete_note", request)
        assert (await first.call_tool("get_note", {"note_id": "release"})).structured_content["body"] == "edited"
        fresh = (await first.call_tool("preview_note_delete", args)).structured_content
        request["plan_digest"] = fresh["plan_digest"]
        result = (await first.call_tool("delete_note", request)).structured_content
        assert result["deleted"]
        assert (await second.call_tool("list_notes", {})).structured_content["total"] == 0

    async with Client(build_workbench_server(settings)) as reopened:
        assert (await reopened.call_tool("delete_note", request)).structured_content == result
        await reopened.call_tool("upsert_note", note)
        assert (await reopened.call_tool("delete_note", request)).structured_content == result
        with pytest.raises(ToolError, match="different plan"):
            await reopened.call_tool("delete_note", {**request, "plan_digest": plan["plan_digest"]})
        assert (await reopened.call_tool("list_notes", {})).structured_content["total"] == 1
