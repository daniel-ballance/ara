"""Export a live Canvas as YAML with stable round-trip serialization."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import yaml

from ara.core.a2ui import BASIC_CATALOG_ID
from ara.core.canvas import (
    DEFAULT_PAGE_ID, DEFAULT_PAGE_TITLE, A2UIPayload, SurfaceRecord, ThreadSurfaceState, normalize_page_id,
)
from ara.core.template_library.spec import (
    TEMPLATE_SCHEMA_VERSION, CanvasTemplateError, CanvasTemplatePage, CanvasTemplateSpec,
    CanvasTemplateTile, TemplateApplyMode, normalize_template_name,
)
from ara.core.template_library.validation import validate_canvas_template_spec

class _LiteralBlockSafeDumper(yaml.SafeDumper):
    """Render multiline handlers and keep exported documents free of aliases."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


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


def _select_export_records(
    state: ThreadSurfaceState, page_id: str | None, tile_ids: Sequence[str] | None,
) -> tuple[list[SurfaceRecord], str | None]:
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
        active = [
            rec for rec in active if rec.surface_id in wanted or rec.instance_id in wanted
        ]
        found_refs = {r.surface_id for r in active} | {r.instance_id for r in active}
        missing = sorted(w for w in wanted if w not in found_refs)
        if missing:
            raise CanvasTemplateError(
                "not_found",
                f"Active Canvas tile(s) not found: {missing}.",
            )

    return active, filter_page_id


def export_canvas_state_to_template(
    state: ThreadSurfaceState,
    *,
    name: str,
    authored_by: Literal["user", "model"] = "user",
    operator_reviewed: bool = False,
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
    selected, filter_page_id = _select_export_records(state, page_id, tile_ids)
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
        if not operator_reviewed and not rec.payload.trusted_template and (
            tpl_tile.tool_bindings or tpl_tile.handler_code
        ):
            authored_by = "model"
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
        authored_by=authored_by,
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
    if spec.authored_by == "model":
        doc["authored_by"] = spec.authored_by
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


