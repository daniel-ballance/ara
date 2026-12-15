"""Persistent chat context, with canonical uploads kept separate from the workspace."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import mimetypes
import os
import shutil
import stat
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, BinaryIO, Literal
from uuid import uuid4
from weakref import WeakValueDictionary

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from pydantic_ai.capabilities import AbstractCapability

from ara.core.sessions import SessionStore, validate_session_id
from ara.settings import user_config_dir
from ara.state_paths import StateLayout, resolve_project_state_layout

MAX_INSTRUCTIONS = 256 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MAX_FILES = 100
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_REGULAR = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RASTER_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/avif"}
CONTEXT_WRITE_LOCK = RLock()
_mirror_locks: WeakValueDictionary[Path, RLock] = WeakValueDictionary()


def _mirror_lock(path: Path) -> RLock:
    with CONTEXT_WRITE_LOCK:
        return _mirror_locks.setdefault(path, RLock())


@dataclass(frozen=True, slots=True)
class ContextLocation:
    workspace: Path
    layout: StateLayout
    scope: Literal["project", "chat", "legacy_scratch"]


def chat_location(thread_id: str) -> ContextLocation:
    validate_session_id(thread_id)
    config = user_config_dir().resolve()
    workspace = config / "chats" / thread_id
    state = config / "project-state" / "chats" / thread_id
    if workspace.resolve() != workspace or state.resolve() != state:
        raise FileNotFoundError("Invalid chat workspace.")
    return ContextLocation(workspace, StateLayout(state), "chat")


def resolve_context_location(
    workspace: Path,
    *,
    store: SessionStore,
    mode: str,
    scratch: bool,
    thread_id: str | None,
    create: bool = False,
    layout: StateLayout | None = None,
) -> ContextLocation:
    if mode != "chat":
        raise FileNotFoundError("Context is only available for chats.")
    if thread_id is not None:
        validate_session_id(thread_id)
        try:
            meta = store.load_meta(thread_id, exact=True)
        except FileNotFoundError:
            meta = None
        if meta is not None and meta.workspace_dir != str(workspace):
            raise FileNotFoundError("Session not found.")
    else:
        meta = None
    if not scratch:
        return ContextLocation(workspace, layout or resolve_project_state_layout(workspace), "project")
    if thread_id is None:
        raise ValueError("threadId is required for Chats.")
    if meta is not None and meta.thread_workspace_dir is None:
        return ContextLocation(
            workspace, layout or resolve_project_state_layout(workspace, chats_worker=True), "legacy_scratch"
        )
    location = chat_location(thread_id)
    if meta is not None and meta.thread_workspace_dir is not None and Path(meta.thread_workspace_dir).resolve() != location.workspace:
        raise FileNotFoundError("Invalid chat workspace.")
    if create:
        with CONTEXT_WRITE_LOCK:
            try:
                existing = store.load_meta(thread_id, exact=True)
            except FileNotFoundError:
                location.workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
                location.layout.ensure()
                store.save(
                    session_id=thread_id, workspace_dir=workspace, messages=[],
                    agent_name="py", model="default", project_id="scratch",
                    thread_workspace_dir=str(location.workspace), create_only=True,
                )
            else:
                if existing.workspace_dir != str(workspace):
                    raise FileNotFoundError("Session not found.")
    return location


def safe_context_filename(name: str) -> str:
    if (
        not name or name.startswith(".") or not name.strip() or len(os.fsencode(name)) > 240
        or "/" in name or "\\" in name or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise ValueError("Invalid filename.")
    return name


class ContextFileEntry(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, serialize_by_alias=True)

    name: str
    size_bytes: int
    modified_at: datetime
    mime_type: str
    preview_kind: Literal["markdown", "text", "code", "image", "download"]


def context_file_entry(name: str, info: os.stat_result) -> ContextFileEntry:
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    ext = Path(name).suffix.lower()
    kind = "download"
    if ext in {".md", ".markdown"}:
        kind = "markdown"
    elif ext in {".html", ".htm", ".svg", ".css", ".js", ".ts", ".json", ".py", ".sh", ".xml", ".yaml", ".yml", ".toml", ".sql"}:
        kind = "code"
    elif mime in _RASTER_TYPES:
        kind = "image"
    elif mime.startswith("text/"):
        kind = "text"
    return ContextFileEntry(
        name=name, size_bytes=info.st_size, modified_at=datetime.fromtimestamp(info.st_mtime, UTC),
        mime_type=mime, preview_kind=kind,
    )


def _directory_fd(path: Path) -> int:
    """Open an absolute directory without following symlinks in any component."""
    path = path.absolute()
    fd = os.open(path.anchor, _DIRECTORY)
    try:
        for segment in path.parts[1:]:
            child = os.open(segment, _DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def open_context_directory(root: Path) -> Generator[int]:
    fd = _directory_fd(root)
    try:
        yield fd
    finally:
        os.close(fd)


def list_context_inventory(root: Path, *, depth: int = 0, maximum: int = 500) -> list[ContextFileEntry]:
    entries: list[ContextFileEntry] = []

    def visit(fd: int, prefix: str, remaining: int) -> None:
        with os.scandir(fd) as scan:
            names = sorted(scan, key=lambda item: item.name)
        for item in names:
            if len(entries) >= maximum:
                return
            try:
                safe_context_filename(item.name)
                info = os.stat(item.name, dir_fd=fd, follow_symlinks=False)
                name = prefix + item.name
                if stat.S_ISREG(info.st_mode):
                    entries.append(context_file_entry(name, info))
                elif remaining and stat.S_ISDIR(info.st_mode):
                    child = os.open(item.name, _DIRECTORY, dir_fd=fd)
                    try:
                        visit(child, name + "/", remaining - 1)
                    finally:
                        os.close(child)
            except (OSError, ValueError):
                continue

    try:
        with open_context_directory(root) as fd:
            visit(fd, "", depth)
    except OSError:
        pass
    return entries


def open_context_file(root: Path, name: str, *, nested: bool) -> tuple[int, os.stat_result]:
    parts = name.split("/") if nested else [name]
    if len(parts) > 9:
        raise FileNotFoundError(name)
    for part in parts:
        safe_context_filename(part)
    parent = _directory_fd(root)
    try:
        for part in parts[:-1]:
            child = os.open(part, _DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], _REGULAR, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise FileNotFoundError(name)
            return fd, info
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(parent)


def read_context_instructions(layout: StateLayout) -> tuple[str, str]:
    try:
        fd, _ = open_context_file(layout.state_dir, "instructions.md", nested=False)
    except FileNotFoundError:
        return "", "empty"
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(MAX_INSTRUCTIONS + 1)
    if len(raw) > MAX_INSTRUCTIONS:
        raise ValueError("Instructions exceed 256 KiB.")
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest() if raw else "empty"


_FileIdentity = tuple[int, int]


class _MirrorManifest(BaseModel):
    owned_dir: bool = False
    directory_id: _FileIdentity | None = None
    file_ids: dict[str, _FileIdentity] = Field(default_factory=dict)


def _identity(info: os.stat_result) -> _FileIdentity:
    return info.st_dev, info.st_ino


def _regular_identity(dir_fd: int, name: str) -> _FileIdentity | None:
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return _identity(info) if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 else None


def _mirror_manifest_path(canonical_dir: Path) -> Path:
    return canonical_dir.parent / "uploads-mirror.json"


def _load_mirror_manifest(canonical_dir: Path) -> _MirrorManifest | None:
    path = _mirror_manifest_path(canonical_dir)
    if not path.is_file():
        return None
    try:
        manifest = _MirrorManifest.model_validate_json(path.read_text(encoding="utf-8"))
        for name in manifest.file_ids:
            safe_context_filename(name)
        return manifest
    except Exception:
        return None


def _save_mirror_manifest(canonical_dir: Path, manifest: _MirrorManifest) -> None:
    path = _mirror_manifest_path(canonical_dir)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(manifest.model_dump_json())
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _remove_readonly_fd(parent_fd: int, name: str) -> None:
    """Remove an entry relative to `parent_fd` without ever following symlinks."""
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode):
        try:
            os.unlink(name, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
        return
    try:
        child_fd = os.open(name, _DIRECTORY, dir_fd=parent_fd)
    except (FileNotFoundError, NotADirectoryError):
        return
    try:
        try:
            os.fchmod(child_fd, 0o700)
        except OSError:
            pass
        for child_name in os.listdir(child_fd):
            _remove_readonly_fd(child_fd, child_name)
    finally:
        os.close(child_fd)
    try:
        os.rmdir(name, dir_fd=parent_fd)
    except FileNotFoundError:
        pass


def remove_readonly_tree(path: Path) -> None:
    """Remove a file, symlink, or read-only directory tree without following symlinks."""
    if not path.parent.exists():
        return
    try:
        parent_fd = os.open(path.parent, _DIRECTORY)
    except (FileNotFoundError, NotADirectoryError):
        return
    try:
        _remove_readonly_fd(parent_fd, path.name)
    finally:
        os.close(parent_fd)




def _open_or_create_mirror_dir(workspace_uploads_dir: Path) -> tuple[int, bool] | None:
    """Open the mirror without following symlinks or removing a user file."""
    parent, name = workspace_uploads_dir.parent, workspace_uploads_dir.name
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent_fd = os.open(parent, _DIRECTORY)
    try:
        try:
            info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            info = None
        if info is not None and stat.S_ISLNK(info.st_mode):
            os.unlink(name, dir_fd=parent_fd)
            info = None
        created = False
        if info is None:
            try:
                os.mkdir(name, 0o700, dir_fd=parent_fd)
                created = True
            except FileExistsError:
                pass
        try:
            return os.open(name, _DIRECTORY, dir_fd=parent_fd), created
        except (FileNotFoundError, NotADirectoryError):
            return None
    finally:
        os.close(parent_fd)


def _mirror_file_matches(
    dir_fd: int, name: str, source: Any, source_size: int, expected_id: _FileIdentity,
) -> bool:
    try:
        dest_fd = os.open(name, _REGULAR, dir_fd=dir_fd)
        with os.fdopen(dest_fd, "rb") as dest:
            info = os.fstat(dest.fileno())
            if (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or _identity(info) != expected_id or info.st_size != source_size
            ):
                return False
            if hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(dest, "sha256").digest():
                return False
            os.fchmod(dest.fileno(), 0o400)
            return True
    except OSError:
        return False


def _copy_mirror_file_exclusively(dir_fd: int, name: str, source: BinaryIO) -> _FileIdentity:
    """Fallback for filesystems that cannot publish a completed temporary file by hard link."""
    source.seek(0)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    identity = _identity(os.fstat(fd))
    try:
        with os.fdopen(fd, "wb") as copy:
            shutil.copyfileobj(source, copy)
            copy.flush()
            os.fchmod(copy.fileno(), 0o400)
    except BaseException:
        if _regular_identity(dir_fd, name) == identity:
            os.unlink(name, dir_fd=dir_fd)
        raise
    return identity


def _publish_mirror_file(
    dir_fd: int, name: str, source: BinaryIO, *, previous_id: _FileIdentity | None,
) -> _FileIdentity | None:
    source.seek(0)
    tmp_name = f".ara-mirror-{uuid4().hex[:8]}.tmp"
    tmp_fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(tmp_fd, "wb") as copy:
            shutil.copyfileobj(source, copy)
            copy.flush()
            os.fchmod(copy.fileno(), 0o400)
            identity = _identity(os.fstat(copy.fileno()))
        if previous_id is not None and _regular_identity(dir_fd, name) == previous_id:
            os.replace(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            return identity
        try:
            os.link(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
        except FileExistsError:
            return None
        except OSError as exc:
            if exc.errno not in {errno.EXDEV, errno.ENOSYS, errno.ENOTSUP, errno.EPERM}:
                raise
            try:
                return _copy_mirror_file_exclusively(dir_fd, name, source)
            except FileExistsError:
                return None
        return identity
    finally:
        try:
            os.unlink(tmp_name, dir_fd=dir_fd)
        except FileNotFoundError:
            pass


def _sync_mirror_file(
    canonical_dir: Path, dir_fd: int, name: str, previous_id: _FileIdentity | None,
) -> _FileIdentity | None:
    try:
        existing = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(existing.st_mode) or existing.st_nlink != 1 or _identity(existing) != previous_id:
            return None
    try:
        fd, info = open_context_file(canonical_dir, name, nested=False)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as source:
        if previous_id is not None and _mirror_file_matches(dir_fd, name, source, info.st_size, previous_id):
            return previous_id
        return _publish_mirror_file(dir_fd, name, source, previous_id=previous_id)


def _sync_mirror_contents(
    canonical_dir: Path, dir_fd: int, names: set[str], manifest: _MirrorManifest, previous: dict[str, _FileIdentity],
) -> None:
    if manifest.owned_dir:
        os.fchmod(dir_fd, 0o700)
        for stale in set(os.listdir(dir_fd)) - names:
            with suppress(FileNotFoundError, IsADirectoryError):
                if stat.S_ISLNK(os.stat(stale, dir_fd=dir_fd, follow_symlinks=False).st_mode):
                    os.unlink(stale, dir_fd=dir_fd)
    for stale in previous.keys() - names:
        if _regular_identity(dir_fd, stale) == previous[stale]:
            with suppress(FileNotFoundError, IsADirectoryError):
                os.unlink(stale, dir_fd=dir_fd)
    for name in sorted(names):
        previous_id = previous.get(name)
        try:
            identity = _sync_mirror_file(canonical_dir, dir_fd, name, previous_id)
        except PermissionError:
            if manifest.owned_dir:
                raise
            identity = None
        if identity is None and previous_id is not None and _regular_identity(dir_fd, name) == previous_id:
            identity = previous_id
        if identity is not None:
            manifest.file_ids[name] = identity


def sync_uploads_mirror(canonical_dir: Path, workspace_uploads_dir: Path) -> None:
    """Repair the read-only uploads mirror while preserving pre-existing user entries."""
    with _mirror_lock(workspace_uploads_dir):
        manifest = _load_mirror_manifest(canonical_dir)
        names = {entry.name for entry in list_context_inventory(canonical_dir)}
        if manifest is not None and not manifest.owned_dir and not names and not manifest.file_ids:
            return
        opened = _open_or_create_mirror_dir(workspace_uploads_dir)
        if opened is None:
            return
        dir_fd, created = opened
        directory_id = _identity(os.fstat(dir_fd))
        # Old manifests lack an identity, so they cannot authorize destructive cleanup.
        previous = manifest if not created and manifest is not None and manifest.directory_id == directory_id else None
        current = _MirrorManifest(owned_dir=created or bool(previous and previous.owned_dir), directory_id=directory_id)
        try:
            _sync_mirror_contents(canonical_dir, dir_fd, names, current, previous.file_ids if previous else {})
            _save_mirror_manifest(canonical_dir, current)
        finally:
            try:
                if current.owned_dir:
                    os.fchmod(dir_fd, 0o500)
            finally:
                os.close(dir_fd)


@dataclass
class WorkspaceContextCapability(AbstractCapability):
    layout: StateLayout
    instructions: str = ""
    id: str | None = field(default="ara_workspace_context", kw_only=True)

    async def for_run(self, ctx):
        instructions_error: str | None = None
        try:
            content, _ = await asyncio.to_thread(read_context_instructions, self.layout)
        except (OSError, UnicodeDecodeError, ValueError, OverflowError) as exc:
            content = ""
            instructions_error = f"Note: could not load workspace instructions ({exc})."
        uploads = await asyncio.to_thread(list_context_inventory, self.layout.canonical_uploads_dir)
        lines = [
            "Persistent reference files are in uploads/ (read-only). Place generated deliverables in artifacts/.",
        ]
        if instructions_error:
            lines.append(instructions_error)
        if content:
            lines.append(content)
        if uploads:
            lines.append("Available uploads:\n" + "\n".join(f"- {f.name} ({f.size_bytes} bytes)" for f in uploads))
        return WorkspaceContextCapability(self.layout, "\n\n".join(lines))

    def get_instructions(self):
        return self.instructions


def allocate_chat(thread_id: str) -> ContextLocation:
    location = chat_location(thread_id)
    location.workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
    location.layout.ensure()
    return location


def copy_chat_context(source: ContextLocation, target: ContextLocation) -> None:
    from ara.state_paths import backup_sqlite

    def ignore(directory: str, names: list[str]) -> set[str]:
        root = Path(directory)
        return {
            name for name in names if
            (root == source.workspace and name == "uploads")
            or name.startswith(".agent-") and ".db" in name
            or (root / name).is_symlink()
            or not ((root / name).is_dir() or (root / name).is_file())
        }

    with CONTEXT_WRITE_LOCK:
        shutil.copytree(source.workspace, target.workspace, dirs_exist_ok=True, ignore=ignore)
        target.workspace.chmod(0o700)
        if source.layout.instructions_file.is_file() and not source.layout.instructions_file.is_symlink():
            shutil.copyfile(source.layout.instructions_file, target.layout.instructions_file)
            target.layout.instructions_file.chmod(0o600)
        for source_db, target_db in (
            (source.layout.memory_db, target.layout.memory_db),
            (source.layout.plan_db, target.layout.plan_db),
        ):
            if source_db.is_file():
                backup_sqlite(source_db, target_db)
        uploads = target.layout.canonical_uploads_dir
        uploads.mkdir(mode=0o700, exist_ok=True)
        for entry in list_context_inventory(source.layout.canonical_uploads_dir):
            fd, _ = open_context_file(source.layout.canonical_uploads_dir, entry.name, nested=False)
            destination = uploads / entry.name
            with os.fdopen(fd, "rb") as incoming, destination.open("wb") as outgoing:
                shutil.copyfileobj(incoming, outgoing)
                os.fchmod(outgoing.fileno(), 0o400)
        sync_uploads_mirror(uploads, target.workspace / "uploads")
