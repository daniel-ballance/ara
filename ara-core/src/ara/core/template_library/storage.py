"""Serialized, scope-contained Canvas template saves and deletes."""

from __future__ import annotations

import fcntl
import os
import secrets
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import yaml

from ara.core.canvas import CanvasError
from ara.core.template_library.export import dump_canvas_template_yaml
from ara.core.template_library.files import (
    open_template_directory, parse_template, read_template_spec, template_names,
    user_canvases_dir, workspace_canvases_dir,
)
from ara.core.template_library.spec import (
    MAX_TEMPLATE_FILE_BYTES, CanvasTemplateError, CanvasTemplateSpec, TemplateScope, normalize_template_name,
)


def _scope_path(scope: TemplateScope, workspace_dir: Path | None) -> Path:
    if scope == "user":
        return user_canvases_dir()
    if workspace_dir is None:
        raise CanvasTemplateError("missing_workspace", "Workspace directory is required for workspace scope.")
    return workspace_canvases_dir(workspace_dir)


@contextmanager
def _locked_scope(path: Path, *, create: bool) -> Generator[int]:
    try:
        with open_template_directory(path, create=create) as directory:
            fcntl.flock(directory, fcntl.LOCK_EX)
            yield directory
    except FileNotFoundError as exc:
        raise CanvasTemplateError("not_found", "Canvas template folder or file no longer exists.") from exc
    except OSError as exc:
        raise CanvasTemplateError("invalid_file", f"Cannot access Canvas template storage: {exc.strerror}.") from exc


def _matching_files(
    directory: int, name: str, *, saving: bool, overwrite: bool = False,
) -> dict[str, CanvasTemplateSpec | None]:
    matches: dict[str, CanvasTemplateSpec | None] = {}
    for candidate in template_names(directory):
        stem_matches = Path(candidate).stem.lower() == name
        try:
            existing = read_template_spec(directory, candidate)
        except (CanvasError, ValueError, OSError, yaml.YAMLError) as exc:
            if stem_matches:
                if not overwrite or isinstance(exc, OSError) or not stat.S_ISREG(os.stat(
                    candidate, dir_fd=directory, follow_symlinks=False,
                ).st_mode):
                    raise CanvasTemplateError("invalid_file", f"Unsafe or invalid template file {candidate!r}: {exc}") from exc
                matches[candidate] = None
            continue
        if existing.name == name:
            matches[candidate] = existing
        elif saving and stem_matches:
            raise CanvasTemplateError(
                "already_exists", f"File {candidate!r} already defines template {existing.name!r}.",
            )
    return matches


def _write_atomic(directory: int, name: str, data: bytes, *, overwrite: bool) -> None:
    temporary = f".canvas-{secrets.token_hex(16)}.tmp"
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        else:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    except FileExistsError as exc:
        raise CanvasTemplateError("already_exists", f"Canvas template file {name!r} already exists.") from exc
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def save_canvas_template_file(
    spec: CanvasTemplateSpec, *, scope: TemplateScope, workspace_dir: Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Save a validated YAML template with atomic collision and provenance checks."""
    name = normalize_template_name(spec.name)
    path = _scope_path(scope, workspace_dir)
    target = f"{name}.yaml"
    text = dump_canvas_template_yaml(spec)
    content = text.encode("utf-8")
    if len(content) > MAX_TEMPLATE_FILE_BYTES:
        raise CanvasTemplateError("template_too_large", f"Template {name!r} exceeds {MAX_TEMPLATE_FILE_BYTES} bytes.")
    parse_template(text, target)

    with _locked_scope(path, create=True) as directory:
        existing = _matching_files(directory, name, saving=True, overwrite=overwrite)
        if existing and (
            not overwrite or (spec.authored_by == "model" and any(
                item is not None and item.authored_by == "user" for item in existing.values()
            ))
        ):
            raise CanvasTemplateError("already_exists", f"Canvas template {name!r} already exists in {scope} scope.")
        _write_atomic(directory, target, content, overwrite=overwrite and target in existing)
        for candidate in existing.keys() - {target}:
            os.unlink(candidate, dir_fd=directory)
    return path / target


def delete_canvas_template_file(
    name: str, *, scope: TemplateScope, workspace_dir: Path | None = None,
) -> Path:
    """Delete files declaring the selected template name, including legacy filenames."""
    normalized = normalize_template_name(name)
    path = _scope_path(scope, workspace_dir)
    with _locked_scope(path, create=False) as directory:
        matches = _matching_files(directory, normalized, saving=False)
        if not matches:
            raise CanvasTemplateError("not_found", f"Canvas template {normalized!r} not found in {scope} scope.")
        for candidate in matches:
            os.unlink(candidate, dir_fd=directory)
    return path / next(iter(matches))
