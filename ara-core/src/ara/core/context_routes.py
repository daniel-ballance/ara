"""HTTP route handlers for persistent chat context (instructions, uploads, artifacts)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import stat
from pathlib import Path
from uuid import uuid4

import anyio
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ara.core.context_store import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_INSTRUCTIONS,
    MAX_TOTAL_BYTES,
    ContextLocation,
    context_file_entry,
    read_context_instructions,
    list_context_inventory,
    open_context_directory,
    open_context_file,
    safe_context_filename,
    CONTEXT_WRITE_LOCK,
)
from ara.state_paths import StateLayout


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
    with CONTEXT_WRITE_LOCK:
        content, revision = read_context_instructions(layout)
        if patch.expectedRevision is not None and revision != patch.expectedRevision:
            return JSONResponse(
                {"detail": "Instructions changed.", "currentRevision": revision, "content": content},
                status_code=409,
            )
        layout.ensure()
        with open_context_directory(layout.state_dir) as directory:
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
    with CONTEXT_WRITE_LOCK:
        files = {file.name: file.size_bytes for file in list_context_inventory(directory)}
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
                    name = safe_context_filename(clipped + tail)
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
        return JSONResponse(context_file_entry(name, info).model_dump(mode="json"), status_code=201)


async def _upload(request: Request, layout: StateLayout) -> Response:
    name = safe_context_filename(request.query_params.get("filename", ""))
    conflict = request.query_params.get("onConflict", "rename")
    if conflict not in {"rename", "replace", "error"}:
        raise ValueError("Invalid upload conflict policy.")
    if int(request.headers.get("content-length", "0")) > MAX_FILE_BYTES:
        raise OverflowError
    layout.ensure()
    directory = layout.canonical_uploads_dir
    directory.mkdir(mode=0o700, exist_ok=True)
    with open_context_directory(directory) as dir_fd:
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
        fd, info = open_context_file(root, name, nested=nested)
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
        stream(), media_type=context_file_entry(name, info).mime_type, headers={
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
                content, revision = await asyncio.to_thread(read_context_instructions, layout)
                if suffix == "instructions":
                    return JSONResponse({"content": content, "revision": revision})
            if suffix in {"", "uploads"}:
                uploads = await asyncio.to_thread(list_context_inventory, layout.canonical_uploads_dir)
                upload_entries = [e.model_dump(mode="json") for e in uploads]
                if suffix == "uploads":
                    return JSONResponse({
                        "uploads": upload_entries, "totalBytes": sum(e.size_bytes for e in uploads),
                        "maxFileBytes": MAX_FILE_BYTES, "maxFiles": MAX_FILES,
                    })
            if suffix in {"", "artifacts"}:
                artifacts = await asyncio.to_thread(list_context_inventory, artifact_dir, depth=8)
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
            name = safe_context_filename(suffix[8:])
            with CONTEXT_WRITE_LOCK, open_context_directory(layout.canonical_uploads_dir) as fd:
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
