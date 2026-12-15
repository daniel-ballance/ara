"""Reference FastMCP 4.2+ MCP 2.0 server ("Ara Workbench").

Demonstrates every idiom that makes a FastMCP 4 server integrate seamlessly
with Pydantic AI (`MCPToolset`, `CodeMode`, `IncludeToolReturnSchemas`,
`ToolOutputLimits`, `ReportToolErrors`) and Ara (`/mcp`):

1. **Typed Pydantic v2 inputs & `BaseModel` return schemas** — FastMCP 4
   publishes `outputSchema` automatically; Pydantic AI maps it into
   `ToolDefinition.return_schema` so `CodeMode` knows exact return fields.
2. **Explicit MCP `ToolAnnotations`** — `readOnlyHint=True` automatically
   unlocks `CodeMode(speculate: declared)` speculative execution with zero
   manual `SetToolMetadata` rules in `ara.yaml`.
3. **Tasks (`io.modelcontextprotocol/tasks`, SEP-2663) married with Events
   (`io.modelcontextprotocol/events`, SEP-3415)** — `run_job` executes
   asynchronously via `TasksExtension` (`task=True`) AND emits a typed
   `JobCompletedEvent` via `EventsExtension` when finished, so event-aware
   clients receive push completion without polling while standard MCP/Task
   clients still work out of the box.
4. **Human-in-the-loop Elicitation (`ctx.elicit`)** — `delete_note` asks for
   interactive user confirmation when `confirm` is omitted, degrading cleanly
   when connected to a client without elicitation support.
5. **MCP Skills (`io.modelcontextprotocol/skills`)** — bundled `Skill` with a
   supporting reference file served via `SkillCatalogProvider`.
6. **Resources, Resource Templates, Prompts, Lifespan, `ToolError` +
   `mask_error_details=True`, and dual `stdio` / Streamable `http` CLI.**

Zero Ara shims live in this file; it is portable, standalone MCP 2.0.
Install its optional dependencies with `uv sync --extra mcp` (or `--extra all`).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import typer
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from ara.mcp.store import (
    DeleteConfirmation,
    DeleteNoteResult,
    DeletePreview,
    JobList,
    JobRecord,
    Note,
    NoteList,
    utc_now,
    WorkbenchStore,
)

try:
    from fastmcp import Context, FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.server.elicitation import AcceptedElicitation
    from fastmcp.skills import Skill
    from fastmcp.skills.provider import SkillCatalogProvider
    from fastmcp_events import EventsExtension
    from fastmcp_tasks import TasksExtension
except ImportError as exc:  # pragma: no cover - guarded optional extra
    raise ImportError(
        "The Ara Workbench MCP server requires the `mcp` extra "
        "(`fastmcp[tasks,events]>=4.2.6`). Install it with:\n"
        "  uv sync --extra mcp"
    ) from exc


# ---------------------------------------------------------------------------
# Typed configuration (pydantic-settings)
# ---------------------------------------------------------------------------


class WorkbenchSettings(BaseSettings):
    """Configuration for the Ara Workbench MCP server (`ARA_MCP_WORKBENCH_*`)."""

    model_config = SettingsConfigDict(
        env_prefix="ARA_MCP_WORKBENCH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database: str = ".ara-workbench.db"
    """SQLite path (`:memory:` for ephemeral/in-process test servers)."""

    default_page_size: int = Field(default=20, ge=1, le=200)
    """Default pagination limit so list responses stay compact under `ToolOutputLimits`."""

    mask_error_details: bool = True
    """Hide unexpected tracebacks from clients while preserving explicit `ToolError` messages."""


# ---------------------------------------------------------------------------
# Bundled MCP Skill (`io.modelcontextprotocol/skills`)
# ---------------------------------------------------------------------------

_WORKBENCH_SKILL = Skill(
    name="workbench-ops",
    description="Best practices for using the Ara Workbench MCP server's notes, background jobs, and push events.",
    instructions=(
        "# Ara Workbench Operations\n\n"
        "1. Prefer `list_notes` / `get_note` / `list_jobs` for fast read-only lookups "
        "(annotated `readOnlyHint=True` so CodeMode speculates on them while streaming).\n"
        "2. Use `run_job` for multi-step background work. It executes as an MCP Task "
        "(`io.modelcontextprotocol/tasks`) and emits a `job.completed` event "
        "(`io.modelcontextprotocol/events`) on completion so subscribed hosts wake up "
        "without polling.\n"
        "3. `delete_note` is destructive and elicits explicit user confirmation when "
        "`confirm` is omitted.\n"
        "4. Inspect `references/patterns.md` for event subscription and pagination tips.\n"
    ),
    files={
        "references/patterns.md": (
            "# Workbench Integration Patterns\n\n"
            "- **Pagination:** Pass `next_offset` from `NoteList` until it is `null`.\n"
            "- **Event filtering:** Subscribe to `job.completed` with optional `job_id` "
            "or `status` subscription arguments to receive only matching completions.\n"
            "- **Resources:** Read `workbench://stats` or `workbench://notes/{note_id}` "
            "for direct read-only snapshots.\n"
        )
    },
)


# ---------------------------------------------------------------------------
# Server factory (pure FastMCP 4.2+, zero Ara-specific shims)
# ---------------------------------------------------------------------------

_SERVER_INSTRUCTIONS = (
    "Ara Workbench manages structured SQLite workspace notes and durable background jobs. "
    "Read tools (`list_notes`, `get_note`, `list_jobs`, `get_job`) are side-effect-free and "
    "return typed Pydantic schemas. `run_job` runs as a durable MCP Task and emits a "
    "`job.completed` MCP Event on completion, failure or cancellation."
)


class JobCompletedEvent(BaseModel):
    """Typed SEP-3415 event payload emitted when a workbench job reaches a terminal state."""

    job_id: str = Field(description="Identifier of the completed job.")
    name: str = Field(description="Job label.")
    status: Literal["completed", "failed", "cancelled"] = Field(description="Terminal status.")
    steps_completed: int = Field(description="Steps completed before termination.")
    total_steps: int = Field(description="Total steps requested.")
    summary: str = Field(description="Summary of the job output or error.")
    resource_uri: str = Field(description="Resource URI for inspecting workbench stats.")

    def for_subscription(
        self,
        *,
        job_id: str | None = None,
        status: Literal["completed", "failed", "cancelled"] | None = None,
    ) -> JobCompletedEvent | None:
        """Allow subscribers to filter push/poll streams by `job_id` and/or `status`."""
        if job_id is not None and self.job_id != job_id:
            return None
        if status is not None and self.status != status:
            return None
        return self


def build_workbench_server(
    settings: WorkbenchSettings | None = None,
    *,
    name: str = "ara-workbench",
) -> FastMCP:
    """Construct a fresh, self-contained Ara Workbench `FastMCP` 4 server instance.

    Returning a freshly constructed server per call keeps tests isolated (e.g.
    `WorkbenchSettings(database=":memory:")`) and avoids module-import side effects.
    """
    cfg = settings or WorkbenchSettings()
    store = WorkbenchStore(cfg.database)

    @asynccontextmanager
    async def _lifespan(_server: FastMCP) -> AsyncGenerator[dict[str, Any]]:
        store.open()
        try:
            yield {"store": store, "settings": cfg}
        finally:
            store.close()

    mcp = FastMCP(
        name=name,
        instructions=_SERVER_INSTRUCTIONS,
        lifespan=_lifespan,
        mask_error_details=cfg.mask_error_details,
    )

    # Register official MCP 2.0 extensions:
    # - `TasksExtension`: durable background execution (`io.modelcontextprotocol/tasks`, SEP-2663)
    # - `EventsExtension`: push + cursor-poll event stream (`io.modelcontextprotocol/events`, SEP-3415)
    # - `SkillCatalogProvider`: exposes `_WORKBENCH_SKILL` via `io.modelcontextprotocol/skills`
    #   AND `skill://workbench-ops/...` resources.
    tasks_ext = TasksExtension()
    events_ext = EventsExtension(push=True)
    mcp.add_extension(tasks_ext)
    mcp.add_extension(events_ext)
    mcp.add_provider(SkillCatalogProvider([_WORKBENCH_SKILL]))

    events_ext.event(
        "job.completed",
        description="Emitted the moment a `run_job` background task finishes, fails or is cancelled.",
    )(JobCompletedEvent)
    _register_read_tools(mcp, store, cfg)
    _register_note_write_tools(mcp, store)
    _register_job_tool(mcp, store, events_ext)
    _register_resources_and_prompts(mcp, store)
    return mcp


def _register_read_tools(mcp: FastMCP, store: WorkbenchStore, cfg: WorkbenchSettings) -> None:
    @mcp.tool(
        annotations={
            "title": "List Workspace Notes",
            "readOnlyHint": True,
            "idempotentHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    )
    async def list_notes(
        tag: Annotated[str | None, Field(description="Optional tag filter (case-insensitive).")] = None,
        query: Annotated[str | None, Field(description="Optional substring match on title/body.")] = None,
        limit: Annotated[int | None, Field(ge=1, le=200, description="Max notes per page.")] = None,
        offset: Annotated[int, Field(ge=0, description="Pagination offset from previous `next_offset`.")] = 0,
    ) -> NoteList:
        """List workspace notes with optional tag/text filtering and pagination."""
        return store.list_notes(
            tag=tag,
            query=query,
            limit=limit or cfg.default_page_size,
            offset=offset,
        )

    @mcp.tool(
        annotations={
            "title": "Get Workspace Note",
            "readOnlyHint": True,
            "idempotentHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    )
    async def get_note(
        note_id: Annotated[str, Field(min_length=1, description="Stable ID of the note to read.")],
    ) -> Note:
        """Fetch a single workspace note by ID; raises an actionable `ToolError` if missing."""
        note = store.get_note(note_id)
        if note is None:
            raise ToolError(
                f"Note {note_id!r} not found. Call `list_notes()` to inspect existing note IDs."
            )
        return note

    @mcp.tool(
        annotations={
            "title": "List Background Jobs",
            "readOnlyHint": True,
            "idempotentHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    )
    async def list_jobs(
        limit: Annotated[int, Field(ge=1, le=100, description="Max jobs to return.")] = 20,
    ) -> JobList:
        """List persisted workbench background jobs, newest first."""
        return store.list_jobs(limit=limit)

    @mcp.tool(
        annotations={
            "title": "Get Background Job",
            "readOnlyHint": True,
            "idempotentHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    )
    async def get_job(
        job_id: Annotated[str, Field(min_length=1, description="Unique ID of the job to inspect.")],
    ) -> JobRecord:
        """Fetch a single persisted workbench job by `job_id`."""
        record = store.get_job(job_id)
        if record is None:
            raise ToolError(
                f"Job {job_id!r} not found. Call `list_jobs()` to see recorded job IDs."
            )
        return record


def _register_note_write_tools(mcp: FastMCP, store: WorkbenchStore) -> None:
    @mcp.tool(
        annotations={
            "title": "Create or Update Note",
            "readOnlyHint": False,
            "idempotentHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    )
    async def upsert_note(
        note_id: Annotated[str, Field(min_length=1, description="Slug or unique identifier.")],
        title: Annotated[str, Field(min_length=1, description="Short note title.")],
        body: Annotated[str, Field(description="Markdown or plain-text note body.")],
        tags: Annotated[list[str] | None, Field(description="Optional list of tags.")] = None,
    ) -> Note:
        """Create or replace a structured workspace note."""
        return store.upsert_note(
            note_id=note_id.strip(),
            title=title.strip(),
            body=body,
            tags=list(tags or ()),
        )

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
    async def preview_note_delete(
        note_id: Annotated[str, Field(min_length=1)], confirm: bool | None = None,
    ) -> DeletePreview:
        """Inspect the saved revision. Accept the same inputs as delete_note without acting on confirm."""
        note = store.get_note(note_id)
        if note is None:
            raise ToolError(f"Cannot preview {note_id!r}: note does not exist.")
        return DeletePreview.for_note(note)

    @mcp.tool(
        annotations={
            "title": "Delete Workspace Note",
            "readOnlyHint": False,
            "idempotentHint": True,
            "destructiveHint": True,
            "openWorldHint": False,
        },
    )
    async def delete_note(
        ctx: Context,
        note_id: Annotated[str, Field(min_length=1, description="ID of the note to delete.")],
        confirm: Annotated[
            bool | None,
            Field(
                description=(
                    "Set `true` to confirm directly; omit to elicit interactive user confirmation "
                    "via MCP `ctx.elicit()`."
                )
            ),
        ] = None,
        plan_digest: Annotated[str | None, Field(pattern=r"^sha256:[0-9a-f]{64}$")] = None,
        idempotency_key: Annotated[str | None, Field(min_length=1, max_length=128)] = None,
    ) -> DeleteNoteResult:
        """Delete after confirmation. Pass the preview digest and a stable key for retryable requests."""
        if idempotency_key and not plan_digest:
            raise ToolError("An idempotency key requires a preview digest.")
        existing = store.get_note(note_id)
        if existing is None and not (confirm and plan_digest and idempotency_key):
            raise ToolError(f"Cannot delete {note_id!r}: note does not exist.")

        approved = confirm
        if approved is None:
            assert existing is not None
            try:
                elicitation = await ctx.elicit(
                    f"Permanently delete note {existing.id!r} ({existing.title!r})?",
                    response_type=DeleteConfirmation,
                )
            except Exception as exc:
                # Graceful fallback for clients that do not implement MCP elicitation.
                raise ToolError(
                    f"Client does not support interactive elicitation ({exc}). "
                    "Re-call `delete_note` with `confirm=true` after verifying with the user."
                ) from None

            if isinstance(elicitation, AcceptedElicitation):
                approved = bool(elicitation.data.confirm)
            else:
                return DeleteNoteResult(
                    id=note_id,
                    deleted=False,
                    reason=f"Deletion {elicitation.action} by user.",
                )

        if not approved:
            return DeleteNoteResult(
                id=note_id,
                deleted=False,
                reason="Deletion not confirmed.",
            )

        if plan_digest is None:
            assert existing is not None
            plan_digest = DeletePreview.for_note(existing).plan_digest
        try:
            store.delete_note(note_id, plan_digest, idempotency_key)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        return DeleteNoteResult(id=note_id, deleted=True, reason="Note deleted.")


async def _emit_job_completed(
    events: EventsExtension, job: JobRecord, *, status: Literal["completed", "failed", "cancelled"]
) -> None:
    await events.emit(
        JobCompletedEvent(
            job_id=job.job_id,
            name=job.name,
            status=status,
            steps_completed=job.steps_completed,
            total_steps=job.total_steps,
            summary=job.summary,
            resource_uri="workbench://stats",
        ),
        event_id=f"{job.job_id}:{status}",
    )


def _register_job_tool(mcp: FastMCP, store: WorkbenchStore, events_ext: EventsExtension) -> None:
    @mcp.tool(
        task=True,
        annotations={
            "title": "Run Background Workbench Job",
            "readOnlyHint": False,
            "idempotentHint": False,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    )
    async def run_job(
        ctx: Context,
        name: Annotated[str, Field(min_length=1, description="Human-readable label for this job.")],
        steps: Annotated[int, Field(ge=1, le=50, description="Number of staged work units.")] = 3,
        step_delay_seconds: Annotated[
            float,
            Field(ge=0.0, le=10.0, description="Simulated delay per step in seconds."),
        ] = 0.05,
        job_id: Annotated[
            str | None,
            Field(description="Optional caller-supplied job ID for event correlation."),
        ] = None,
        fail_at_step: Annotated[
            int | None,
            Field(ge=1, description="Optional 1-based step index to simulate failure."),
        ] = None,
    ) -> JobRecord:
        """Execute a durable multi-step MCP Task and emit `job.completed` on finish.

        Clients using `fastmcp[tasks]` can submit this tool asynchronously;
        clients also subscribed to `job.completed` via `fastmcp[events]`
        (SEP-3415 push delivery) receive immediate completion notifications
        without polling `tasks/get`.
        """
        resolved_id = (job_id or f"job-{uuid.uuid4().hex[:10]}").strip()
        def record(status: Literal["running", "completed", "failed", "cancelled"], count: int, summary: str) -> JobRecord:
            return store.save_job(JobRecord(
                job_id=resolved_id, name=name, status=status, steps_completed=count,
                total_steps=steps, summary=summary, updated_at=utc_now(),
            ))

        progress = record("running", 0, f"Started {name!r} ({steps} steps).")
        try:
            for step in range(1, steps + 1):
                if step_delay_seconds > 0:
                    await asyncio.sleep(step_delay_seconds)
                if fail_at_step == step:
                    break
                await ctx.report_progress(
                    progress=float(step), total=float(steps), message=f"{name}: step {step}/{steps}",
                )
                progress = record("running", step, f"Completed step {step}/{steps}.")
        except asyncio.CancelledError:
            # Commit before the next await. The client may already have disconnected.
            cancelled = record("cancelled", progress.steps_completed, f"Cancelled {name!r}.")
            try:
                await _emit_job_completed(events_ext, cancelled, status="cancelled")
            except Exception:
                logging.getLogger(__name__).exception("Could not publish cancellation for %s", resolved_id)
            raise

        if progress.steps_completed < steps:
            failed = record("failed", progress.steps_completed, f"Job {name!r} failed at step {step}/{steps}.")
            await _emit_job_completed(events_ext, failed, status="failed")
            return failed
        completed = record("completed", steps, f"Finished {name!r} cleanly in {steps} steps.")
        await _emit_job_completed(events_ext, completed, status="completed")
        return completed


def _register_resources_and_prompts(mcp: FastMCP, store: WorkbenchStore) -> None:
    @mcp.resource(
        "workbench://stats",
        name="workbench_stats",
        description="Current JSON count summary of workbench notes and background jobs.",
        mime_type="application/json",
    )
    async def workbench_stats_resource() -> str:
        return store.stats().model_dump_json(indent=2)

    @mcp.resource(
        "workbench://notes/{note_id}",
        name="workbench_note",
        description="Read a single workspace note directly as a JSON MCP resource.",
        mime_type="application/json",
    )
    async def workbench_note_resource(note_id: str) -> str:
        note = store.get_note(note_id)
        if note is None:
            raise ToolError(f"Resource workbench://notes/{note_id} not found.")
        return note.model_dump_json(indent=2)

    @mcp.prompt(
        name="triage_notes",
        description="Build a concise triage prompt over current workbench notes and recent jobs.",
    )
    async def triage_notes(
        tag: Annotated[str | None, Field(description="Optional tag to focus triage on.")] = None,
    ) -> str:
        notes = store.list_notes(tag=tag, limit=25)
        jobs = store.list_jobs(limit=10)
        lines = [
            f"Triage the Ara Workbench state (filter tag={tag!r}).",
            f"Notes ({notes.total}):",
        ]
        for n in notes.items:
            tag_str = f" [{', '.join(n.tags)}]" if n.tags else ""
            lines.append(f"- {n.id}: {n.title}{tag_str}")
        lines.append(f"Recent jobs ({jobs.total}):")
        for j in jobs.items:
            lines.append(f"- {j.job_id} ({j.status}): {j.name} — {j.summary}")
        lines.append(
            "Summarize priorities, flag any failed jobs, and suggest the next concrete action."
        )
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Dual-transport CLI (`uv run ara-mcp-workbench [--transport http]`)
# ---------------------------------------------------------------------------

cli = typer.Typer(
    help="Run the Ara Workbench reference FastMCP 4 (MCP 2.0) server over stdio or Streamable HTTP.",
    add_completion=False,
)


@cli.command()
def serve(
    transport: Annotated[
        Literal["stdio", "http"],
        typer.Option("--transport", "-t", help="MCP transport: 'stdio' (default) or 'http' (Streamable HTTP)."),
    ] = "stdio",
    host: Annotated[
        str,
        typer.Option("--host", help="Bind host when using --transport http."),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", "-p", help="Bind port when using --transport http."),
    ] = 8765,
    database: Annotated[
        str | None,
        typer.Option("--database", "-d", help="SQLite database path (overrides ARA_MCP_WORKBENCH_DATABASE)."),
    ] = None,
) -> None:
    """Start the Ara Workbench FastMCP 4 server."""
    settings = WorkbenchSettings()
    if database is not None:
        settings = settings.model_copy(update={"database": database})
    server = build_workbench_server(settings)
    if transport == "http":
        server.run(transport="http", host=host, port=port, show_banner=False)
    else:
        server.run(transport="stdio", show_banner=False)


def main() -> None:
    cli()


if __name__ == "__main__":  # pragma: no cover
    main()
