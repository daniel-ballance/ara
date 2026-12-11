"""Pure FastMCP 4 (MCP 2.0) contract tests for the Ara Workbench server.

These tests exercise `ara.mcp` alone: zero `ara.core`, `ara._shims`, or `pydantic_ai` imports.
Client/host bridges over this server are covered in `ara-core/tests/test_mcp_shims.py`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError

from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


def _fresh_server():
    return build_workbench_server(WorkbenchSettings(database=":memory:"))


def test_workbench_tools_schemas_annotations_and_crud() -> None:
    """Verify typed output schemas, readOnlyHint annotations, pagination, and ToolError."""

    async def _run() -> None:
        mcp = _fresh_server()
        async with Client(mcp) as client:
            tools = {t.name: t for t in await client.list_tools()}
            assert set(tools) == {
                "list_notes",
                "get_note",
                "list_jobs",
                "get_job",
                "upsert_note",
                "preview_note_delete",
                "delete_note",
                "run_job",
            }
            for read_tool in ("list_notes", "get_note", "list_jobs", "get_job", "preview_note_delete"):
                assert tools[read_tool].output_schema is not None
                assert tools[read_tool].annotations is not None
                assert tools[read_tool].annotations.read_only_hint is True

            assert tools["delete_note"].annotations is not None
            assert tools["delete_note"].annotations.destructive_hint is True

            # Upsert + paginate + filter + missing-note ToolError
            await client.call_tool(
                "upsert_note",
                {"note_id": "a", "title": "Alpha", "body": "First", "tags": ["Ops", "ops"]},
            )
            await client.call_tool(
                "upsert_note",
                {"note_id": "b", "title": "Beta", "body": "Second", "tags": ["Dev"]},
            )
            page1 = await client.call_tool("list_notes", {"limit": 1, "offset": 0})
            assert page1.structured_content is not None
            assert page1.structured_content["total"] == 2
            assert page1.structured_content["next_offset"] == 1

            filtered = await client.call_tool("list_notes", {"tag": "ops"})
            assert filtered.structured_content is not None
            assert [n["id"] for n in filtered.structured_content["items"]] == ["a"]

            with pytest.raises(ToolError, match="not found"):
                await client.call_tool("get_note", {"note_id": "missing"})

            deleted = await client.call_tool("delete_note", {"note_id": "a", "confirm": True})
            assert deleted.structured_content is not None
            assert deleted.structured_content["deleted"] is True

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("action", "content", "deleted"),
    [
        ("accept", {"confirm": True}, True),
        ("accept", {"confirm": False}, False),
        ("decline", None, False),
        ("cancel", None, False),
    ],
)
def test_delete_note_elicits_confirmation(action: str, content: Any, deleted: bool) -> None:
    """`delete_note` without `confirm` asks via `ctx.elicit()` and only deletes on accepted `confirm=True`."""
    prompts: list[str] = []

    async def _handler(message: str, _response_type: Any, _params: Any, _ctx: Any) -> ElicitResult:
        prompts.append(message)
        return ElicitResult(action=action, content=content)

    async def _run() -> None:
        async with Client(_fresh_server(), elicitation_handler=_handler, mode="legacy") as client:
            await client.call_tool("upsert_note", {"note_id": "n1", "title": "Plan", "body": "x"})
            result = await client.call_tool("delete_note", {"note_id": "n1"})
            assert result.structured_content is not None
            assert result.structured_content["deleted"] is deleted
            remaining = await client.call_tool("list_notes", {})
            assert remaining.structured_content is not None
            assert remaining.structured_content["total"] == (0 if deleted else 1)

    asyncio.run(_run())
    assert len(prompts) == 1 and "n1" in prompts[0]


def test_delete_note_without_elicitation_support_requires_explicit_confirm() -> None:
    """Clients lacking elicitation get a ToolError and the note survives until `confirm=true`."""

    async def _run() -> None:
        async with Client(_fresh_server()) as client:
            await client.call_tool("upsert_note", {"note_id": "n2", "title": "Keep", "body": "x"})
            with pytest.raises(ToolError, match="confirm=true"):
                await client.call_tool("delete_note", {"note_id": "n2"})
            assert (await client.call_tool("get_note", {"note_id": "n2"})).structured_content is not None
            done = await client.call_tool("delete_note", {"note_id": "n2", "confirm": True})
            assert done.structured_content is not None
            assert done.structured_content["deleted"] is True

    asyncio.run(_run())


@pytest.mark.anyio
async def test_cancel_running_task_records_terminal_status() -> None:
    from fastmcp_tasks import call_tool_task

    async with Client(_fresh_server()) as client:
        task = await call_tool_task(client, "run_job", {
            "job_id": "cancel-demo", "name": "Import", "steps": 50, "step_delay_seconds": 0.1,
        })

        async def wait_for_status(expected: str) -> dict[str, Any]:
            async with asyncio.timeout(5):
                while True:
                    jobs = (await client.call_tool("list_jobs", {})).structured_content["items"]
                    if jobs and jobs[0]["status"] == expected:
                        return jobs[0]
                    await asyncio.sleep(0.02)

        await wait_for_status("running")
        await task.cancel()
        job = await wait_for_status("cancelled")
        assert job["steps_completed"] < job["total_steps"]
