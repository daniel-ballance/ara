"""Descriptor-relative template IO and bounded document parsing."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

from ara.core.template_library.spec import (
    MAX_TEMPLATE_FILE_BYTES, TEMPLATE_FILE_SUFFIXES, CanvasTemplateError, CanvasTemplateSpec,
)
from ara.core.template_library.validation import validate_canvas_template_spec

_MAX_DEPTH = 48
_MAX_NODES = 30_000
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def workspace_canvases_dir(workspace_dir: Path) -> Path:
    return workspace_dir.resolve() / ".ara" / "canvases"


def user_canvases_dir() -> Path:
    return Path.home().resolve() / ".ara" / "canvases"


@contextmanager
def open_template_directory(path: Path, *, create: bool = False) -> Generator[int]:
    """Walk from an anchored directory descriptor and refuse symlinks at every step."""
    absolute = Path(os.path.abspath(path))
    fd = os.open(absolute.anchor, _DIRECTORY_FLAGS)
    try:
        for part in absolute.parts[1:]:
            if create:
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def template_names(directory: int) -> list[str]:
    return sorted(name for name in os.listdir(directory) if Path(name).suffix.lower() in TEMPLATE_FILE_SUFFIXES)


def _read_regular(directory: int, name: str) -> str:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise CanvasTemplateError("invalid_file", f"Template {name!r} must be a regular file.")
        if opened.st_size > MAX_TEMPLATE_FILE_BYTES:
            raise CanvasTemplateError("template_too_large", f"Template {name!r} exceeds {MAX_TEMPLATE_FILE_BYTES} bytes.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            payload = stream.read(MAX_TEMPLATE_FILE_BYTES + 1)
        if len(payload) <= MAX_TEMPLATE_FILE_BYTES:
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(current.st_mode) or not os.path.samestat(opened, current):
                raise CanvasTemplateError("invalid_file", f"Template {name!r} changed while reading.")
            return payload.decode("utf-8")
    finally:
        os.close(fd)
    raise CanvasTemplateError("template_too_large", f"Template {name!r} exceeds {MAX_TEMPLATE_FILE_BYTES} bytes.")


class _BoundedTemplateLoader(yaml.SafeLoader):
    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._depth = 0
        self._nodes = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        self._depth += 1
        self._nodes += 1
        if self.check_event(yaml.AliasEvent):
            raise CanvasTemplateError("invalid_file", "Canvas templates cannot contain YAML aliases.")
        if self._depth > _MAX_DEPTH or self._nodes > _MAX_NODES:
            raise CanvasTemplateError("invalid_file", "Canvas template exceeds document depth or node limits.")
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1


def _check_json_tree(value: Any) -> None:
    stack = [(value, 1)]
    visited = 0
    while stack:
        item, depth = stack.pop()
        visited += 1
        if depth > _MAX_DEPTH or visited > _MAX_NODES:
            raise CanvasTemplateError("invalid_file", "Canvas template exceeds document depth or node limits.")
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for pair in item.items() for child in pair)
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)


def parse_template(text: str, name: str) -> CanvasTemplateSpec:
    path = Path(name)
    if path.suffix.lower() == ".json":
        try:
            parsed = json.loads(text)
        except RecursionError as exc:
            raise CanvasTemplateError("invalid_file", "Canvas template exceeds document depth limit.") from exc
        _check_json_tree(parsed)
    else:
        parsed = yaml.load(text, Loader=_BoundedTemplateLoader)
    if not isinstance(parsed, dict):
        raise ValueError("Canvas template file must contain a YAML/JSON object at top level.")
    parsed.setdefault("name", path.stem.lower())
    spec = CanvasTemplateSpec.model_validate(parsed)
    validate_canvas_template_spec(spec)
    return spec


def read_template_spec(directory: int, name: str) -> CanvasTemplateSpec:
    return parse_template(_read_regular(directory, name), name)
