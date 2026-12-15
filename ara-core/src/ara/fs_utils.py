"""Shared stdlib filesystem utilities: atomic writes, advisory file locks, and read-only unlink.

Pure stdlib leaf module — never imports `pydantic_ai`, `textual`, `starlette`, or `ara.core`.
"""

from __future__ import annotations

import errno
import os
import stat
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_fcntl: Any
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover — Windows fallback
    _fcntl = None

fcntl: Any = _fcntl


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    mode: int | None = None,
    fsync: bool = False,
) -> None:
    """Atomically write `data` to `path` via a unique sibling temp file and `os.replace`.

    When `mode` is provided (e.g. `0o600` for credentials or private registries),
    the temp file is created with `mkstemp` (already `0o600`) and explicitly `os.chmod`ed
    before `os.replace` so secrets are never exposed with broader permissions.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if mode is not None:
            try:
                os.fchmod(fd, mode)
            except (AttributeError, OSError):
                pass
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    mode: int | None = None,
    fsync: bool = False,
) -> None:
    """Atomically write UTF-8 `text` to `path` via a unique sibling temp file."""
    atomic_write_bytes(path, text.encode(encoding), mode=mode, fsync=fsync)


@contextmanager
def file_lock(lock_path: Path, *, exclusive: bool = True, best_effort: bool = False) -> Generator[None]:
    """Acquire a POSIX advisory `fcntl.flock` on `lock_path` (no-op on platforms without `fcntl`).

    When `best_effort=True`, filesystems that reject `flock` (e.g. unsupported network mounts)
    fall through cleanly instead of raising.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if fcntl is not None:
            op = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            while True:
                try:
                    fcntl.flock(fd, op)
                    locked = True
                    break
                except OSError as exc:
                    if exc.errno == errno.EINTR:
                        continue
                    if best_effort:
                        break
                    raise
        yield
    finally:
        if fcntl is not None and locked:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def remove_readonly(func: Any, path: str, _exc: Any) -> None:
    """`shutil.rmtree(..., onexc=remove_readonly)` callback handling read-only git/file entries."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    except OSError:
        pass
    func(path)
