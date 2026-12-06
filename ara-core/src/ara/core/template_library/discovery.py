"""Discover and rank templates in workspace, user, and installed package scopes."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml

from ara.core.canvas import CanvasError
from ara.core.template_library.files import (
    open_template_directory, read_template_spec, template_names, user_canvases_dir, workspace_canvases_dir,
)
from ara.core.template_library.spec import (
    CanvasTemplateLoadError, CanvasTemplateSummary, LoadedCanvasTemplate, TemplateSource,
)

def load_canvas_template_file(
    path: Path, *, source: TemplateSource = "workspace", package_name: str | None = None,
) -> LoadedCanvasTemplate:
    """Read a regular file without following template or directory symlinks."""
    with open_template_directory(path.parent) as directory:
        spec = read_template_spec(directory, path.name)
    return LoadedCanvasTemplate(spec, source, path.absolute(), package_name)


def discover_canvas_templates(
    workspace_dir: Path | None = None,
    *,
    extra_dirs: Sequence[Path] = (),
    include_packages: bool = True,
) -> tuple[dict[str, LoadedCanvasTemplate], list[CanvasTemplateLoadError]]:
    """Discover all valid Canvas templates across workspace, user, and packages.

    Precedence: workspace `.ara/canvases/` > user `~/.ara/canvases/` > packages `canvases/`.
    """
    dirs: list[tuple[Path, TemplateSource, str | None]] = []
    if workspace_dir is not None:
        dirs.append((workspace_canvases_dir(workspace_dir), "workspace", None))
    dirs.append((user_canvases_dir(), "user", None))
    if include_packages:
        try:
            from ara.packages import discover_resource_subdirs

            for pkg_name, cdir in discover_resource_subdirs(
                "canvases", workspace_dir=workspace_dir
            ):
                dirs.append((cdir, "package", pkg_name))
        except Exception:
            pass
    for extra in extra_dirs:
        dirs.append((extra.expanduser(), "workspace", None))

    templates: dict[str, LoadedCanvasTemplate] = {}
    errors: list[CanvasTemplateLoadError] = []
    seen_dirs: set[Path] = set()

    for directory, src, pkg_name in dirs:
        directory = Path(os.path.abspath(directory))
        if directory in seen_dirs:
            continue
        seen_dirs.add(directory)
        try:
            with open_template_directory(directory) as handle:
                for name in template_names(handle):
                    path = directory / name
                    try:
                        spec = read_template_spec(handle, name)
                    except (CanvasError, ValueError, OSError, yaml.YAMLError) as exc:
                        errors.append(CanvasTemplateLoadError(source=str(path), error=f"{type(exc).__name__}: {exc}"))
                        continue
                    templates.setdefault(spec.name, LoadedCanvasTemplate(spec, src, path, pkg_name))
        except FileNotFoundError:
            continue
        except (CanvasError, OSError) as exc:
            errors.append(CanvasTemplateLoadError(source=str(directory), error=f"{type(exc).__name__}: {exc}"))
    return templates, errors


def search_canvas_templates(
    templates: Mapping[str, LoadedCanvasTemplate],
    *,
    query: str = "",
    tag: str | None = None,
) -> list[CanvasTemplateSummary]:
    """Filter and rank discovered templates by query and/or tag."""
    norm_tag = tag.strip().lower() if tag else None
    terms = [t for t in re.split(r"\s+", query.strip().lower()) if t]
    scored: list[tuple[int, str, CanvasTemplateSummary]] = []

    for loaded in templates.values():
        if norm_tag and norm_tag not in loaded.spec.tags:
            continue
        summary = loaded.to_summary()
        if not terms:
            scored.append((0, summary.name, summary))
            continue
        haystack_name = summary.name.lower()
        haystack_title = summary.title.lower()
        haystack_desc = summary.description.lower()
        haystack_tags = " ".join(summary.tags)
        haystack_tiles = " ".join(summary.tile_ids).lower()
        score = 0
        matched_all = True
        for term in terms:
            term_score = 0
            if term == haystack_name:
                term_score += 10
            elif term in haystack_name:
                term_score += 6
            if term in haystack_title:
                term_score += 5
            if term in haystack_tags:
                term_score += 4
            if term in haystack_desc:
                term_score += 3
            if term in haystack_tiles:
                term_score += 2
            if term_score == 0:
                matched_all = False
                break
            score += term_score
        if matched_all:
            scored.append((-score, summary.name, summary))

    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]


