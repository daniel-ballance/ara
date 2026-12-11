"""Workspace policy belongs to the current workflow call, even with a shared catalog."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic_ai.workspaces import LocalWorkspaceBackend, Workspace, WorkspaceReadOnlyError

from ara._shims.main.dynamic_workflow import _build_workflow_agent, _LazyWorkflowAgent, _WorkflowToolset


def test_concurrent_workflows_keep_workspace_and_access_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = _build_workflow_agent({"name": "writer", "description": "Writes files"}).agent
    reader = _build_workflow_agent({"name": "reader", "description": "Reads files", "read_only": True}).agent

    async def write(data: bytes, *, workspace: Workspace) -> None:
        await workspace.write_bytes("result.txt", data)

    monkeypatch.setattr(_LazyWorkflowAgent, "resolve", lambda self: SimpleNamespace(run=write))
    barrier = asyncio.Barrier(2)

    async def dispatch(name, args, ctx, tool):
        await barrier.wait()
        await writer.run(args["data"])
        with pytest.raises(WorkspaceReadOnlyError):
            await reader.run(b"overwrite")

    toolset = _WorkflowToolset(SimpleNamespace(call_tool=dispatch))

    async def run(label: str) -> None:
        root = tmp_path / label
        root.mkdir()
        ctx = SimpleNamespace(workspace=Workspace(LocalWorkspaceBackend(root)))
        await toolset.call_tool("run_workflow", {"data": label.encode()}, ctx, None)

    async def exercise() -> None:
        await asyncio.gather(run("first"), run("second"))

    asyncio.run(exercise())
    for label in ("first", "second"):
        assert (tmp_path / label / "result.txt").read_text() == label


def test_cancelled_workflow_restores_callers_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    child = _build_workflow_agent({"name": "review", "description": "Review files"}).agent

    async def current_workspace(*, workspace=None):
        return workspace

    monkeypatch.setattr(_LazyWorkflowAgent, "resolve", lambda self: SimpleNamespace(run=current_workspace))

    async def cancel(name, args, ctx, tool):
        assert await child.run() is ctx.workspace
        raise asyncio.CancelledError

    async def exercise() -> None:
        toolset = _WorkflowToolset(SimpleNamespace(call_tool=cancel))
        ctx = SimpleNamespace(workspace=Workspace(LocalWorkspaceBackend(tmp_path)))
        with pytest.raises(asyncio.CancelledError):
            await toolset.call_tool("run_workflow", {}, ctx, None)
        assert await child.run() is None

    asyncio.run(exercise())
