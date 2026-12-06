"""Select template tiles and resolve validated application inputs."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

from ara.core.canvas.models import default_page_title
from ara.core.template_library.spec import CanvasTemplateError, CanvasTemplateSpec, CanvasTemplateTile
from ara.core.template_library.validation import validate_against_json_schema, validate_template_inputs

def _deep_merge_dicts(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deep-merged copy where nested plain dicts merge and scalars/lists replace."""
    out = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, Mapping) and isinstance(out.get(key), dict):
            out[key] = _deep_merge_dicts(out[key], val)
        else:
            out[key] = copy.deepcopy(dict(val) if isinstance(val, Mapping) else val)
    return out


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
        validate_template_inputs(raw_data)

    if spec.inputs_schema is not None:
        validate_against_json_schema(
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
        try:
            merged = _deep_merge_dicts(tile.data_model, override) if override is not None else copy.deepcopy(tile.data_model)
        except (ValueError, TypeError, RecursionError) as exc:
            raise CanvasTemplateError("invalid_inputs", f"Could not merge inputs for tile {tile.id!r}: {exc}") from exc
        validate_template_inputs(merged)
        if tile.inputs_schema is not None:
            validate_against_json_schema(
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


