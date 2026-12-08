"""Export a live Canvas as YAML with stable round-trip serialization."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import yaml

from ara.core.a2ui import BASIC_CATALOG_ID, get_basic_catalog
from ara.core.canvas import (
    DEFAULT_PAGE_ID, DEFAULT_PAGE_TITLE, A2UIPayload, SurfaceRecord, ThreadSurfaceState, normalize_page_id,
)
from ara.core.recipes.spec import QueryRecipe, strip_live_recipe_tile_data
from ara.core.template_library.spec import (
    TEMPLATE_SCHEMA_VERSION, CanvasTemplateError, CanvasTemplatePage, CanvasTemplateSpec,
    CanvasTemplateTile, TemplateApplyMode, frozen_components, normalize_template_name,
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


def _export_tile_from_record(
    rec: SurfaceRecord,
    tid: str,
    *,
    include_data: bool,
    live_module: bool,
    snapshot: bool,
    source_schema_digests: Mapping[str, str] | None = None,
) -> tuple[CanvasTemplateTile, bool]:
    assert isinstance(rec.payload, A2UIPayload)
    rb = rec.payload.recipe_binding
    rb = rb.model_copy(deep=True) if rb is not None and not snapshot else None
    if live_module:
        if rb is not None:
            tile_dm = strip_live_recipe_tile_data(rec.payload.data_model, rb)
        elif any(b.on_load for b in rec.payload.tool_bindings.values()):
            tile_dm = copy.deepcopy(rec.payload.initial_data_model or {})
        else:
            tile_dm = copy.deepcopy(rec.payload.data_model) if include_data else {}
    else:
        tile_dm = copy.deepcopy(rec.payload.data_model) if include_data or snapshot else {}
    tpl_tile = CanvasTemplateTile(
        id=tid,
        title=rec.payload.title,
        size=rec.size,
        catalog_id=(
            rec.payload.catalog_id
            if rec.payload.catalog_id and rec.payload.catalog_id != BASIC_CATALOG_ID
            else None
        ),
        components=copy.deepcopy(frozen_components(rec.payload.components) if snapshot else rec.payload.components),
        data_model=tile_dm,
        handler_code=None if snapshot else rec.payload.handler_code,
        tool_bindings={} if snapshot else copy.deepcopy(rec.payload.tool_bindings),
        recipe_binding=rb,
        send_data_model=rec.payload.send_data_model,
    )
    has_live_source = rb is not None or any(b.on_load for b in tpl_tile.tool_bindings.values())
    return tpl_tile, has_live_source


def _collect_export_tiles(
    state: ThreadSurfaceState,
    selected: Sequence[SurfaceRecord],
    *,
    authored_by: Literal["user", "model"],
    operator_reviewed: bool,
    include_data: bool,
    live_module: bool,
    snapshot: bool,
    source_schema_digests: Mapping[str, str] | None = None,
) -> tuple[
    list[CanvasTemplateTile],
    dict[str, list[CanvasTemplateTile]],
    dict[str, QueryRecipe],
    list[str],
    list[str],
    int,
    Literal["user", "model"],
]:
    skipped_ext: list[str] = []
    skipped_non_a2ui: list[str] = []
    used_ids: set[str] = set()
    tiles_by_page: dict[str, list[CanvasTemplateTile]] = {}
    flat_tiles: list[CanvasTemplateTile] = []
    exported_recipes: dict[str, QueryRecipe] = {}
    live_tile_count = 0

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
        tpl_tile, is_live_tile = _export_tile_from_record(
            rec, tid, include_data=include_data, live_module=live_module, snapshot=snapshot,
        )
        if is_live_tile:
            live_tile_count += 1
        if tpl_tile.recipe_binding is not None:
            r_name = tpl_tile.recipe_binding.recipe
            r_spec = state.recipes.get(r_name)
            if r_spec is None:
                raise CanvasTemplateError(
                    "missing_recipe",
                    f"Tile {tid!r} references recipe {r_name!r}, which is not registered on this thread.",
                )
            recipe_copy = r_spec.model_copy(deep=True)
            if live_module and source_schema_digests:
                for src in recipe_copy.sources.values():
                    digest = source_schema_digests.get(src.tool)
                    if digest:
                        src.schema_digest = digest
            if not operator_reviewed and recipe_copy.authored_by == "model":
                authored_by = "model"
            exported_recipes[r_name] = recipe_copy
        if not operator_reviewed and not rec.payload.trusted_template and (
            tpl_tile.tool_bindings or tpl_tile.handler_code or tpl_tile.recipe_binding
        ):
            authored_by = "model"
        flat_tiles.append(tpl_tile)
        tiles_by_page.setdefault(rec.page_id, []).append(tpl_tile)

    return (
        flat_tiles,
        tiles_by_page,
        exported_recipes,
        skipped_ext,
        skipped_non_a2ui,
        live_tile_count,
        authored_by,
    )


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
    live_module: bool = False,
    snapshot: bool = False,
    inputs_schema: dict[str, Any] | None = None,
    source_schema_digests: Mapping[str, str] | None = None,
) -> ExportedCanvasTemplate:
    """Export active model-owned A2UI Canvas tiles (single- or multi-page) into a `CanvasTemplateSpec`."""
    if live_module and snapshot:
        raise CanvasTemplateError("invalid_export_kind", "A live module cannot also be a frozen snapshot.")
    norm_name = normalize_template_name(name)
    selected, filter_page_id = _select_export_records(state, page_id, tile_ids)
    (
        flat_tiles,
        tiles_by_page,
        exported_recipes,
        skipped_ext,
        skipped_non_a2ui,
        live_tile_count,
        authored_by,
    ) = _collect_export_tiles(
        state,
        selected,
        authored_by=authored_by,
        operator_reviewed=operator_reviewed,
        include_data=include_data,
        live_module=live_module,
        snapshot=snapshot,
        source_schema_digests=source_schema_digests,
    )

    if not flat_tiles:
        detail = ""
        if skipped_ext:
            detail = f" (skipped plugin-owned tiles: {', '.join(skipped_ext)})"
        raise CanvasTemplateError(
            "empty_canvas",
            f"No exportable model-owned A2UI tiles on the Canvas{detail}.",
            hint="Render at least one A2UI tile on the Canvas before saving a template.",
        )
    if live_module and live_tile_count == 0:
        raise CanvasTemplateError(
            "not_live_replayable",
            "Cannot save as a Live Module: no selected tiles are backed by a Query Recipe or `on_load` MCP binding.",
            hint="Save as a static snapshot (`live_module=false`) or back tiles with a Query Recipe first.",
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
            pages_field.append(CanvasTemplatePage(id=p.id, title=p.title, tiles=tiles_by_page[p.id]))
    else:
        tiles_field = flat_tiles

    basic_names = set(get_basic_catalog().components.keys())
    required_components = sorted({
        str(node["component"])
        for tile in flat_tiles
        for node in tile.components
        if isinstance(node, Mapping)
        and isinstance(node.get("component"), str)
        and node["component"] not in basic_names
    }) if live_module else []

    spec = CanvasTemplateSpec(
        version=TEMPLATE_SCHEMA_VERSION,
        name=norm_name,
        kind="snapshot" if snapshot else "live_module" if live_module else "template",
        authored_by=authored_by,
        title=title.strip() if isinstance(title, str) and title.strip() else None,
        description=description.strip(),
        tags=list(tags),
        default_mode=default_mode,
        prompt_hint=prompt_hint.strip() if isinstance(prompt_hint, str) and prompt_hint.strip() else None,
        inputs_schema=copy.deepcopy(inputs_schema) if inputs_schema is not None else None,
        required_components=required_components,
        recipes=exported_recipes,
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
    if tile.recipe_binding is not None:
        td["recipe_binding"] = tile.recipe_binding.model_dump(mode="json", exclude_defaults=True)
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
    if spec.kind != "template":
        doc["kind"] = spec.kind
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
    if spec.required_components:
        doc["required_components"] = list(spec.required_components)
    if spec.recipes:
        doc["recipes"] = {
            r_name: r_spec.model_dump(mode="json", exclude_defaults=True)
            for r_name, r_spec in spec.recipes.items()
        }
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


