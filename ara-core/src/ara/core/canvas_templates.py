"""Declarative Canvas Templates: schema, validation, discovery, and YAML export.

100% UI-framework-free. Templates are reusable, named A2UI v1.0 Canvas boards
(single- or multi-tile) supporting the full spectrum from soup-to-nuts canned
pages (composition + data + optional Monty-sandboxed `handler_code`) to
data-parameterized boards hydrated by the agent or trusted plugins.

Discovery precedence matches Ara's other resource layers:
    workspace `.ara/canvases/` > user `~/.ara/canvases/` > `ara.resources` `canvases/`

Declarative templates contain zero arbitrary host-executable code (optional
`handler_code` runs inside Ara's Monty sandbox), so discovery and application
do not require workspace trust.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ara.core.a2ui import BASIC_CATALOG_ID
from ara.core.canvas_bindings import ToolBinding
from ara.core.canvas import (
    A2UIPayload,
    CanvasError,
    DEFAULT_PAGE_ID,
    DEFAULT_PAGE_TITLE,
    MAX_CANVAS_PAGES,
    MAX_CANVAS_TILES,
    ThreadSurfaceState,
    TileSize,
    _build_validated_a2ui_payload,
    _check_payload_size,
    _validate_data_model_keys,
    default_page_title,
    normalize_page_id,
)

TEMPLATE_SCHEMA_VERSION: Literal[1] = 1
TEMPLATE_FILE_SUFFIXES: tuple[str, ...] = (".yaml", ".yml", ".json")
MAX_TEMPLATE_FILE_BYTES = 1024 * 1024  # 1 MiB guard before parsing
TEMPLATE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TILE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

TemplateSource = Literal["workspace", "user", "package"]
TemplateScope = Literal["workspace", "user"]
TemplateApplyMode = Literal["replace", "append", "new_page"]
TemplateConflictPolicy = Literal["replace", "suffix", "error"]


class CanvasTemplateError(CanvasError):
    """Structured error raised during Canvas template loading, validation, or save."""


def normalize_template_name(raw: str) -> str:
    """Validate and return a normalized lowercase ASCII template slug."""
    cleaned = raw.strip().lower()
    if not cleaned or not TEMPLATE_NAME_RE.fullmatch(cleaned):
        raise CanvasTemplateError(
            "invalid_template_name",
            f"Invalid canvas template name {raw!r}. Use lowercase letters, digits, '-' or '_' (1-64 chars, starting with letter or digit).",
        )
    return cleaned


def _validate_json_schema(schema: dict[str, Any], *, label: str) -> None:
    if not isinstance(schema, dict):
        raise ValueError(f"{label} must be a JSON Schema object.")
    _validate_data_model_keys(schema)
    try:
        import jsonschema

        jsonschema.Draft202012Validator.check_schema(schema)
    except ImportError:
        return
    except Exception as exc:
        raise ValueError(f"Invalid {label}: {exc}") from exc


def _validate_against_json_schema(value: Any, schema: dict[str, Any], *, label: str) -> None:
    try:
        import jsonschema
    except ImportError:
        return
    try:
        jsonschema.Draft202012Validator(schema).validate(value)
    except jsonschema.ValidationError as exc:
        path = "/".join(str(p) for p in exc.absolute_path)
        loc = f" at '/{path}'" if path else ""
        raise CanvasTemplateError(
            "invalid_inputs",
            f"{label} failed schema validation{loc}: {exc.message}",
            hint="Call `describe_canvas_template` to inspect the expected `inputs_schema`.",
        ) from exc


def _schema_satisfied_by(value: Any, schema: dict[str, Any]) -> bool:
    try:
        import jsonschema

        jsonschema.Draft202012Validator(schema).validate(value)
        return True
    except ImportError:
        required = schema.get("required")
        if isinstance(required, list) and isinstance(value, Mapping):
            return all(k in value for k in required)
        return not required
    except Exception:
        return False


def _deep_merge_dicts(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deep-merged copy where nested plain dicts merge and scalars/lists replace."""
    out = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, Mapping) and isinstance(out.get(key), dict):
            out[key] = _deep_merge_dicts(out[key], val)
        else:
            out[key] = copy.deepcopy(dict(val) if isinstance(val, Mapping) else val)
    return out


class CanvasTemplateTile(BaseModel):
    """One declarative A2UI v1.0 tile inside a Canvas template."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str
    title: str | None = None
    size: TileSize = "normal"
    catalog_id: str | None = Field(default=None, alias="catalogId")
    components: list[dict[str, Any]]
    data_model: dict[str, Any] = Field(default_factory=dict, alias="dataModel")
    handler_code: str | None = Field(default=None, alias="handlerCode")
    tool_bindings: dict[str, ToolBinding] = Field(default_factory=dict, alias="toolBindings")
    send_data_model: bool = Field(default=False, alias="sendDataModel")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        cleaned = value.strip()
        if ":" in cleaned or not TILE_ID_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid tile id {value!r}: use 1-64 ASCII characters [A-Za-z0-9_.-] without `:`."
            )
        return cleaned

    @field_validator("components")
    @classmethod
    def _validate_components_nonempty(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not value:
            raise ValueError("Template tile must contain at least one A2UI component.")
        return value

    @field_validator("data_model")
    @classmethod
    def _validate_data_model(cls, value: dict[str, Any]) -> dict[str, Any]:
        _validate_data_model_keys(value)
        return value

    @field_validator("inputs_schema")
    @classmethod
    def _validate_tile_inputs_schema(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            _validate_json_schema(value, label="tile inputs_schema")
        return value


class CanvasTemplatePage(BaseModel):
    """One named page inside a multi-page Canvas template."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str
    title: str | None = None
    tiles: list[CanvasTemplateTile]

    @field_validator("id")
    @classmethod
    def _validate_page_id(cls, value: str) -> str:
        try:
            return normalize_page_id(value)
        except CanvasError as exc:
            raise ValueError(exc.message) from exc

    @field_validator("tiles")
    @classmethod
    def _validate_tiles_nonempty(cls, value: list[CanvasTemplateTile]) -> list[CanvasTemplateTile]:
        if not value:
            raise ValueError("Canvas template page must contain at least one tile.")
        return value


class CanvasTemplateSpec(BaseModel):
    """Canonical Canvas template definition (`.ara/canvases/<name>.yaml`).

    Supports single-page (`tiles: [...]`) and multi-page (`pages: [{id, title, tiles}, ...]`).
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    version: Literal[1] = TEMPLATE_SCHEMA_VERSION
    name: str
    title: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    default_mode: TemplateApplyMode = Field(default="replace", alias="defaultMode")
    prompt_hint: str | None = Field(default=None, alias="promptHint")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")
    tiles: list[CanvasTemplateTile] = Field(default_factory=list)
    pages: list[CanvasTemplatePage] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned or not TEMPLATE_NAME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid canvas template name {value!r}: use lowercase slug [a-z0-9][a-z0-9_-]* (1-64 chars)."
            )
        return cleaned

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in value:
            cleaned = str(raw).strip().lower()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out

    @field_validator("inputs_schema")
    @classmethod
    def _validate_inputs_schema(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            _validate_json_schema(value, label="inputs_schema")
        return value

    def all_tiles(self) -> list[CanvasTemplateTile]:
        if self.pages:
            return [tile for page in self.pages for tile in page.tiles]
        return list(self.tiles)

    @property
    def is_multipage(self) -> bool:
        return bool(self.pages)

    @model_validator(mode="after")
    def _validate_tiles_and_pages(self) -> CanvasTemplateSpec:
        if self.tiles and self.pages:
            raise ValueError("Canvas template cannot specify both top-level `tiles` and `pages`.")
        all_tiles = self.all_tiles()
        if not all_tiles:
            raise ValueError("Canvas template must define at least one tile.")
        if len(self.pages) > MAX_CANVAS_PAGES:
            raise ValueError(
                f"Canvas template defines {len(self.pages)} pages, exceeding limit of {MAX_CANVAS_PAGES}."
            )
        if len(all_tiles) > MAX_CANVAS_TILES:
            raise ValueError(
                f"Canvas template defines {len(all_tiles)} tiles, exceeding limit of {MAX_CANVAS_TILES}."
            )
        seen_pages: set[str] = set()
        for page in self.pages:
            if page.id in seen_pages:
                raise ValueError(f"Duplicate page id {page.id!r} in canvas template {self.name!r}.")
            seen_pages.add(page.id)
        seen_tiles: set[str] = set()
        for tile in all_tiles:
            if tile.id in seen_tiles:
                raise ValueError(f"Duplicate tile id {tile.id!r} in canvas template {self.name!r}.")
            seen_tiles.add(tile.id)
        return self


class CanvasTemplateSummary(BaseModel):
    """Compact template metadata returned by search/list endpoints and tools."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    title: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    source: TemplateSource
    package_name: str | None = Field(default=None, alias="packageName")
    default_mode: TemplateApplyMode = Field(default="replace", alias="defaultMode")
    page_count: int = Field(default=1, alias="pageCount")
    page_ids: list[str] = Field(default_factory=list, alias="pageIds")
    tile_count: int = Field(alias="tileCount")
    tile_ids: list[str] = Field(default_factory=list, alias="tileIds")
    has_inputs: bool = Field(default=False, alias="hasInputs")
    has_handlers: bool = Field(default=False, alias="hasHandlers")
    ready_out_of_box: bool = Field(default=True, alias="readyOutOfBox")
    source_path: str | None = Field(default=None, alias="sourcePath")


class CanvasTemplateLoadError(BaseModel):
    """Diagnostic for an invalid template file encountered during discovery."""

    source: str
    error: str


@dataclass(frozen=True)
class LoadedCanvasTemplate:
    """Validated Canvas template with discovery provenance."""

    spec: CanvasTemplateSpec
    source: TemplateSource
    source_path: Path | None = None
    package_name: str | None = None

    @property
    def has_inputs(self) -> bool:
        return self.spec.inputs_schema is not None or any(
            t.inputs_schema is not None for t in self.spec.all_tiles()
        )

    @property
    def has_handlers(self) -> bool:
        return any(bool(t.handler_code and t.handler_code.strip()) for t in self.spec.all_tiles())

    @property
    def ready_out_of_box(self) -> bool:
        if self.spec.inputs_schema is not None and not _schema_satisfied_by({}, self.spec.inputs_schema):
            return False
        for tile in self.spec.all_tiles():
            if tile.inputs_schema is not None and not _schema_satisfied_by(
                tile.data_model, tile.inputs_schema
            ):
                return False
        return True

    def to_summary(self) -> CanvasTemplateSummary:
        all_tiles = self.spec.all_tiles()
        page_ids = [p.id for p in self.spec.pages] if self.spec.pages else [DEFAULT_PAGE_ID]
        return CanvasTemplateSummary(
            name=self.spec.name,
            title=self.spec.title or self.spec.name.replace("-", " ").replace("_", " ").title(),
            description=self.spec.description,
            tags=list(self.spec.tags),
            source=self.source,
            package_name=self.package_name,
            default_mode=self.spec.default_mode,
            page_count=len(page_ids),
            page_ids=page_ids,
            tile_count=len(all_tiles),
            tile_ids=[t.id for t in all_tiles],
            has_inputs=self.has_inputs,
            has_handlers=self.has_handlers,
            ready_out_of_box=self.ready_out_of_box,
            source_path=str(self.source_path) if self.source_path is not None else None,
        )

    def to_detail_dict(self) -> dict[str, Any]:
        """Full progressive-discovery payload for `describe_canvas_template` and REST detail."""
        summary = self.to_summary().model_dump(mode="json", by_alias=True)
        tile_page_map: dict[str, str] = {}
        pages_info: list[dict[str, Any]] = []
        if self.spec.pages:
            for p in self.spec.pages:
                for t in p.tiles:
                    tile_page_map[t.id] = p.id
                pages_info.append(
                    {
                        "id": p.id,
                        "title": p.title or default_page_title(p.id),
                        "tileIds": [t.id for t in p.tiles],
                    }
                )
        else:
            pages_info.append(
                {
                    "id": DEFAULT_PAGE_ID,
                    "title": DEFAULT_PAGE_TITLE,
                    "tileIds": [t.id for t in self.spec.tiles],
                }
            )
        tiles_info = [
            {
                "id": t.id,
                "pageId": tile_page_map.get(t.id, DEFAULT_PAGE_ID),
                "title": t.title,
                "size": t.size,
                "componentCount": len(t.components),
                "hasHandler": bool(t.handler_code and t.handler_code.strip()),
                "toolBindings": {k: v.tool for k, v in t.tool_bindings.items()},
                "dataModelKeys": sorted(t.data_model.keys()),
                "defaultDataModel": copy.deepcopy(t.data_model),
                "inputsSchema": copy.deepcopy(t.inputs_schema),
            }
            for t in self.spec.all_tiles()
        ]
        return {
            **summary,
            "promptHint": self.spec.prompt_hint,
            "inputsSchema": copy.deepcopy(self.spec.inputs_schema),
            "pages": pages_info,
            "tiles": tiles_info,
        }


def validate_canvas_template_spec(spec: CanvasTemplateSpec) -> list[A2UIPayload]:
    """Validate every tile's A2UI v1.0 components, data model, size budget, and `handler_code`."""
    payloads: list[A2UIPayload] = []
    for tile in spec.all_tiles():
        payload, _actions = _build_validated_a2ui_payload(
            tile.id,
            components=tile.components,
            data_model=tile.data_model,
            send_data_model=tile.send_data_model,
            catalog_id=tile.catalog_id or BASIC_CATALOG_ID,
            title=tile.title,
            handler_code=tile.handler_code,
            tool_bindings=tile.tool_bindings,
        )
        _check_payload_size(payload)
        payloads.append(payload)
    return payloads


def resolve_template_tiles_and_data(
    spec: CanvasTemplateSpec,
    *,
    data: Mapping[str, Any] | None = None,
    tile_ids: Sequence[str] | None = None,
) -> list[tuple[CanvasTemplateTile, dict[str, Any]]]:
    """Select tiles and resolve/validate merged `data_model`s for applying a template."""
    all_tiles = spec.all_tiles()
    if tile_ids is not None:
        requested = [str(t).strip() for t in tile_ids if str(t).strip()]
        if not requested:
            raise CanvasTemplateError(
                "invalid_tile_selection",
                "`tile_ids` cannot be empty when specified.",
            )
        by_id = {t.id: t for t in all_tiles}
        missing = [tid for tid in requested if tid not in by_id]
        if missing:
            raise CanvasTemplateError(
                "invalid_tile_selection",
                f"Unknown tile_id(s) {missing} in template {spec.name!r}. Valid tile_ids: {sorted(by_id)}.",
            )
        seen: set[str] = set()
        selected: list[CanvasTemplateTile] = []
        for tid in requested:
            if tid not in seen:
                seen.add(tid)
                selected.append(by_id[tid])
    else:
        selected = list(all_tiles)

    raw_data: dict[str, Any] | None = None
    if data is not None:
        if not isinstance(data, Mapping):
            raise CanvasTemplateError("invalid_inputs", "`data` must be a JSON object.")
        raw_data = dict(data)
        _validate_data_model_keys(raw_data)

    if spec.inputs_schema is not None:
        _validate_against_json_schema(
            raw_data if raw_data is not None else {},
            spec.inputs_schema,
            label=f"Template {spec.name!r} inputs",
        )

    per_tile_overrides: dict[str, Mapping[str, Any]] = {}
    if raw_data:
        selected_ids = {t.id for t in selected}
        if len(selected) == 1:
            sole = selected[0]
            if (
                len(raw_data) == 1
                and sole.id in raw_data
                and isinstance(raw_data[sole.id], Mapping)
                and sole.id not in sole.data_model
            ):
                per_tile_overrides[sole.id] = raw_data[sole.id]
            else:
                per_tile_overrides[sole.id] = raw_data
        else:
            unknown = sorted(k for k in raw_data if k not in selected_ids)
            if unknown:
                raise CanvasTemplateError(
                    "invalid_inputs",
                    f"Unknown tile id(s) {unknown} in `data` for multi-tile template {spec.name!r}. "
                    f"Expected keys from {sorted(selected_ids)}.",
                )
            for tid, val in raw_data.items():
                if not isinstance(val, Mapping):
                    raise CanvasTemplateError(
                        "invalid_inputs",
                        f"`data[{tid!r}]` must be an object mapping dataModel keys for tile {tid!r}.",
                    )
                per_tile_overrides[tid] = val

    resolved: list[tuple[CanvasTemplateTile, dict[str, Any]]] = []
    for tile in selected:
        override = per_tile_overrides.get(tile.id)
        merged = _deep_merge_dicts(tile.data_model, override) if override is not None else copy.deepcopy(tile.data_model)
        _validate_data_model_keys(merged)
        if tile.inputs_schema is not None:
            _validate_against_json_schema(
                merged,
                tile.inputs_schema,
                label=f"Template {spec.name!r} tile {tile.id!r} data",
            )
        resolved.append((tile, merged))
    return resolved


def resolve_template_pages_and_data(
    spec: CanvasTemplateSpec,
    *,
    data: Mapping[str, Any] | None = None,
    tile_ids: Sequence[str] | None = None,
) -> list[tuple[str | None, str | None, list[tuple[CanvasTemplateTile, dict[str, Any]]]]]:
    """Resolve template into ordered `(page_id_or_none, page_title_or_none, [(tile, data), ...])` groups."""
    resolved_flat = resolve_template_tiles_and_data(spec, data=data, tile_ids=tile_ids)
    if not spec.pages:
        return [(None, None, resolved_flat)]
    merged_by_id = {tile.id: merged for tile, merged in resolved_flat}
    selected_ids = set(merged_by_id.keys())
    groups: list[tuple[str | None, str | None, list[tuple[CanvasTemplateTile, dict[str, Any]]]]] = []
    for page in spec.pages:
        page_pairs = [(t, merged_by_id[t.id]) for t in page.tiles if t.id in selected_ids]
        if page_pairs:
            groups.append((page.id, page.title or default_page_title(page.id), page_pairs))
    return groups


# ── File Loading & Discovery ─────────────────────────────────────────────────


def load_canvas_template_file(
    path: Path,
    *,
    source: TemplateSource = "workspace",
    package_name: str | None = None,
) -> LoadedCanvasTemplate:
    """Parse and strictly validate a single `.yaml`/`.yml`/`.json` Canvas template file."""
    stat = path.stat()
    if stat.st_size > MAX_TEMPLATE_FILE_BYTES:
        raise CanvasTemplateError(
            "template_too_large",
            f"Canvas template {path.name!r} ({stat.st_size} bytes) exceeds {MAX_TEMPLATE_FILE_BYTES} bytes.",
        )
    raw_text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".json":
        parsed = json.loads(raw_text)
    else:
        parsed = yaml.safe_load(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError("Canvas template file must contain a YAML/JSON object at top level.")
    payload = dict(parsed)
    payload.setdefault("name", path.stem.lower())
    spec = CanvasTemplateSpec.model_validate(payload)
    validate_canvas_template_spec(spec)
    return LoadedCanvasTemplate(
        spec=spec,
        source=source,
        source_path=path.resolve(),
        package_name=package_name,
    )


def workspace_canvases_dir(workspace_dir: Path) -> Path:
    return workspace_dir.resolve() / ".ara" / "canvases"


def user_canvases_dir() -> Path:
    return Path.home() / ".ara" / "canvases"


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
        if not directory.is_dir():
            continue
        resolved_dir = directory.resolve()
        if resolved_dir in seen_dirs:
            continue
        seen_dirs.add(resolved_dir)
        files = sorted(
            p
            for p in resolved_dir.iterdir()
            if p.is_file() and p.suffix.lower() in TEMPLATE_FILE_SUFFIXES
        )
        for path in files:
            try:
                loaded = load_canvas_template_file(path, source=src, package_name=pkg_name)
            except (ValidationError, CanvasError, ValueError, OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
                errors.append(
                    CanvasTemplateLoadError(
                        source=str(path),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                continue
            if loaded.spec.name not in templates:
                templates[loaded.spec.name] = loaded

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


# ── Export / Save Helpers ────────────────────────────────────────────────────


class _LiteralBlockSafeDumper(yaml.SafeDumper):
    """PyYAML SafeDumper that renders multiline strings (e.g. `handler_code`) as `|` blocks."""


def _str_representer(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    # Force double-quoted escaping for YAML 1.1 non-LF line breaks and control chars
    # (e.g. U+0085 NEL, U+2028/U+2029, CR) so `yaml.safe_load` round-trips losslessly.
    if any(
        ch in ("\r", "\x85", "\u2028", "\u2029")
        or (ord(ch) < 0x20 and ch not in ("\n", "\t"))
        or (0x7F <= ord(ch) <= 0x9F)
        for ch in data
    ):
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style='"')
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_LiteralBlockSafeDumper.add_representer(str, _str_representer)


@dataclass(frozen=True)
class ExportedCanvasTemplate:
    """Result of serializing a live `ThreadSurfaceState` into a `CanvasTemplateSpec`."""

    spec: CanvasTemplateSpec
    yaml_text: str
    skipped_extension_tiles: list[str]
    skipped_non_a2ui_tiles: list[str]


def export_canvas_state_to_template(
    state: ThreadSurfaceState,
    *,
    name: str,
    title: str | None = None,
    description: str = "",
    tags: Sequence[str] = (),
    default_mode: TemplateApplyMode = "replace",
    prompt_hint: str | None = None,
    tile_ids: Sequence[str] | None = None,
    page_id: str | None = None,
    include_data: bool = True,
    inputs_schema: dict[str, Any] | None = None,
) -> ExportedCanvasTemplate:
    """Export active model-owned A2UI Canvas tiles (single- or multi-page) into a `CanvasTemplateSpec`."""
    norm_name = normalize_template_name(name)
    active = state.active_canvas_records()

    filter_page_id: str | None = None
    if page_id is not None and page_id.strip():
        filter_page_id = normalize_page_id(page_id)
        if state.layout.get_page(filter_page_id) is None:
            raise CanvasTemplateError("not_found", f"Canvas page {filter_page_id!r} not found.")
        active = [rec for rec in active if rec.page_id == filter_page_id]

    if tile_ids is not None:
        wanted = {str(t).strip() for t in tile_ids if str(t).strip()}
        if not wanted:
            raise CanvasTemplateError("invalid_tile_selection", "`tile_ids` cannot be empty when specified.")
        selected = [
            rec for rec in active if rec.surface_id in wanted or rec.instance_id in wanted
        ]
        found_refs = {r.surface_id for r in selected} | {r.instance_id for r in selected}
        missing = sorted(w for w in wanted if w not in found_refs)
        if missing:
            raise CanvasTemplateError(
                "not_found",
                f"Active Canvas tile(s) not found: {missing}.",
            )
    else:
        selected = active

    skipped_ext: list[str] = []
    skipped_non_a2ui: list[str] = []
    used_ids: set[str] = set()
    tiles_by_page: dict[str, list[CanvasTemplateTile]] = {}
    flat_tiles: list[CanvasTemplateTile] = []

    for rec in selected:
        if rec.owner_kind == "extension":
            skipped_ext.append(rec.surface_id)
            continue
        if not isinstance(rec.payload, A2UIPayload):
            skipped_non_a2ui.append(rec.surface_id)
            continue
        tid = rec.surface_id
        if tid in used_ids:
            idx = 2
            while f"{tid}-{idx}" in used_ids:
                idx += 1
            tid = f"{tid}-{idx}"
        used_ids.add(tid)
        tpl_tile = CanvasTemplateTile(
            id=tid,
            title=rec.payload.title,
            size=rec.size,
            catalog_id=(
                rec.payload.catalog_id
                if rec.payload.catalog_id and rec.payload.catalog_id != BASIC_CATALOG_ID
                else None
            ),
            components=copy.deepcopy(rec.payload.components),
            data_model=copy.deepcopy(rec.payload.data_model) if include_data else {},
            handler_code=rec.payload.handler_code,
            tool_bindings=copy.deepcopy(rec.payload.tool_bindings),
            send_data_model=rec.payload.send_data_model,
        )
        flat_tiles.append(tpl_tile)
        tiles_by_page.setdefault(rec.page_id, []).append(tpl_tile)

    if not flat_tiles:
        detail = ""
        if skipped_ext:
            detail = f" (skipped plugin-owned tiles: {', '.join(skipped_ext)})"
        raise CanvasTemplateError(
            "empty_canvas",
            f"No exportable model-owned A2UI tiles on the Canvas{detail}.",
            hint="Render at least one A2UI tile on the Canvas before saving a template.",
        )

    # Preserve multi-page structure unless exporting a single default `main` page or explicit `page_id`.
    populated_pages = [p for p in state.layout.pages if tiles_by_page.get(p.id)]
    use_pages = filter_page_id is None and (
        len(populated_pages) > 1
        or (
            len(populated_pages) == 1
            and (
                populated_pages[0].id != DEFAULT_PAGE_ID
                or populated_pages[0].title != DEFAULT_PAGE_TITLE
            )
        )
    )
    pages_field: list[CanvasTemplatePage] = []
    tiles_field: list[CanvasTemplateTile] = []
    if use_pages:
        for p in populated_pages:
            pages_field.append(
                CanvasTemplatePage(
                    id=p.id,
                    title=p.title,
                    tiles=tiles_by_page[p.id],
                )
            )
    else:
        tiles_field = flat_tiles

    spec = CanvasTemplateSpec(
        version=TEMPLATE_SCHEMA_VERSION,
        name=norm_name,
        title=title.strip() if isinstance(title, str) and title.strip() else None,
        description=description.strip(),
        tags=list(tags),
        default_mode=default_mode,
        prompt_hint=prompt_hint.strip() if isinstance(prompt_hint, str) and prompt_hint.strip() else None,
        inputs_schema=copy.deepcopy(inputs_schema) if inputs_schema is not None else None,
        tiles=tiles_field,
        pages=pages_field,
    )
    validate_canvas_template_spec(spec)
    yaml_text = dump_canvas_template_yaml(spec)
    return ExportedCanvasTemplate(
        spec=spec,
        yaml_text=yaml_text,
        skipped_extension_tiles=skipped_ext,
        skipped_non_a2ui_tiles=skipped_non_a2ui,
    )


def _tile_to_yaml_dict(tile: CanvasTemplateTile) -> dict[str, Any]:
    td: dict[str, Any] = {"id": tile.id}
    if tile.title:
        td["title"] = tile.title
    if tile.size != "normal":
        td["size"] = tile.size
    if tile.catalog_id:
        td["catalog_id"] = tile.catalog_id
    td["components"] = tile.components
    if tile.data_model:
        td["data_model"] = tile.data_model
    if tile.handler_code:
        td["handler_code"] = tile.handler_code
    if tile.tool_bindings:
        td["tool_bindings"] = {
            k: v.model_dump(mode="json", exclude_defaults=True)
            for k, v in tile.tool_bindings.items()
        }
    if tile.send_data_model:
        td["send_data_model"] = True
    if tile.inputs_schema is not None:
        td["inputs_schema"] = tile.inputs_schema
    return td


def dump_canvas_template_yaml(spec: CanvasTemplateSpec) -> str:
    """Serialize a `CanvasTemplateSpec` into clean, human-editable YAML."""
    doc: dict[str, Any] = {
        "version": spec.version,
        "name": spec.name,
    }
    if spec.title:
        doc["title"] = spec.title
    if spec.description:
        doc["description"] = spec.description
    if spec.tags:
        doc["tags"] = list(spec.tags)
    if spec.default_mode != "replace":
        doc["default_mode"] = spec.default_mode
    if spec.prompt_hint:
        doc["prompt_hint"] = spec.prompt_hint
    if spec.inputs_schema is not None:
        doc["inputs_schema"] = spec.inputs_schema
    if spec.pages:
        pages_out: list[dict[str, Any]] = []
        for page in spec.pages:
            pd: dict[str, Any] = {"id": page.id}
            if page.title:
                pd["title"] = page.title
            pd["tiles"] = [_tile_to_yaml_dict(t) for t in page.tiles]
            pages_out.append(pd)
        doc["pages"] = pages_out
    else:
        doc["tiles"] = [_tile_to_yaml_dict(t) for t in spec.tiles]
    return yaml.dump(
        doc,
        Dumper=_LiteralBlockSafeDumper,
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )


def save_canvas_template_file(
    spec: CanvasTemplateSpec,
    *,
    scope: TemplateScope,
    workspace_dir: Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Atomically write a validated Canvas template YAML file to workspace or user dir."""
    norm_name = normalize_template_name(spec.name)
    if scope == "workspace":
        if workspace_dir is None:
            raise CanvasTemplateError("missing_workspace", "Workspace directory is required for workspace scope.")
        target_dir = workspace_canvases_dir(workspace_dir)
    else:
        target_dir = user_canvases_dir()

    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = (target_dir / f"{norm_name}.yaml").resolve()
    if target_path.parent != target_dir.resolve():
        raise CanvasTemplateError("invalid_template_name", "Template path escapes target directory.")

    # Check collisions with .yml/.json siblings too so there aren't ambiguous duplicates.
    existing_siblings = [
        target_dir / f"{norm_name}{ext}"
        for ext in TEMPLATE_FILE_SUFFIXES
        if (target_dir / f"{norm_name}{ext}").exists()
    ]
    if existing_siblings and not overwrite:
        raise CanvasTemplateError(
            "already_exists",
            f"Canvas template {norm_name!r} already exists at {existing_siblings[0]}.",
            hint="Pass `overwrite=True` or choose a different template name.",
        )

    validate_canvas_template_spec(spec)
    content = dump_canvas_template_yaml(spec)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{norm_name}-", suffix=".tmp", dir=str(target_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, target_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    # Clean up alternate-extension sibling (.yml/.json) when overwriting cleanly as .yaml.
    for sibling in existing_siblings:
        if sibling.resolve() != target_path:
            try:
                sibling.unlink()
            except OSError:
                pass

    return target_path


def delete_canvas_template_file(
    name: str,
    *,
    scope: TemplateScope,
    workspace_dir: Path | None = None,
) -> Path:
    """Delete a saved Canvas template file from workspace or user scope."""
    norm_name = normalize_template_name(name)
    if scope == "workspace":
        if workspace_dir is None:
            raise CanvasTemplateError("missing_workspace", "Workspace directory is required for workspace scope.")
        target_dir = workspace_canvases_dir(workspace_dir)
    else:
        target_dir = user_canvases_dir()

    if not target_dir.is_dir():
        raise CanvasTemplateError("not_found", f"Canvas template {norm_name!r} not found in {scope} scope.")

    for ext in TEMPLATE_FILE_SUFFIXES:
        candidate = (target_dir / f"{norm_name}{ext}").resolve()
        if candidate.parent == target_dir.resolve() and candidate.is_file():
            candidate.unlink()
            return candidate

    raise CanvasTemplateError("not_found", f"Canvas template {norm_name!r} not found in {scope} scope.")
