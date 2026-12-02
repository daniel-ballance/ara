"""Reference FastMCP 4.2+ MCP 2.0 server ("Ara Workbench").

Demonstrates every idiom that makes a FastMCP 4 server integrate seamlessly
with Pydantic AI (`MCPToolset`, `CodeMode`, `IncludeToolReturnSchemas`,
`ToolOutputLimits`, `ReportToolErrors`) and Pax (`/mcp`):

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
import sqlite3
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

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
        "(`fastmcp[tasks,events]>=4.0.0`). Install it with:\n"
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
# Typed Pydantic v2 return schemas (exported as MCP `outputSchema`)
# ---------------------------------------------------------------------------


class Note(BaseModel):
    """A structured workspace note persisted in SQLite."""

    id: str = Field(description="Stable slug or UUID identifying the note.")
    title: str = Field(description="Short human-readable note title.")
    body: str = Field(description="Markdown or plain-text note contents.")
    tags: list[str] = Field(default_factory=list, description="Normalized lowercase tags.")
    updated_at: str = Field(description="ISO-8601 UTC timestamp of the latest update.")


class NoteList(BaseModel):
    """Paginated listing of workspace notes."""

    items: list[Note] = Field(description="Notes matching the query on this page.")
    total: int = Field(description="Total matching notes across all pages.")
    next_offset: int | None = Field(
        default=None,
        description="Offset to pass for the next page, or null when no more results exist.",
    )


class DeleteNoteResult(BaseModel):
    """Result of deleting a workspace note."""

    id: str = Field(description="Identifier of the note targeted for deletion.")
    deleted: bool = Field(description="True if the note was removed; False if declined or cancelled.")
    reason: str = Field(description="Human-readable explanation of the outcome.")


class JobRecord(BaseModel):
    """Persisted record of a background workbench job."""

    job_id: str = Field(description="Unique identifier for the job.")
    name: str = Field(description="Short job label.")
    status: Literal["running", "completed", "failed"] = Field(
        description="Current lifecycle status of the job."
    )
    steps_completed: int = Field(description="Number of work units completed so far.")
    total_steps: int = Field(description="Total planned work units.")
    summary: str = Field(description="Final or latest progress summary.")
    updated_at: str = Field(description="ISO-8601 UTC timestamp of the latest state transition.")


class JobList(BaseModel):
    """Paginated listing of persisted workbench jobs."""

    items: list[JobRecord] = Field(description="Jobs on this page, newest first.")
    total: int = Field(description="Total recorded jobs.")


class WorkbenchStats(BaseModel):
    """Compact health and count summary served via the `workbench://stats` resource."""

    notes_count: int
    jobs_total: int
    jobs_completed: int
    jobs_failed: int
    database: str


class DeleteConfirmation(BaseModel):
    """Elicitation schema requested from the user before destructive note deletion."""

    confirm: bool = Field(
        default=False,
        title="Confirm Note Deletion",
        description="Set to true to permanently delete the note.",
    )


# ---------------------------------------------------------------------------
# SQLite storage (lifespan-owned, WAL-enabled, safe for background workers)
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class _WorkbenchStore:
    """Thread-safe SQLite store supporting both file paths and `:memory:`."""

    def __init__(self, database: str) -> None:
        self._database = database
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    @property
    def database(self) -> str:
        return self._database

    def open(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            if self._database != ":memory:":
                db_path = Path(self._database).expanduser()
                db_path.parent.mkdir(parents=True, exist_ok=True)
                target = str(db_path)
            else:
                target = ":memory:"
            conn = sqlite3.connect(target, timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            if self._database != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    tags TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    steps_completed INTEGER NOT NULL,
                    total_steps INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.commit()
            self._conn = conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.open()
        assert self._conn is not None
        return self._conn

    @staticmethod
    def _row_to_note(row: sqlite3.Row) -> Note:
        raw_tags = str(row["tags"]).strip()
        tags = [t for t in raw_tags.split(",") if t] if raw_tags else []
        return Note(
            id=str(row["id"]),
            title=str(row["title"]),
            body=str(row["body"]),
            tags=tags,
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> JobRecord:
        status = str(row["status"])
        assert status in ("running", "completed", "failed")
        return JobRecord(
            job_id=str(row["job_id"]),
            name=str(row["name"]),
            status=status,  # type: ignore[arg-type]
            steps_completed=int(row["steps_completed"]),
            total_steps=int(row["total_steps"]),
            summary=str(row["summary"]),
            updated_at=str(row["updated_at"]),
        )

    def upsert_note(self, *, note_id: str, title: str, body: str, tags: list[str]) -> Note:
        normalized_tags = sorted({t.strip().lower() for t in tags if t.strip()})
        now = _utc_now()
        with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO notes (id, title, body, tags, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    body = excluded.body,
                    tags = excluded.tags,
                    updated_at = excluded.updated_at
                """,
                (note_id, title, body, ",".join(normalized_tags), now),
            )
            conn.commit()
        return Note(id=note_id, title=title, body=body, tags=normalized_tags, updated_at=now)

    def get_note(self, note_id: str) -> Note | None:
        with self._lock:
            conn = self._ensure_conn()
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return self._row_to_note(row) if row is not None else None

    def list_notes(
        self, *, tag: str | None = None, query: str | None = None, limit: int = 20, offset: int = 0
    ) -> NoteList:
        with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute("SELECT * FROM notes ORDER BY updated_at DESC, id ASC").fetchall()
        notes = [self._row_to_note(r) for r in rows]
        if tag:
            needle_tag = tag.strip().lower()
            notes = [n for n in notes if needle_tag in n.tags]
        if query:
            needle = query.strip().lower()
            notes = [
                n for n in notes if needle in n.title.lower() or needle in n.body.lower()
            ]
        total = len(notes)
        page = notes[offset : offset + limit]
        next_offset = offset + len(page) if offset + len(page) < total else None
        return NoteList(items=page, total=total, next_offset=next_offset)

    def delete_note(self, note_id: str) -> bool:
        with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.commit()
            return cur.rowcount > 0

    def save_job(self, record: JobRecord) -> JobRecord:
        with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO jobs (job_id, name, status, steps_completed, total_steps, summary, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    name = excluded.name,
                    status = excluded.status,
                    steps_completed = excluded.steps_completed,
                    total_steps = excluded.total_steps,
                    summary = excluded.summary,
                    updated_at = excluded.updated_at
                """,
                (
                    record.job_id,
                    record.name,
                    record.status,
                    record.steps_completed,
                    record.total_steps,
                    record.summary,
                    record.updated_at,
                ),
            )
            conn.commit()
        return record

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            conn = self._ensure_conn()
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row is not None else None

    def list_jobs(self, *, limit: int = 20) -> JobList:
        with self._lock:
            conn = self._ensure_conn()
            total = int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC, job_id ASC LIMIT ?", (limit,)
            ).fetchall()
        return JobList(items=[self._row_to_job(r) for r in rows], total=total)

    def stats(self) -> WorkbenchStats:
        with self._lock:
            conn = self._ensure_conn()
            notes_count = int(conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0])
            jobs_total = int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
            jobs_completed = int(
                conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'completed'").fetchone()[0]
            )
            jobs_failed = int(
                conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'failed'").fetchone()[0]
            )
        return WorkbenchStats(
            notes_count=notes_count,
            jobs_total=jobs_total,
            jobs_completed=jobs_completed,
            jobs_failed=jobs_failed,
            database=self._database,
        )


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
    "`job.completed` MCP Event upon completion or failure."
)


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
    store = _WorkbenchStore(cfg.database)

    @asynccontextmanager
    async def _lifespan(_server: FastMCP) -> AsyncIterator[dict[str, Any]]:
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

    @events_ext.event(
        "job.completed",
        description="Emitted the moment a `run_job` background task finishes or fails.",
    )
    class JobCompletedEvent(BaseModel):
        """Typed SEP-3415 event payload emitted when a workbench job reaches a terminal state."""

        job_id: str = Field(description="Identifier of the completed job.")
        name: str = Field(description="Job label.")
        status: Literal["completed", "failed"] = Field(description="Terminal status.")
        steps_completed: int = Field(description="Steps completed before termination.")
        total_steps: int = Field(description="Total steps requested.")
        summary: str = Field(description="Summary of the job output or error.")
        resource_uri: str = Field(description="Resource URI for inspecting workbench stats.")

        def for_subscription(
            self,
            *,
            job_id: str | None = None,
            status: Literal["completed", "failed"] | None = None,
        ) -> JobCompletedEvent | None:
            """Allow subscribers to filter push/poll streams by `job_id` and/or `status`."""
            if job_id is not None and self.job_id != job_id:
                return None
            if status is not None and self.status != status:
                return None
            return self

    # --- Read-only tools (annotated `readOnlyHint=True` for CodeMode speculation) ---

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

    # --- Mutating tools ---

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
    ) -> DeleteNoteResult:
        """Delete a workspace note, eliciting user confirmation when `confirm` is omitted."""
        existing = store.get_note(note_id)
        if existing is None:
            raise ToolError(f"Cannot delete {note_id!r}: note does not exist.")

        approved = confirm
        if approved is None:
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

        removed = store.delete_note(note_id)
        return DeleteNoteResult(
            id=note_id,
            deleted=removed,
            reason="Note deleted." if removed else "Note was already removed.",
        )

    # --- Durable Task (`task=True`) married with Events (`events_ext.emit`) ---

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
        record = store.save_job(
            JobRecord(
                job_id=resolved_id,
                name=name,
                status="running",
                steps_completed=0,
                total_steps=steps,
                summary=f"Started {name!r} ({steps} steps).",
                updated_at=_utc_now(),
            )
        )

        for step in range(1, steps + 1):
            if step_delay_seconds > 0:
                await asyncio.sleep(step_delay_seconds)
            if fail_at_step is not None and step == fail_at_step:
                failed = store.save_job(
                    JobRecord(
                        job_id=resolved_id,
                        name=name,
                        status="failed",
                        steps_completed=step - 1,
                        total_steps=steps,
                        summary=f"Job {name!r} failed at step {step}/{steps}.",
                        updated_at=_utc_now(),
                    )
                )
                await events_ext.emit(
                    JobCompletedEvent(
                        job_id=failed.job_id,
                        name=failed.name,
                        status="failed",
                        steps_completed=failed.steps_completed,
                        total_steps=failed.total_steps,
                        summary=failed.summary,
                        resource_uri="workbench://stats",
                    ),
                    event_id=f"{failed.job_id}:failed",
                )
                return failed

            await ctx.report_progress(
                progress=float(step),
                total=float(steps),
                message=f"{name}: step {step}/{steps}",
            )
            record = store.save_job(
                JobRecord(
                    job_id=resolved_id,
                    name=name,
                    status="running",
                    steps_completed=step,
                    total_steps=steps,
                    summary=f"Completed step {step}/{steps}.",
                    updated_at=_utc_now(),
                )
            )

        completed = store.save_job(
            JobRecord(
                job_id=resolved_id,
                name=name,
                status="completed",
                steps_completed=steps,
                total_steps=steps,
                summary=f"Finished {name!r} cleanly in {steps} steps.",
                updated_at=_utc_now(),
            )
        )
        # Emit the SEP-3415 event so push subscribers wake up immediately (zero polling).
        await events_ext.emit(
            JobCompletedEvent(
                job_id=completed.job_id,
                name=completed.name,
                status="completed",
                steps_completed=completed.steps_completed,
                total_steps=completed.total_steps,
                summary=completed.summary,
                resource_uri="workbench://stats",
            ),
            event_id=f"{completed.job_id}:completed",
        )
        return completed

    # --- Resources & Resource Templates ---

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

    # --- Prompts ---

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

    return mcp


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
