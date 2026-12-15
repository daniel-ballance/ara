"""SQLite-backed workspace note & job store and Pydantic schemas for Ara Workbench MCP."""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class Note(BaseModel):
    """A structured workspace note persisted in SQLite."""

    id: str = Field(description="Stable slug or UUID identifying the note.")
    title: str = Field(description="Short human-readable note title.")
    body: str = Field(description="Markdown or plain-text note contents.")
    tags: list[str] = Field(default_factory=list, description="Normalized lowercase tags.")
    updated_at: str = Field(description="ISO-8601 UTC timestamp of the latest update.")


class DeletePreview(BaseModel):
    """Displayable metadata and a fingerprint of the entire persisted note."""

    note_id: str
    title: str
    updated_at: str
    plan_digest: str
    summary: str

    @classmethod
    def for_note(cls, note: Note) -> DeletePreview:
        digest = hashlib.sha256(note.model_dump_json().encode()).hexdigest()
        return cls(
            note_id=note.id, title=note.title, updated_at=note.updated_at, plan_digest=f"sha256:{digest}",
            summary=f"Delete {note.title!r} (saved {note.updated_at}) permanently.",
        )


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
    status: Literal["running", "completed", "failed", "cancelled"] = Field(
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


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class WorkbenchStore:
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
                CREATE TABLE IF NOT EXISTS delete_receipts (
                    request_key TEXT PRIMARY KEY,
                    note_id TEXT NOT NULL,
                    plan_digest TEXT NOT NULL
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
        raw_status = str(row["status"])
        if raw_status == "running":
            status: Literal["running", "completed", "failed", "cancelled"] = "running"
        elif raw_status == "completed":
            status = "completed"
        elif raw_status == "failed":
            status = "failed"
        elif raw_status == "cancelled":
            status = "cancelled"
        else:
            raise ValueError(f"Unexpected job status: {raw_status!r}")
        return JobRecord(
            job_id=str(row["job_id"]),
            name=str(row["name"]),
            status=status,
            steps_completed=int(row["steps_completed"]),
            total_steps=int(row["total_steps"]),
            summary=str(row["summary"]),
            updated_at=str(row["updated_at"]),
        )

    def upsert_note(self, *, note_id: str, title: str, body: str, tags: list[str]) -> Note:
        normalized_tags = sorted({t.strip().lower() for t in tags if t.strip()})
        now = utc_now()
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

    def delete_note(self, note_id: str, plan_digest: str, request_key: str | None = None) -> None:
        """Verify and commit under one SQLite write lock, including across server processes."""
        with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if request_key:
                    receipt = conn.execute(
                        "SELECT * FROM delete_receipts WHERE request_key = ?", (request_key,)
                    ).fetchone()
                    if receipt:
                        if receipt["note_id"] != note_id or receipt["plan_digest"] != plan_digest:
                            raise ValueError("Idempotency key already used for a different plan.")
                        return
                current = self.get_note(note_id)
                if current is None or DeletePreview.for_note(current).plan_digest != plan_digest:
                    raise ValueError("plan_digest_mismatch: note changed or disappeared. Preview it again.")
                conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
                if request_key:
                    conn.execute("INSERT INTO delete_receipts VALUES (?, ?, ?)", (request_key, note_id, plan_digest))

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
