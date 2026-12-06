"""Append-only intent-before-exec `AuditLedger` stored strictly outside the workspace."""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_json

from ara.state_paths import project_id_for_path, resolve_project_state_layout

AuditPhase = Literal["intent", "completed", "failed", "blocked", "cancelled"]
AuditActor = Literal["user", "model", "triage", "system"]


def canonical_args_digest(args: Mapping[str, Any] | None) -> str:
    """Return a stable SHA-256 digest of tool arguments without logging raw secrets."""
    raw = to_json(dict(args or {}), fallback=str)
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


class AuditEntry(BaseModel):
    """One append-only audit record capturing intent or terminal outcome of an operation."""

    model_config = ConfigDict(populate_by_name=True)

    seq: int = Field(ge=1)
    timestamp: str
    call_id: str = Field(alias="callId")
    phase: AuditPhase
    scope_id: str = Field(alias="scopeId")
    view_id: str = Field(default="", alias="viewId")
    actor: AuditActor = "user"
    server: str = ""
    tool: str
    read_only: bool = Field(default=False, alias="readOnly")
    destructive: bool = False
    autonomy_mode: str = Field(default="assist", alias="autonomyMode")
    confirmed: bool = False
    plan_digest: str | None = Field(default=None, alias="planDigest")
    args_digest: str = Field(alias="argsDigest")
    summary: str | None = None
    error: str | None = None
    duration_ms: float | None = Field(default=None, alias="durationMs")

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


class AuditLedger:
    """Durable `0600` JSONL audit ledger stored outside the workspace with intent-before-exec fsync."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        ledger_path: Path | None = None,
        max_memory_entries: int = 500,
    ) -> None:
        self._workspace_dir = workspace_dir.resolve()
        if ledger_path is not None:
            resolved = ledger_path.resolve()
            if _is_within(resolved, self._workspace_dir):
                raise ValueError("AuditLedger path must live strictly outside the workspace directory.")
        else:
            layout = resolve_project_state_layout(self._workspace_dir)
            resolved = (layout.state_dir / "audit.jsonl").resolve()
            if _is_within(resolved, self._workspace_dir):
                # Test harnesses sometimes place XDG_CONFIG_HOME inside tmp_path workspace;
                # keep the audit ledger outside the workspace regardless.
                uid = os.getuid() if hasattr(os, "getuid") else "user"
                fallback_dir = Path(tempfile.gettempdir()) / f"ara-audit-{uid}" / project_id_for_path(self._workspace_dir)
                resolved = (fallback_dir / "audit.jsonl").resolve()
            else:
                layout.ensure()
        self._path = resolved
        self._lock = threading.Lock()
        self._seq = 0
        self._recent: deque[AuditEntry] = deque(maxlen=max(1, max_memory_entries))
        self._load_existing()

    @property
    def path(self) -> Path:
        return self._path

    def _load_existing(self) -> None:
        if not self._path.is_file():
            return
        try:
            with self._path.open("r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        entry = AuditEntry.model_validate_json(line)
                    except Exception:
                        continue
                    self._seq = max(self._seq, entry.seq)
                    self._recent.append(entry)
        except OSError:
            pass

    def _append(self, entry: AuditEntry) -> AuditEntry:
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = to_json(entry.model_dump(mode="json", by_alias=True, exclude_none=True)) + b"\n"
        fd = os.open(str(self._path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        self._recent.append(entry)
        return entry

    def record(
        self,
        *,
        call_id: str,
        phase: AuditPhase,
        scope_id: str,
        tool: str,
        server: str = "",
        view_id: str = "",
        actor: AuditActor = "user",
        read_only: bool = False,
        destructive: bool = False,
        autonomy_mode: str = "assist",
        confirmed: bool = False,
        plan_digest: str | None = None,
        args: Mapping[str, Any] | None = None,
        args_digest: str | None = None,
        summary: str | None = None,
        error: str | None = None,
        duration_ms: float | None = None,
    ) -> AuditEntry:
        """Append one durable audit entry synchronously before or after execution."""
        with self._lock:
            self._seq += 1
            entry = AuditEntry(
                seq=self._seq,
                timestamp=datetime.now(UTC).isoformat(),
                call_id=call_id,
                phase=phase,
                scope_id=scope_id,
                view_id=view_id,
                actor=actor,
                server=server,
                tool=tool,
                read_only=read_only,
                destructive=destructive,
                autonomy_mode=autonomy_mode,
                confirmed=confirmed,
                plan_digest=plan_digest,
                args_digest=args_digest or canonical_args_digest(args),
                summary=summary[:512] if summary else None,
                error=error[:512] if error else None,
                duration_ms=round(duration_ms, 2) if duration_ms is not None else None,
            )
            return self._append(entry)

    def recent(self, *, limit: int = 100, scope_id: str | None = None) -> list[AuditEntry]:
        """Return up to `limit` most recent entries (newest last), optionally filtered by scope."""
        cap = max(1, min(limit, 500))
        with self._lock:
            items = list(self._recent)
        if scope_id:
            items = [item for item in items if item.scope_id == scope_id]
        return items[-cap:]
