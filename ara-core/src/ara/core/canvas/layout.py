"""Canvas placement & multi-page layout transitions (promote, arrange, page CRUD, tile moves, reset).

Bound as methods on `ThreadSurfaceState`; each returns a cloned state plus `CanvasCommit`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ara.core.canvas.models import (
    MAX_CANVAS_PAGES,
    MAX_CANVAS_TILES,
    CanvasCommit,
    CanvasError,
    CanvasPage,
    CommitActor,
    RevealHint,
    SurfaceRecord,
    TileSize,
    normalize_page_id,
)
from ara.core.canvas.payloads import insert_into_order

if TYPE_CHECKING:
    from ara.core.canvas.state import ThreadSurfaceState


def promote_surface(
    state: ThreadSurfaceState,
    *,
    surface_ref: str,
    actor: CommitActor,
    extension_name: str | None = None,
    size: TileSize | None = None,
    page_id: str | None = None,
    page_title: str | None = None,
    after_id: str | None = None,
    before_id: str | None = None,
    reveal_hint: RevealHint | None = None,
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord, bool]:
    """Atomically promote an inline surface to Canvas (one-way).

    Returns `(next_state, commit_or_none, record, already_on_canvas)`.
    """
    iid = state.resolve_instance_id(surface_ref)
    if iid is None or iid not in state.surfaces:
        raise CanvasError(
            "not_found",
            f"Surface {surface_ref!r} not found.",
            hint="Call `read_canvas()` to see active surfaces.",
        )
    cur = state.surfaces[iid]
    if cur.placement == "removed":
        raise CanvasError(
            "not_found",
            f"Surface {cur.surface_id!r} was already removed and cannot be promoted.",
        )
    if actor == "model" and cur.owner_kind != "model":
        raise CanvasError(
            "not_owner",
            f"Surface {cur.surface_id!r} is owned by an extension and cannot be promoted by the model.",
        )
    if actor == "extension" and (
        cur.owner_kind != "extension"
        or (extension_name is not None and cur.surface_id.split(":", 1)[0] != extension_name)
    ):
        raise CanvasError("not_owner", f"Extension {extension_name!r} does not own {cur.surface_id!r}.")

    if cur.placement == "canvas":
        return state, None, cur, True

    if len(state.layout.order) >= MAX_CANVAS_TILES:
        raise CanvasError(
            "tile_limit_reached",
            f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
            hint="Remove an unused Canvas tile before promoting another.",
        )

    nxt = state.model_copy(deep=True)
    target_page = nxt._ensure_page(page_id, page_title=page_title)
    rec = nxt.surfaces[iid]
    ts = now or datetime.now(UTC)
    rec.placement = "canvas"
    rec.page_id = target_page.id
    if size is not None:
        rec.size = size
    rec.updated_at = ts
    target_page.order = insert_into_order(
        target_page.order,
        iid,
        after_id=after_id,
        before_id=before_id,
        active_by_name=nxt.active_by_name,
    )
    nxt.layout.sync_order()
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    hint: RevealHint = reveal_hint if reveal_hint is not None else ("user" if actor == "user" else "auto")
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="promote",
        actor=actor,
        reveal_hint=hint,
        reveal_page_id=target_page.id,
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, rec, False


def arrange_canvas(
    state: ThreadSurfaceState,
    *,
    actor: CommitActor,
    expected_layout_rev: int | None = None,
    order: Sequence[str] | None = None,
    sizes: dict[str, TileSize] | None = None,
    page_id: str | None = None,
    move_tiles: dict[str, str] | None = None,
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
    """Reorder, resize, and/or move active Canvas tiles across pages atomically."""
    if order is None and sizes is None and not move_tiles:
        raise CanvasError("invalid_layout", "Specify a tile order, sizes, or move_tiles.")
    if expected_layout_rev is not None and state.layout.layout_rev != expected_layout_rev:
        raise CanvasError(
            "stale_revision",
            f"Canvas layout_rev is {state.layout.layout_rev}, expected {expected_layout_rev}.",
            hint="Retry with the latest `layout_rev` from `read_canvas()`.",
            details={"current_layout_rev": state.layout.layout_rev},
        )
    if actor == "model" and state.layout.user_arranged:
        raise CanvasError(
            "user_positioned",
            "The user manually arranged Canvas tiles; agent rearrangement is paused.",
            hint="Leave tile order as-is or update tile content in place. User can reset layout if desired.",
            details={"current_layout_rev": state.layout.layout_rev},
        )

    active_set = set(state.layout.order)
    nxt = state.model_copy(deep=True)
    ts = now or datetime.now(UTC)
    changed_surfaces_map: dict[str, SurfaceRecord] = {}
    reveal_page: str | None = None

    if move_tiles:
        for ref, raw_target_pid in move_tiles.items():
            iid = state.resolve_instance_id(ref)
            if iid is None or iid not in active_set:
                raise CanvasError("not_found", f"Tile {ref!r} is not an active Canvas tile.")
            rec = nxt.surfaces[iid]
            if actor == "model" and rec.owner_kind != "model":
                raise CanvasError(
                    "not_owner",
                    f"Tile {rec.surface_id!r} is owned by an extension and cannot be moved by the model.",
                )
            target_page = nxt._ensure_page(raw_target_pid)
            if rec.page_id != target_page.id:
                for p in nxt.layout.pages:
                    if iid in p.order:
                        p.order = [x for x in p.order if x != iid]
                target_page.order.append(iid)
                rec.page_id = target_page.id
                rec.updated_at = ts
                changed_surfaces_map[iid] = rec.model_copy(deep=True)
                reveal_page = target_page.id
        nxt.layout.sync_order()

    if order is not None:
        _apply_canvas_order(nxt, order, page_id, active_set)

    if sizes:
        for ref, new_size in sizes.items():
            iid = state.resolve_instance_id(ref)
            if iid is None or iid not in active_set:
                raise CanvasError(
                    "not_found",
                    f"Tile {ref!r} is not an active Canvas tile.",
                )
            rec = nxt.surfaces[iid]
            if actor == "model" and rec.owner_kind != "model":
                raise CanvasError(
                    "not_owner",
                    f"Tile {rec.surface_id!r} is owned by an extension and cannot be resized by the model.",
                )
            if rec.size != new_size:
                rec.size = new_size
                rec.updated_at = ts
                changed_surfaces_map[iid] = rec.model_copy(deep=True)

    changed_surfaces = list(changed_surfaces_map.values())
    pages_changed = [(p.id, p.title, p.order) for p in nxt.layout.pages] != [
        (p.id, p.title, p.order) for p in state.layout.pages
    ]
    if nxt.layout.order == state.layout.order and not pages_changed and not changed_surfaces:
        return state, None
    if actor == "user":
        nxt.layout.user_arranged = True
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="arrange",
        actor=actor,
        reveal_hint="none",
        reveal_page_id=reveal_page,
        surfaces=changed_surfaces or None,
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit


def _apply_canvas_order(
    nxt: ThreadSurfaceState, order: Sequence[str], page_id: str | None, active_set: set[str],
) -> None:
    resolved_prefix: list[str] = []
    seen: set[str] = set()
    for ref in order:
        iid = nxt.resolve_instance_id(ref)
        if iid is None or iid not in active_set:
            raise CanvasError(
                "not_found",
                f"Tile {ref!r} is not an active Canvas tile.",
                hint="Pass active Canvas tile surface_ids or instance_ids.",
            )
        if iid not in seen:
            seen.add(iid)
            resolved_prefix.append(iid)
    if page_id is not None:
        norm_pid = normalize_page_id(page_id)
        target_page = nxt.layout.get_page(norm_pid)
        if target_page is None:
            raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")
        page_set = set(target_page.order)
        page_prefix = [iid for iid in resolved_prefix if iid in page_set]
        remainder = [iid for iid in target_page.order if iid not in set(page_prefix)]
        target_page.order = page_prefix + remainder
    elif len(nxt.layout.pages) == 1:
        only_page = nxt.layout.pages[0]
        remainder = [iid for iid in only_page.order if iid not in seen]
        only_page.order = resolved_prefix + remainder
    else:
        # Reorder within each page while preserving page membership.
        by_page: dict[str, list[str]] = {}
        for iid in resolved_prefix:
            pid = nxt.surfaces[iid].page_id
            by_page.setdefault(pid, []).append(iid)
        for p in nxt.layout.pages:
            prefix = by_page.get(p.id)
            if prefix:
                p_set = set(p.order)
                clean_prefix = [iid for iid in prefix if iid in p_set]
                rem = [iid for iid in p.order if iid not in set(clean_prefix)]
                p.order = clean_prefix + rem
    nxt.layout.sync_order()


def create_page(
    state: ThreadSurfaceState,
    *,
    title: str,
    actor: CommitActor,
    page_id: str | None = None,
    after_page_id: str | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit, CanvasPage]:
    """Create a new Canvas page."""
    clean_title = title.strip()[:64]
    if not clean_title:
        raise CanvasError("invalid_page_title", "Page title cannot be empty.")
    if len(state.layout.pages) >= MAX_CANVAS_PAGES:
        raise CanvasError(
            "page_limit_reached",
            f"Canvas already has {MAX_CANVAS_PAGES} pages.",
            hint="Remove an unused page before creating another.",
        )
    nxt = state.model_copy(deep=True)
    if page_id is not None and page_id.strip():
        norm_pid = normalize_page_id(page_id)
        if nxt.layout.get_page(norm_pid) is not None:
            raise CanvasError("already_exists", f"Canvas page {norm_pid!r} already exists.")
    else:
        norm_pid = nxt._pick_unique_page_id(clean_title)

    page = CanvasPage(id=norm_pid, title=clean_title, order=[])
    if after_page_id:
        norm_after = normalize_page_id(after_page_id)
        idx = next((i for i, p in enumerate(nxt.layout.pages) if p.id == norm_after), -1)
        if idx >= 0:
            nxt.layout.pages.insert(idx + 1, page)
        else:
            nxt.layout.pages.append(page)
    else:
        nxt.layout.pages.append(page)
    nxt.layout.sync_order()
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="pages",
        actor=actor,
        reveal_hint="user" if actor == "user" else "auto",
        reveal_page_id=page.id,
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, page.model_copy(deep=True)


def rename_page(
    state: ThreadSurfaceState,
    *,
    page_id: str,
    title: str,
    actor: CommitActor,
) -> tuple[ThreadSurfaceState, CanvasCommit | None, CanvasPage]:
    """Rename an existing Canvas page."""
    norm_pid = normalize_page_id(page_id)
    clean_title = title.strip()[:64]
    if not clean_title:
        raise CanvasError("invalid_page_title", "Page title cannot be empty.")
    cur = state.layout.get_page(norm_pid)
    if cur is None:
        raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")
    if cur.title == clean_title:
        return state, None, cur.model_copy(deep=True)
    nxt = state.model_copy(deep=True)
    page = nxt.layout.get_page(norm_pid)
    assert page is not None
    page.title = clean_title
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="pages",
        actor=actor,
        reveal_hint="none",
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, page.model_copy(deep=True)


def reorder_pages(
    state: ThreadSurfaceState,
    *,
    page_order: Sequence[str],
    actor: CommitActor,
    expected_layout_rev: int | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
    """Reorder Canvas pages atomically."""
    if expected_layout_rev is not None and state.layout.layout_rev != expected_layout_rev:
        raise CanvasError(
            "stale_revision",
            f"Canvas layout_rev is {state.layout.layout_rev}, expected {expected_layout_rev}.",
            details={"current_layout_rev": state.layout.layout_rev},
        )
    if actor == "model" and state.layout.user_arranged:
        raise CanvasError(
            "user_positioned",
            "The user manually arranged Canvas pages; agent rearrangement is paused.",
        )
    nxt = state.model_copy(deep=True)
    by_id = {p.id: p for p in nxt.layout.pages}
    reordered: list[CanvasPage] = []
    seen: set[str] = set()
    for raw in page_order:
        norm = normalize_page_id(raw)
        if norm not in by_id:
            raise CanvasError("not_found", f"Canvas page {norm!r} not found.")
        if norm not in seen:
            seen.add(norm)
            reordered.append(by_id[norm])
    for p in nxt.layout.pages:
        if p.id not in seen:
            reordered.append(p)
    if [p.id for p in reordered] == [p.id for p in state.layout.pages]:
        return state, None
    nxt.layout.pages = reordered
    nxt.layout.sync_order()
    if actor == "user":
        nxt.layout.user_arranged = True
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="pages",
        actor=actor,
        reveal_hint="none",
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit


def remove_page(
    state: ThreadSurfaceState,
    *,
    page_id: str,
    actor: CommitActor,
    move_tiles_to: str | None = None,
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit]:
    """Remove a Canvas page (never the last page).

    If `move_tiles_to` is specified, active tiles on the page migrate there.
    Otherwise, model-owned tiles are retired; extension-owned tiles migrate
    to the first remaining page for `user` actors (or raise `not_owner` for `model`).
    """
    norm_pid = normalize_page_id(page_id)
    if len(state.layout.pages) <= 1:
        raise CanvasError(
            "cannot_remove_last_page",
            "Cannot remove the only remaining Canvas page.",
        )
    target_cur = state.layout.get_page(norm_pid)
    if target_cur is None:
        raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")

    migrate_pid: str | None = None
    if move_tiles_to is not None and move_tiles_to.strip():
        migrate_pid = normalize_page_id(move_tiles_to)
        if migrate_pid == norm_pid:
            raise CanvasError("invalid_page_id", "`move_tiles_to` must be a different page.")
        if state.layout.get_page(migrate_pid) is None:
            raise CanvasError("not_found", f"Destination page {migrate_pid!r} not found.")

    nxt = state.model_copy(deep=True)
    ts = now or datetime.now(UTC)
    page_obj = nxt.layout.get_page(norm_pid)
    assert page_obj is not None
    remaining = [p for p in nxt.layout.pages if p.id != norm_pid]
    fallback_page = (
        nxt.layout.get_page(migrate_pid) if migrate_pid is not None else remaining[0]
    )
    assert fallback_page is not None

    changed_surfaces: list[SurfaceRecord] = []
    for iid in list(page_obj.order):
        rec = nxt.surfaces.get(iid)
        if rec is None or rec.placement != "canvas":
            continue
        if migrate_pid is not None:
            if actor == "model" and rec.owner_kind != "model":
                raise CanvasError(
                    "not_owner",
                    f"Page {norm_pid!r} contains extension-owned tile {rec.surface_id!r}.",
                )
            rec.page_id = fallback_page.id
            rec.updated_at = ts
            fallback_page.order.append(iid)
            changed_surfaces.append(rec.model_copy(deep=True))
        elif rec.owner_kind == "extension":
            if actor == "model":
                raise CanvasError(
                    "not_owner",
                    f"Page {norm_pid!r} contains extension-owned tile {rec.surface_id!r} and cannot be removed by the model.",
                )
            rec.page_id = fallback_page.id
            rec.updated_at = ts
            fallback_page.order.append(iid)
            changed_surfaces.append(rec.model_copy(deep=True))
        else:
            rec.placement = "removed"
            rec.removed_at = ts
            rec.updated_at = ts
            if nxt.active_by_name.get(rec.surface_id) == iid:
                nxt.active_by_name.pop(rec.surface_id, None)
            changed_surfaces.append(rec.model_copy(deep=True))

    nxt.layout.pages = remaining
    nxt.layout.sync_order()
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="pages",
        actor=actor,
        reveal_hint="none",
        reveal_page_id=fallback_page.id,
        surfaces=changed_surfaces or None,
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit


def move_tile_to_page(
    state: ThreadSurfaceState,
    *,
    surface_ref: str,
    target_page_id: str,
    target_page_title: str | None = None,
    actor: CommitActor,
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord]:
    """Move an active Canvas tile onto another page (auto-creating if `target_page_title` given)."""
    iid = state.resolve_instance_id(surface_ref)
    if iid is None or iid not in state.surfaces:
        raise CanvasError("not_found", f"Surface {surface_ref!r} not found.")
    cur = state.surfaces[iid]
    if cur.placement != "canvas":
        raise CanvasError("not_on_canvas", f"Surface {cur.surface_id!r} is not an active Canvas tile.")
    if actor == "model" and cur.owner_kind != "model":
        raise CanvasError(
            "not_owner",
            f"Tile {cur.surface_id!r} is owned by an extension and cannot be moved by the model.",
        )
    norm_pid = normalize_page_id(target_page_id)
    if state.layout.get_page(norm_pid) is None and not target_page_title:
        raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")
    if cur.page_id == norm_pid and state.layout.get_page(norm_pid) is not None:
        return state, None, cur.model_copy(deep=True)

    nxt = state.model_copy(deep=True)
    target_page = nxt._ensure_page(norm_pid, page_title=target_page_title)
    rec = nxt.surfaces[iid]
    ts = now or datetime.now(UTC)
    for p in nxt.layout.pages:
        if iid in p.order:
            p.order = [x for x in p.order if x != iid]
    target_page.order.append(iid)
    rec.page_id = target_page.id
    rec.updated_at = ts
    nxt.layout.sync_order()
    if actor == "user":
        nxt.layout.user_arranged = True
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="pages",
        actor=actor,
        reveal_hint="none",
        reveal_page_id=target_page.id,
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, rec.model_copy(deep=True)


def reset_layout(state: ThreadSurfaceState, *, actor: CommitActor = "user") -> tuple[ThreadSurfaceState, CanvasCommit]:
    """Clear `user_arranged` so the agent may rearrange Canvas tiles again."""
    nxt = state.model_copy(deep=True)
    nxt.layout.user_arranged = False
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="reset_layout",
        actor=actor,
        reveal_hint="none",
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit
