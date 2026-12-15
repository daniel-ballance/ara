"""Delete one conversation's Harness step records when its owning session is removed."""

import os
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path

from ara.core.sessions import SessionStore, validate_session_id


@contextmanager
def idle_session(store: SessionStore, session_id: str) -> Generator[None]:
    """Exclude live turns in other processes using the same lock as RunRecovery."""
    path = store.sessions_dir / f".{validate_session_id(session_id)}.run.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", opener=lambda name, flags: os.open(name, flags, 0o600)) as lock:
        if os.name == "posix":
            import fcntl

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Cannot delete a session while a turn is actively running.") from None
        # Keep the inode stable so contenders cannot lock different files.
        yield


def purge_steps(database: Path, session_id: str) -> None:
    """Harness lacks delete_conversation. Its triggers collect unreferenced messages and FTS rows."""
    validate_session_id(session_id)
    if not database.is_file():
        return
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA secure_delete = ON")
        db.execute("BEGIN IMMEDIATE")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "runs" not in tables:
            return
        db.execute("CREATE TEMP TABLE retiring (id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO retiring SELECT run_id FROM runs WHERE conversation_id = ?", (session_id,))
        if not db.execute("SELECT 1 FROM retiring LIMIT 1").fetchone():
            return
        for table in ("events", "snapshots", "snapshot_idempotency_keys", "tool_effects", "runs"):
            if table in tables:
                db.execute(f"DELETE FROM {table} WHERE run_id IN retiring")
        if "conversation_search_fts" in tables:
            # Merge tombstones including on older SQLite without FTS5 secure-delete support.
            db.execute("INSERT INTO conversation_search_fts(conversation_search_fts) VALUES ('optimize')")
