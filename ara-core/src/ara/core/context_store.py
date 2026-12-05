"""Persistent chat context, with canonical uploads kept separate from the workspace."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import os
import re
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Literal
from uuid import uuid4
from weakref import WeakValueDictionary

import anyio

from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.alias_generators import to_camel
from pydantic_ai.capabilities import AbstractCapability
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ara.core.sessions import SessionStore, _validate_session_id
from ara.settings import user_config_dir
from ara.state_paths import StateLayout, resolve_project_state_layout

MAX_INSTRUCTIONS = 256 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MAX_FILES = 100
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_REGULAR = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RASTER_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/avif"}
_write_lock = RLock()
_mirror_locks: WeakValueDictionary[Path, RLock] = WeakValueDictionary()


def _mirror_lock(path: Path) -> RLock:
    with _write_lock:
        return _mirror_locks.setdefault(path, RLock())


@dataclass(frozen=True, slots=True)
class ContextLocation:
    workspace: Path
    layout: StateLayout
    scope: Literal["project", "chat", "legacy_scratch"]


def chat_location(thread_id: str) -> ContextLocation:
    _validate_session_id(thread_id)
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
        _validate_session_id(thread_id)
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
    if meta is not None and Path(meta.thread_workspace_dir).resolve() != location.workspace:
        raise FileNotFoundError("Invalid chat workspace.")
    if create:
        with _write_lock:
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


def _safe_filename(name: str) -> str:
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


def _entry(name: str, info: os.stat_result) -> ContextFileEntry:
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
def _open_directory(root: Path) -> Iterator[int]:
    fd = _directory_fd(root)
    try:
        yield fd
    finally:
        os.close(fd)


def _inventory(root: Path, *, depth: int = 0, maximum: int = 500) -> list[ContextFileEntry]:
    entries: list[ContextFileEntry] = []

    def visit(fd: int, prefix: str, remaining: int) -> None:
        with os.scandir(fd) as scan:
            names = sorted(scan, key=lambda item: item.name)
        for item in names:
            if len(entries) >= maximum:
                return
            try:
                _safe_filename(item.name)
                info = os.stat(item.name, dir_fd=fd, follow_symlinks=False)
                name = prefix + item.name
                if stat.S_ISREG(info.st_mode):
                    entries.append(_entry(name, info))
                elif remaining and stat.S_ISDIR(info.st_mode):
                    child = os.open(item.name, _DIRECTORY, dir_fd=fd)
                    try:
                        visit(child, name + "/", remaining - 1)
                    finally:
                        os.close(child)
            except (OSError, ValueError):
                continue

    try:
        with _open_directory(root) as fd:
            visit(fd, "", depth)
    except OSError:
        pass
    return entries


def _open_file(root: Path, name: str, *, nested: bool) -> tuple[int, os.stat_result]:
    parts = name.split("/") if nested else [name]
    if len(parts) > 9:
        raise FileNotFoundError(name)
    for part in parts:
        _safe_filename(part)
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


def _instructions(layout: StateLayout) -> tuple[str, str]:
    try:
        fd, _ = _open_file(layout.state_dir, "instructions.md", nested=False)
    except FileNotFoundError:
        return "", "empty"
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(MAX_INSTRUCTIONS + 1)
    if len(raw) > MAX_INSTRUCTIONS:
        raise ValueError("Instructions exceed 256 KiB.")
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest() if raw else "empty"


class _InstructionsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    expectedRevision: str | None = None


async def _read_limited(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise OverflowError
        data.extend(chunk)
    return bytes(data)


def _patch_instructions(layout: StateLayout, patch: _InstructionsPatch) -> Response:
    raw = patch.content.encode("utf-8")
    if len(raw) > MAX_INSTRUCTIONS:
        return JSONResponse({"detail": "Instructions exceed 256 KiB."}, status_code=413)
    with _write_lock:
        content, revision = _instructions(layout)
        if patch.expectedRevision is not None and revision != patch.expectedRevision:
            return JSONResponse(
                {"detail": "Instructions changed.", "currentRevision": revision, "content": content},
                status_code=409,
            )
        layout.ensure()
        with _open_directory(layout.state_dir) as directory:
            tmp = f".instructions-{uuid4().hex}"
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
                os.replace(tmp, "instructions.md", src_dir_fd=directory, dst_dir_fd=directory)
            finally:
                try:
                    os.unlink(tmp, dir_fd=directory)
                except FileNotFoundError:
                    pass
    return JSONResponse({"content": patch.content, "revision": hashlib.sha256(raw).hexdigest() if raw else "empty"})


def _commit_upload(directory: Path, temporary: str, name: str, size: int, conflict: str, fd: int) -> Response:
    with _write_lock:
        files = {file.name: file.size_bytes for file in _inventory(directory)}
        try:
            existing = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if conflict == "error" or (conflict == "replace" and not stat.S_ISREG(existing.st_mode)):
                return JSONResponse({"detail": "A file with this name already exists."}, status_code=409)
            if conflict == "rename":
                stem, suffix = Path(name).stem, Path(name).suffix
                for index in range(1, MAX_FILES + 2):
                    tail = f" ({index}){suffix}"
                    room = 240 - len(os.fsencode(tail))
                    if room <= 0:
                        stem, tail, room = name, f" ({index})", 230
                    clipped = os.fsencode(stem)[:room].decode(errors="ignore")
                    name = _safe_filename(clipped + tail)
                    try:
                        os.stat(name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        break
                else:
                    return JSONResponse({"detail": "Could not allocate a unique filename."}, status_code=409)
        if len(files) + (name not in files) > MAX_FILES or sum(files.values()) - files.get(name, 0) + size > MAX_TOTAL_BYTES:
            return JSONResponse({"detail": "Upload storage limit exceeded."}, status_code=413)
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        return JSONResponse(_entry(name, info).model_dump(mode="json"), status_code=201)


async def _upload(request: Request, layout: StateLayout) -> Response:
    name = _safe_filename(request.query_params.get("filename", ""))
    conflict = request.query_params.get("onConflict", "rename")
    if conflict not in {"rename", "replace", "error"}:
        raise ValueError("Invalid upload conflict policy.")
    if int(request.headers.get("content-length", "0")) > MAX_FILE_BYTES:
        raise OverflowError
    layout.ensure()
    directory = layout.canonical_uploads_dir
    directory.mkdir(mode=0o700, exist_ok=True)
    with _open_directory(directory) as dir_fd:
        tmp = f".upload-{uuid4().hex}"
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=dir_fd)
        try:
            size = 0
            with os.fdopen(fd, "wb") as stream:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise OverflowError
                    await anyio.to_thread.run_sync(stream.write, chunk)
                os.fchmod(stream.fileno(), 0o400)
            return _commit_upload(directory, tmp, name, size, conflict, dir_fd)
        finally:
            try:
                os.unlink(tmp, dir_fd=dir_fd)
            except FileNotFoundError:
                pass


def _download(root: Path, name: str, *, nested: bool) -> Response:
    try:
        fd, info = _open_file(root, name, nested=nested)
    except (OSError, ValueError):
        raise FileNotFoundError(name) from None
    file = os.fdopen(fd, "rb")
    filename = re.sub(r'[^a-zA-Z0-9._ -]', "_", Path(name).name)

    async def stream():
        try:
            while chunk := await asyncio.to_thread(file.read, 64 * 1024):
                yield chunk
        finally:
            file.close()

    return StreamingResponse(
        stream(), media_type=_entry(name, info).mime_type, headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(info.st_size),
        },
    )


async def context_response(request: Request, suffix: str, resolve) -> Response:
    """Serve the same context resources on worker and Hub-direct routes."""
    try:
        location: ContextLocation = resolve(
            request.query_params.get("threadId"),
            create=(suffix == "instructions" and request.method == "PATCH")
            or (suffix == "uploads" and request.method == "POST"),
        )
        layout = location.layout
        artifact_dir = location.workspace / "artifacts"
        if request.method == "GET":
            if suffix in {"", "instructions"}:
                content, revision = await asyncio.to_thread(_instructions, layout)
                if suffix == "instructions":
                    return JSONResponse({"content": content, "revision": revision})
            if suffix in {"", "uploads"}:
                uploads = await asyncio.to_thread(_inventory, layout.canonical_uploads_dir)
                upload_entries = [e.model_dump(mode="json") for e in uploads]
                if suffix == "uploads":
                    return JSONResponse({
                        "uploads": upload_entries, "totalBytes": sum(e.size_bytes for e in uploads),
                        "maxFileBytes": MAX_FILE_BYTES, "maxFiles": MAX_FILES,
                    })
            if suffix in {"", "artifacts"}:
                artifacts = await asyncio.to_thread(_inventory, artifact_dir, depth=8)
                artifact_entries = [e.model_dump(mode="json") for e in artifacts]
                if suffix == "artifacts":
                    return JSONResponse({"artifacts": artifact_entries})
                return JSONResponse({
                    "mode": "chat", "scope": location.scope,
                    "instructions": content, "instructionsRevision": revision,
                    "uploads": upload_entries, "artifacts": artifact_entries,
                })
            if suffix.startswith("uploads/"):
                return _download(layout.canonical_uploads_dir, suffix[8:], nested=False)
            if suffix.startswith("artifacts/"):
                return _download(artifact_dir, suffix[10:], nested=True)
        if suffix == "instructions" and request.method == "PATCH":
            raw = await _read_limited(request, MAX_INSTRUCTIONS * 6 + 1024)
            patch = _InstructionsPatch.model_validate_json(raw)
            return await asyncio.to_thread(_patch_instructions, layout, patch)
        if suffix == "uploads" and request.method == "POST":
            return await _upload(request, layout)
        if suffix.startswith("uploads/") and request.method == "DELETE":
            name = _safe_filename(suffix[8:])
            with _write_lock, _open_directory(layout.canonical_uploads_dir) as fd:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise FileNotFoundError(name)
                os.unlink(name, dir_fd=fd)
            return JSONResponse({"deleted": True})
        raise FileNotFoundError(suffix)
    except (FileNotFoundError, NotADirectoryError):
        return JSONResponse({"detail": "Context resource not found."}, status_code=404)
    except OverflowError:
        return JSONResponse({"detail": "Context payload exceeds the size limit."}, status_code=413)
    except (ValueError, ValidationError) as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)


class _MirrorManifest(BaseModel):
    owned_dir: bool = True
    mirrored_files: list[str] = []


def _mirror_manifest_path(canonical_dir: Path) -> Path:
    return canonical_dir.parent / "uploads-mirror.json"


def _load_mirror_manifest(canonical_dir: Path) -> _MirrorManifest | None:
    path = _mirror_manifest_path(canonical_dir)
    if not path.is_file():
        return None
    try:
        return _MirrorManifest.model_validate_json(path.read_text(encoding="utf-8"))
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


def _remove_readonly(path: Path) -> None:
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


def _open_or_create_mirror_dir(workspace_uploads_dir: Path, manifest: _MirrorManifest | None) -> tuple[int, bool]:
    """Open `workspace_uploads_dir` via `O_NOFOLLOW` from its parent; return `(dir_fd, owned_dir)`."""
    parent = workspace_uploads_dir.parent
    name = workspace_uploads_dir.name
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent_fd = os.open(parent, _DIRECTORY)
    try:
        created = False
        try:
            info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
            created = True
        else:
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                os.unlink(name, dir_fd=parent_fd)
                os.mkdir(name, 0o700, dir_fd=parent_fd)
                created = True
        dir_fd = os.open(name, _DIRECTORY, dir_fd=parent_fd)
        if manifest is not None:
            owned_dir = manifest.owned_dir
        elif created:
            owned_dir = True
        else:
            # Never claim ownership of a pre-existing non-empty user `uploads/` directory.
            owned_dir = len(os.listdir(dir_fd)) == 0
        return dir_fd, owned_dir
    finally:
        os.close(parent_fd)


def sync_uploads_mirror(canonical_dir: Path, workspace_uploads_dir: Path) -> None:
    """Repair the workspace mirror from canonical uploads before a chat turn.

    Operates exclusively through a symlink-free directory descriptor (`dir_fd`) and tracks
    ownership via `<state_dir>/uploads-mirror.json` so pre-existing user `uploads/` folders
    are never wiped or overwritten.
    """
    with _mirror_lock(workspace_uploads_dir):
        manifest = _load_mirror_manifest(canonical_dir)
        canonical_entries = _inventory(canonical_dir)
        # Fast path: if an existing user directory isn't Ara-owned and there are no canonical
        # uploads (nor previously mirrored files to clean up), leave the user's folder untouched.
        if manifest is not None and not manifest.owned_dir and not canonical_entries and not manifest.mirrored_files:
            return
        dir_fd, owned_dir = _open_or_create_mirror_dir(workspace_uploads_dir, manifest)
        previously_mirrored = set(manifest.mirrored_files) if manifest is not None else set()
        try:
            if not owned_dir and not canonical_entries and not previously_mirrored:
                if manifest is None:
                    _save_mirror_manifest(canonical_dir, _MirrorManifest(owned_dir=False, mirrored_files=[]))
                return
            if owned_dir:
                os.fchmod(dir_fd, 0o700)
            mirrored: set[str] = set()
            for entry in canonical_entries:
                try:
                    fd, info = _open_file(canonical_dir, entry.name, nested=False)
                except OSError:
                    continue
                with os.fdopen(fd, "rb") as source:
                    # For an unowned pre-existing user `uploads/` directory, never clobber a
                    # pre-existing user file or subdirectory that Ara did not mirror.
                    if not owned_dir and entry.name not in previously_mirrored:
                        try:
                            os.stat(entry.name, dir_fd=dir_fd, follow_symlinks=False)
                            continue
                        except FileNotFoundError:
                            pass
                    same = False
                    try:
                        dest_fd = os.open(entry.name, _REGULAR, dir_fd=dir_fd)
                        try:
                            target_info = os.fstat(dest_fd)
                            if stat.S_ISREG(target_info.st_mode):
                                with os.fdopen(dest_fd, "rb") as dest:
                                    dest_fd = -1
                                    same = (
                                        target_info.st_nlink == 1
                                        and target_info.st_size == info.st_size
                                        and hashlib.file_digest(source, "sha256").digest()
                                        == hashlib.file_digest(dest, "sha256").digest()
                                    )
                                    if same:
                                        os.fchmod(dest.fileno(), 0o400)
                        finally:
                            if dest_fd >= 0:
                                os.close(dest_fd)
                    except OSError:
                        pass
                    if not same:
                        source.seek(0)
                        tmp_name = f".ara-mirror-{uuid4().hex[:8]}.tmp"
                        tmp_fd = os.open(
                            tmp_name,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                            dir_fd=dir_fd,
                        )
                        try:
                            with os.fdopen(tmp_fd, "wb") as copy:
                                shutil.copyfileobj(source, copy)
                                copy.flush()
                                os.fchmod(copy.fileno(), 0o400)
                            try:
                                existing_info = os.stat(entry.name, dir_fd=dir_fd, follow_symlinks=False)
                                if stat.S_ISDIR(existing_info.st_mode):
                                    if owned_dir:
                                        _remove_readonly_fd(dir_fd, entry.name)
                                    else:
                                        os.unlink(tmp_name, dir_fd=dir_fd)
                                        continue
                            except FileNotFoundError:
                                pass
                            os.replace(tmp_name, entry.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                        except Exception:
                            try:
                                os.unlink(tmp_name, dir_fd=dir_fd)
                            except FileNotFoundError:
                                pass
                            raise
                    mirrored.add(entry.name)
            if owned_dir:
                for existing_name in os.listdir(dir_fd):
                    if existing_name not in mirrored:
                        _remove_readonly_fd(dir_fd, existing_name)
            else:
                for stale_name in previously_mirrored - mirrored:
                    _remove_readonly_fd(dir_fd, stale_name)
            _save_mirror_manifest(
                canonical_dir,
                _MirrorManifest(owned_dir=owned_dir, mirrored_files=sorted(mirrored)),
            )
        finally:
            try:
                if owned_dir:
                    os.fchmod(dir_fd, 0o500)
            finally:
                os.close(dir_fd)


@dataclass
class WorkspaceContextCapability(AbstractCapability):
    layout: StateLayout
    instructions: str = ""
    id: str = field(default="ara_workspace_context", kw_only=True)

    async def for_run(self, ctx):
        instructions_error: str | None = None
        try:
            content, _ = await asyncio.to_thread(_instructions, self.layout)
        except (OSError, UnicodeDecodeError, ValueError, OverflowError) as exc:
            content = ""
            instructions_error = f"Note: could not load workspace instructions ({exc})."
        uploads = await asyncio.to_thread(_inventory, self.layout.canonical_uploads_dir)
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

    with _write_lock:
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
        for entry in _inventory(source.layout.canonical_uploads_dir):
            fd, _ = _open_file(source.layout.canonical_uploads_dir, entry.name, nested=False)
            destination = uploads / entry.name
            with os.fdopen(fd, "rb") as incoming, destination.open("wb") as outgoing:
                shutil.copyfileobj(incoming, outgoing)
                os.fchmod(outgoing.fileno(), 0o400)
        sync_uploads_mirror(uploads, target.workspace / "uploads")
