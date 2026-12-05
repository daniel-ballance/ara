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
from ara.core.canvas import (
    A2UIPayload,
    CanvasError,
    MAX_CANVAS_TILES,
    ThreadSurfaceState,
    TileSize,
    _build_validated_a2ui_payload,
    _check_payload_size,
    _validate_data_model_keys,
)

TEMPLATE_SCHEMA_VERSION: Literal[1] = 1
TEMPLATE_FILE_SUFFIXES: tuple[str, ...] = (".yaml", ".yml", ".json")
MAX_TEMPLATE_FILE_BYTES = 1024 * 1024  # 1 MiB guard before parsing
TEMPLATE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TILE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

TemplateSource = Literal["workspace", "user", "package"]
TemplateScope = Literal["workspace", "user"]
TemplateApplyMode = Literal["replace", "append"]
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


class CanvasTemplateSpec(BaseModel):
    """Canonical Canvas template definition (`.ara/canvases/<name>.yaml`)."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    version: Literal[1] = TEMPLATE_SCHEMA_VERSION
    name: str
    title: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    default_mode: TemplateApplyMode = Field(default="replace", alias="defaultMode")
    prompt_hint: str | None = Field(default=None, alias="promptHint")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")
    tiles: list[CanvasTemplateTile]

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

    @model_validator(mode="after")
    def _validate_tiles(self) -> CanvasTemplateSpec:
        if not self.tiles:
            raise ValueError("Canvas template must define at least one tile.")
        if len(self.tiles) > MAX_CANVAS_TILES:
            raise ValueError(
                f"Canvas template defines {len(self.tiles)} tiles, exceeding limit of {MAX_CANVAS_TILES}."
            )
        seen: set[str] = set()
        for tile in self.tiles:
            if tile.id in seen:
                raise ValueError(f"Duplicate tile id {tile.id!r} in canvas template {self.name!r}.")
            seen.add(tile.id)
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
            t.inputs_schema is not None for t in self.spec.tiles
        )

    @property
    def has_handlers(self) -> bool:
        return any(bool(t.handler_code and t.handler_code.strip()) for t in self.spec.tiles)

    @property
    def ready_out_of_box(self) -> bool:
        if self.spec.inputs_schema is not None and not _schema_satisfied_by({}, self.spec.inputs_schema):
            return False
        for tile in self.spec.tiles:
            if tile.inputs_schema is not None and not _schema_satisfied_by(
                tile.data_model, tile.inputs_schema
            ):
                return False
        return True

    def to_summary(self) -> CanvasTemplateSummary:
        return CanvasTemplateSummary(
            name=self.spec.name,
            title=self.spec.title or self.spec.name.replace("-", " ").replace("_", " ").title(),
            description=self.spec.description,
            tags=list(self.spec.tags),
            source=self.source,
            package_name=self.package_name,
            default_mode=self.spec.default_mode,
            tile_count=len(self.spec.tiles),
            tile_ids=[t.id for t in self.spec.tiles],
            has_inputs=self.has_inputs,
            has_handlers=self.has_handlers,
            ready_out_of_box=self.ready_out_of_box,
            source_path=str(self.source_path) if self.source_path is not None else None,
        )

    def to_detail_dict(self) -> dict[str, Any]:
        """Full progressive-discovery payload for `describe_canvas_template` and REST detail."""
        summary = self.to_summary().model_dump(mode="json", by_alias=True)
        tiles_info = [
            {
                "id": t.id,
                "title": t.title,
                "size": t.size,
                "componentCount": len(t.components),
                "hasHandler": bool(t.handler_code and t.handler_code.strip()),
                "dataModelKeys": sorted(t.data_model.keys()),
                "defaultDataModel": copy.deepcopy(t.data_model),
                "inputsSchema": copy.deepcopy(t.inputs_schema),
            }
            for t in self.spec.tiles
        ]
        return {
            **summary,
            "promptHint": self.spec.prompt_hint,
            "inputsSchema": copy.deepcopy(self.spec.inputs_schema),
            "tiles": tiles_info,
        }


def validate_canvas_template_spec(spec: CanvasTemplateSpec) -> list[A2UIPayload]:
    """Validate every tile's A2UI v1.0 components, data model, size budget, and `handler_code`."""
    payloads: list[A2UIPayload] = []
    for tile in spec.tiles:
        payload, _actions = _build_validated_a2ui_payload(
            tile.id,
            components=tile.components,
            data_model=tile.data_model,
            send_data_model=tile.send_data_model,
            catalog_id=tile.catalog_id or BASIC_CATALOG_ID,
            title=tile.title,
            handler_code=tile.handler_code,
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
    if tile_ids is not None:
        requested = [str(t).strip() for t in tile_ids if str(t).strip()]
        if not requested:
            raise CanvasTemplateError(
                "invalid_tile_selection",
                "`tile_ids` cannot be empty when specified.",
            )
        by_id = {t.id: t for t in spec.tiles}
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
        selected = list(spec.tiles)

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
            # Ergonomic shorthand: allow either `{tile_id: {...}}` or flat `{...}` for 1-tile templates.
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
    include_data: bool = True,
    inputs_schema: dict[str, Any] | None = None,
) -> ExportedCanvasTemplate:
    """Export active model-owned A2UI Canvas tiles into a validated `CanvasTemplateSpec`."""
    norm_name = normalize_template_name(name)
    active = state.active_canvas_records()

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

    tiles: list[CanvasTemplateTile] = []
    skipped_ext: list[str] = []
    skipped_non_a2ui: list[str] = []
    used_ids: set[str] = set()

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
        tiles.append(
            CanvasTemplateTile(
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
                send_data_model=rec.payload.send_data_model,
            )
        )

    if not tiles:
        detail = ""
        if skipped_ext:
            detail = f" (skipped plugin-owned tiles: {', '.join(skipped_ext)})"
        raise CanvasTemplateError(
            "empty_canvas",
            f"No exportable model-owned A2UI tiles on the Canvas{detail}.",
            hint="Render at least one A2UI tile on the Canvas before saving a template.",
        )

    spec = CanvasTemplateSpec(
        version=TEMPLATE_SCHEMA_VERSION,
        name=norm_name,
        title=title.strip() if isinstance(title, str) and title.strip() else None,
        description=description.strip(),
        tags=list(tags),
        default_mode=default_mode,
        prompt_hint=prompt_hint.strip() if isinstance(prompt_hint, str) and prompt_hint.strip() else None,
        inputs_schema=copy.deepcopy(inputs_schema) if inputs_schema is not None else None,
        tiles=tiles,
    )
    validate_canvas_template_spec(spec)
    yaml_text = dump_canvas_template_yaml(spec)
    return ExportedCanvasTemplate(
        spec=spec,
        yaml_text=yaml_text,
        skipped_extension_tiles=skipped_ext,
        skipped_non_a2ui_tiles=skipped_non_a2ui,
    )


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
    tiles_out: list[dict[str, Any]] = []
    for tile in spec.tiles:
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
        if tile.send_data_model:
            td["send_data_model"] = True
        if tile.inputs_schema is not None:
            td["inputs_schema"] = tile.inputs_schema
        tiles_out.append(td)
    doc["tiles"] = tiles_out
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
