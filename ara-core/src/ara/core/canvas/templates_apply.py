"""Pure `apply_template` transition materializing resolved Canvas Template tiles (bound on `ThreadSurfaceState`)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from ara.core.a2ui import BASIC_CATALOG_ID
from ara.core.canvas.models import (
    DEFAULT_PAGE_ID,
    MAX_CANVAS_PAGES,
    MAX_CANVAS_TILES,
    A2UIPayload,
    CanvasCommit,
    CanvasError,
    CanvasPage,
    CommitActor,
    ExtensionBinding,
    OwnerKind,
    RevealHint,
    SurfaceRecord,
    TileSize,
    default_page_title,
    normalize_page_id,
)
from ara.core.canvas.payloads import (
    build_validated_a2ui_payload,
    check_payload_size,
    new_instance_id,
)

if TYPE_CHECKING:
    from ara.core.canvas.state import ThreadSurfaceState


_PreparedTile = tuple[str, TileSize, A2UIPayload, ExtensionBinding | None]
_PreparedGroup = tuple[str | None, str | None, list[_PreparedTile]]
_PageGroup = tuple[CanvasPage, list[_PreparedTile]]


def apply_template(
    state: ThreadSurfaceState,
    *,
    tiles: Sequence[Mapping[str, Any]] = (),
    pages_spec: Sequence[Mapping[str, Any]] | None = None,
    owner_kind: OwnerKind,
    actor: CommitActor,
    mode: Literal["replace", "append", "new_page"] = "replace",
    on_conflict: Literal["replace", "suffix", "error"] = "suffix",
    target_page_id: str | None = None,
    target_page_title: str | None = None,
    extension_binding: ExtensionBinding | None = None,
    scope_prefix: str | None = None,
    recipes: Mapping[str, Any] | None = None,
    frozen: bool = False,
    reveal_hint: RevealHint = "auto",
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit, list[SurfaceRecord]]:
    """Atomically mount one or more validated Canvas tiles (single- or multi-page) from a template.

    All tile payloads, IDs, page budgets, and tile-limit budgets are validated
    before any mutation occurs.
    - `replace`: retires existing same-owner Canvas tiles (on `target_page_id` if specified
      for single-page templates, or across the whole Canvas for multi-page / unscoped apply),
      while preserving inline cards and other owners' Canvas tiles.
    - `append`: appends tiles onto the target/named page(s).
    - `new_page`: allocates fresh page(s) without touching existing pages or tiles.
    """
    prepared = _prepare_tiles(
        tiles, pages_spec, target_page_id, target_page_title, owner_kind, extension_binding, scope_prefix,
    )
    ts = now or datetime.now(UTC)
    nxt = state.model_copy(deep=True)
    changed_surfaces: list[SurfaceRecord] = []
    multipage = pages_spec is not None and (len(prepared) > 1 or prepared[0][0] is not None)
    if mode == "replace":
        _retire_replaced_tiles(
            nxt, changed_surfaces, owner_kind, extension_binding, target_page_id, multipage, ts,
        )
        if owner_kind in ("model", "module") and (target_page_id is None or multipage):
            nxt.recipes.clear()
    if recipes:
        from ara.core.recipes.spec import validate_recipes_map

        for r_name, r_spec in validate_recipes_map(recipes).items():
            nxt.recipes[r_name] = r_spec.model_copy(deep=True)
    groups = _allocate_template_pages(nxt, prepared, mode, target_page_id, target_page_title)
    planned = _plan_template_tiles(nxt, groups, changed_surfaces, owner_kind, extension_binding, on_conflict, ts)

    created_records: list[SurfaceRecord] = []
    for page_obj, final_id, tile_size, payload, resolved_binding in planned:
        iid = new_instance_id()
        rec = SurfaceRecord(
            instance_id=iid,
            surface_id=final_id,
            owner_kind=owner_kind,
            placement="canvas",
            content_rev=1,
            size=tile_size,
            page_id=page_obj.id,
            payload=payload,
            extension_binding=resolved_binding.model_copy(deep=True) if resolved_binding is not None else None,
            frozen=frozen,
            stale=False,
            created_at=ts,
            updated_at=ts,
        )
        nxt.surfaces[iid] = rec
        nxt.active_by_name[final_id] = iid
        nxt._archive_payload(iid, 1, payload)
        page_obj.order.append(iid)
        rec_copy = rec.model_copy(deep=True)
        changed_surfaces.append(rec_copy)
        created_records.append(rec_copy)

    nxt.layout.sync_order()
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    first_page_id = groups[0][0].id
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="apply_template",
        actor=actor,
        reveal_hint=reveal_hint,
        reveal_page_id=first_page_id,
        surfaces=changed_surfaces,
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, created_records


def _prepare_tiles(
    tiles: Sequence[Mapping[str, Any]], pages_spec: Sequence[Mapping[str, Any]] | None,
    target_page_id: str | None, target_page_title: str | None, owner_kind: OwnerKind,
    extension_binding: ExtensionBinding | None, scope_prefix: str | None,
) -> list[_PreparedGroup]:
    # Normalize inputs into an ordered list of `(page_id_hint, page_title_hint, raw_tile)` entries.
    grouped_pages: list[tuple[str | None, str | None, list[Mapping[str, Any]]]] = []
    if pages_spec is not None:
        for p_entry in pages_spec:
            p_tiles = list(p_entry.get("tiles") or [])
            if not p_tiles:
                continue
            grouped_pages.append(
                (
                    str(p_entry.get("id") or "").strip() or None,
                    str(p_entry.get("title") or "").strip() or None,
                    p_tiles,
                )
            )
    elif tiles:
        grouped_pages.append((target_page_id, target_page_title, list(tiles)))

    if not grouped_pages:
        raise CanvasError("empty_template", "Canvas template contains no tiles to apply.")

    # Validate every tile payload upfront before mutating anything.
    prepared_groups: list[_PreparedGroup] = []
    seen_in_batch: set[str] = set()
    pattern = r"[A-Za-z0-9_.-]{1,64}"
    if owner_kind == "extension":
        pattern += r":[A-Za-z0-9_.-]{1,96}"

    for p_id_hint, p_title_hint, raw_tiles in grouped_pages:
        if p_id_hint is not None:
            normalize_page_id(p_id_hint)
        prepared_tiles: list[_PreparedTile] = []
        for raw in raw_tiles:
            cleaned_id = str(raw.get("surface_id") or raw.get("id") or "").strip()
            if owner_kind in ("model", "module") and ":" in cleaned_id:
                raise CanvasError("reserved_namespace", "Model/module surface IDs cannot use extension namespaces.")
            if not re.fullmatch(pattern, cleaned_id):
                raise CanvasError("invalid_surface_id", f"Invalid surface ID {cleaned_id!r}. Use a short ASCII slug.")
            if extension_binding is not None and extension_binding.extension_name != cleaned_id.split(":", 1)[0]:
                raise CanvasError("not_owner", f"Surface {cleaned_id!r} is outside the extension's namespace.")
            if cleaned_id in seen_in_batch:
                raise CanvasError("duplicate_surface_id", f"Duplicate surface ID {cleaned_id!r} in template.")
            seen_in_batch.add(cleaned_id)

            raw_size = str(raw.get("size") or "normal")
            if raw_size == "compact":
                tile_size: TileSize = "compact"
            elif raw_size == "normal":
                tile_size = "normal"
            elif raw_size == "wide":
                tile_size = "wide"
            else:
                raise CanvasError("invalid_size", f"Invalid tile size {raw_size!r}.")

            payload, button_actions = build_validated_a2ui_payload(
                cleaned_id,
                root=raw.get("root"),
                components=raw.get("components"),
                data_model=raw.get("data_model"),
                send_data_model=bool(raw.get("send_data_model", False)),
                catalog_id=str(raw.get("catalog_id") or BASIC_CATALOG_ID),
                title=raw.get("title"),
                scope_prefix=scope_prefix,
                handler_code=raw.get("handler_code"),
                tool_bindings=raw.get("tool_bindings"),
                recipe_binding=raw.get("recipe_binding"),
                trusted_template=bool(raw.get("trusted_template", False)),
            )
            check_payload_size(payload)
            resolved_binding = (
                extension_binding.model_copy(
                    update={
                        "button_actions": dict(button_actions),
                        "component_scope_prefix": scope_prefix or "",
                    }
                )
                if extension_binding is not None
                else None
            )
            prepared_tiles.append((cleaned_id, tile_size, payload, resolved_binding))
        prepared_groups.append((p_id_hint, p_title_hint, prepared_tiles))

    return prepared_groups


def _retire_replaced_tiles(
    nxt: ThreadSurfaceState, changed_surfaces: list[SurfaceRecord], owner_kind: OwnerKind,
    extension_binding: ExtensionBinding | None, target_page_id: str | None,
    is_multipage_apply: bool, ts: datetime,
) -> None:
    scope_page = (
        normalize_page_id(target_page_id)
        if (target_page_id and not is_multipage_apply)
        else None
    )
    retire_ids: list[str] = []
    for p in nxt.layout.pages:
        if scope_page is not None and p.id != scope_page:
            continue
        for iid in list(p.order):
            existing = nxt.surfaces.get(iid)
            if existing is None or existing.placement != "canvas":
                continue
            if (owner_kind in ("model", "module") and existing.owner_kind == owner_kind) or (
                owner_kind == "extension"
                and existing.owner_kind == "extension"
                and extension_binding is not None
                and existing.surface_id.split(":", 1)[0] == extension_binding.extension_name
            ):
                retire_ids.append(iid)
    retire_set = set(retire_ids)
    for iid in retire_ids:
        rec = nxt.surfaces[iid]
        rec.placement = "removed"
        rec.removed_at = ts
        rec.updated_at = ts
        if nxt.active_by_name.get(rec.surface_id) == iid:
            nxt.active_by_name.pop(rec.surface_id, None)
        changed_surfaces.append(rec.model_copy(deep=True))
    for p in nxt.layout.pages:
        p.order = [x for x in p.order if x not in retire_set]
    # For whole-canvas replace with a multi-page template, drop emptied non-extension pages
    # so old pages don't linger empty beside the new template's pages.
    if scope_page is None and is_multipage_apply:
        non_empty_pages = [p for p in nxt.layout.pages if p.order]
        nxt.layout.pages = non_empty_pages
    nxt.layout.sync_order()


def _allocate_template_pages(
    nxt: ThreadSurfaceState, prepared_groups: list[_PreparedGroup],
    mode: Literal["replace", "append", "new_page"], target_page_id: str | None,
    target_page_title: str | None,
) -> list[_PageGroup]:
    # Resolve target CanvasPage for each group
    resolved_group_pages: list[_PageGroup] = []
    for idx_g, (p_id_hint, p_title_hint, prepared_tiles) in enumerate(prepared_groups):
        if mode == "new_page":
            base_slug = p_id_hint or (p_title_hint or f"page-{len(nxt.layout.pages) + 1}")
            fresh_id = nxt._pick_unique_page_id(base_slug)
            fresh_title = (p_title_hint or "").strip()[:64] or default_page_title(
                p_id_hint or fresh_id
            )
            if len(nxt.layout.pages) >= MAX_CANVAS_PAGES:
                raise CanvasError(
                    "page_limit_reached",
                    f"Canvas already has {MAX_CANVAS_PAGES} pages.",
                    hint="Use `mode=\"replace\"` or remove an unused page first.",
                )
            page_obj = CanvasPage(id=fresh_id, title=fresh_title, order=[])
            nxt.layout.pages.append(page_obj)
        else:
            if not nxt.layout.pages:
                pid = normalize_page_id(p_id_hint) if p_id_hint else DEFAULT_PAGE_ID
                title = (p_title_hint or "").strip()[:64] or default_page_title(pid)
                page_obj = CanvasPage(id=pid, title=title, order=[])
                nxt.layout.pages.append(page_obj)
            else:
                effective_pid = p_id_hint if p_id_hint is not None else (
                    target_page_id if idx_g == 0 else None
                )
                effective_title = p_title_hint if p_title_hint is not None else (
                    target_page_title if idx_g == 0 else None
                )
                page_obj = nxt._ensure_page(effective_pid, page_title=effective_title)
        resolved_group_pages.append((page_obj, prepared_tiles))

    return resolved_group_pages


def _plan_template_tiles(
    nxt: ThreadSurfaceState, resolved_group_pages: list[_PageGroup],
    changed_surfaces: list[SurfaceRecord], owner_kind: OwnerKind,
    extension_binding: ExtensionBinding | None, on_conflict: Literal["replace", "suffix", "error"],
    ts: datetime,
) -> list[tuple[CanvasPage, str, TileSize, A2UIPayload, ExtensionBinding | None]]:
    reserved_names = set(nxt.active_by_name.keys())

    def _pick_suffixed_id(base_id: str) -> str:
        if ":" in base_id:
            prefix, local = base_id.split(":", 1)
            max_local = 96
            idx = 2
            while True:
                suffix = f"-{idx}"
                cand = f"{prefix}:{local[: max_local - len(suffix)]}{suffix}"
                if cand not in reserved_names:
                    return cand
                idx += 1
        max_len = 64
        idx = 2
        while True:
            suffix = f"-{idx}"
            cand = f"{base_id[: max_len - len(suffix)]}{suffix}"
            if cand not in reserved_names:
                return cand
            idx += 1

    # Resolve surface_id collisions across all planned tiles before checking tile budget.
    planned: list[tuple[CanvasPage, str, TileSize, A2UIPayload, ExtensionBinding | None]] = []
    for page_obj, prepared_tiles in resolved_group_pages:
        for cleaned_id, tile_size, payload, resolved_binding in prepared_tiles:
            final_id = cleaned_id
            existing_iid = nxt.active_by_name.get(cleaned_id)
            if existing_iid is not None:
                existing = nxt.surfaces[existing_iid]
                if on_conflict == "error":
                    raise CanvasError(
                        "already_exists",
                        f"Surface {cleaned_id!r} already exists ({existing.placement}, rev={existing.content_rev}).",
                        details={"instance_id": existing.instance_id, "placement": existing.placement},
                    )
                can_replace_existing = (
                    on_conflict == "replace"
                    and existing.placement == "canvas"
                    and existing.owner_kind == owner_kind
                    and (
                        owner_kind in ("model", "module")
                        or (
                            extension_binding is not None
                            and existing.surface_id.split(":", 1)[0] == extension_binding.extension_name
                        )
                    )
                )
                if can_replace_existing:
                    existing.placement = "removed"
                    existing.removed_at = ts
                    existing.updated_at = ts
                    nxt.active_by_name.pop(existing.surface_id, None)
                    reserved_names.discard(existing.surface_id)
                    for p in nxt.layout.pages:
                        if existing_iid in p.order:
                            p.order = [x for x in p.order if x != existing_iid]
                    changed_surfaces.append(existing.model_copy(deep=True))
                else:
                    final_id = _pick_suffixed_id(cleaned_id)
            elif cleaned_id in reserved_names:
                final_id = _pick_suffixed_id(cleaned_id)
            reserved_names.add(final_id)
            planned.append((page_obj, final_id, tile_size, payload, resolved_binding))

    nxt.layout.sync_order()
    if len(nxt.layout.order) + len(planned) > MAX_CANVAS_TILES:
        raise CanvasError(
            "tile_limit_reached",
            f"Applying {len(planned)} template tile(s) would exceed the {MAX_CANVAS_TILES}-tile Canvas limit "
            f"({len(nxt.layout.order)} currently active).",
            hint="Use `mode=\"replace\"` or remove unused Canvas tiles first.",
            details={"active_tile_count": len(nxt.layout.order), "max_tiles": MAX_CANVAS_TILES},
        )

    return planned
