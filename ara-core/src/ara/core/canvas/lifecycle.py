"""Surface lifecycle transitions: removal/undo, interactions, reload reconciliation,
turn checkpoints, turn-N fork reconstruction, and the bounded agent manifest.

Bound as methods on `ThreadSurfaceState`.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from ara.core.canvas.models import (
    DEFAULT_PAGE_ID,
    DEFAULT_PAGE_TITLE,
    MAX_CANVAS_TILES,
    MAX_TURN_CHECKPOINTS,
    UNDO_WINDOW_SECONDS,
    A2UIPayload,
    CanvasCommit,
    CanvasError,
    CanvasLayout,
    CanvasPage,
    CommitActor,
    SurfaceInteraction,
    SurfacePayload,
    SurfacePlacement,
    SurfaceRecord,
    TileSize,
    TurnSurfaceCheckpoint,
    UndoEntry,
)
from ara.core.canvas.payloads import manifest_token

if TYPE_CHECKING:
    from ara.core.canvas.state import ThreadSurfaceState


def remove_surface(
    state: ThreadSurfaceState,
    *,
    surface_ref: str,
    actor: CommitActor,
    extension_name: str | None = None,
    now: datetime | None = None,
    now_epoch: float | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord | None, str | None]:
    """Permanently retire an inline or Canvas surface (idempotent if already gone).

    Returns `(next_state, commit_or_none, record_or_none, undo_token_or_none)`.
    """
    iid = state.resolve_instance_id(surface_ref)
    if iid is None or iid not in state.surfaces:
        return state, None, None, None
    cur = state.surfaces[iid]
    if cur.placement == "removed":
        return state, None, cur, None

    if actor == "model" and cur.owner_kind != "model":
        raise CanvasError(
            "not_owner",
            f"Surface {cur.surface_id!r} is owned by an extension and cannot be removed by the model.",
        )
    if actor == "extension" and (
        cur.owner_kind != "extension"
        or (extension_name is not None and cur.surface_id.split(":", 1)[0] != extension_name)
    ):
        raise CanvasError("not_owner", f"Extension {extension_name!r} does not own {cur.surface_id!r}.")
    if actor == "user" and cur.placement == "inline":
        raise CanvasError(
            "inline_cannot_dismiss",
            "Inline conversation cards remain in chat history; only Canvas tiles can be dismissed.",
        )

    nxt = state.model_copy(deep=True)
    nxt._prune_expired_undos(now_epoch)
    rec = nxt.surfaces[iid]
    ts = now or datetime.now(UTC)
    was_canvas = rec.placement == "canvas"
    prev_page = nxt.layout.page_for_tile(iid)
    prev_page_id = prev_page.id if prev_page is not None else rec.page_id
    prev_index = (
        prev_page.order.index(iid)
        if prev_page is not None and iid in prev_page.order
        else (nxt.layout.order.index(iid) if iid in nxt.layout.order else len(nxt.layout.order))
    )
    prev_size = rec.size

    rec.placement = "removed"
    rec.removed_at = ts
    rec.updated_at = ts
    if nxt.active_by_name.get(rec.surface_id) == iid:
        nxt.active_by_name.pop(rec.surface_id, None)
    if was_canvas:
        for p in nxt.layout.pages:
            if iid in p.order:
                p.order = [x for x in p.order if x != iid]
        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1

    undo_token: str | None = None
    if actor == "user" and was_canvas:
        undo_token = f"undo_{uuid4().hex[:12]}"
        epoch = time.time() if now_epoch is None else now_epoch
        nxt.undo_entries[undo_token] = UndoEntry(
            token=undo_token,
            instance_id=iid,
            previous_index=prev_index,
            previous_size=prev_size,
            previous_page_id=prev_page_id,
            expires_at_epoch=epoch + UNDO_WINDOW_SECONDS,
        )

    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="remove",
        actor=actor,
        reveal_hint="none",
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, rec, undo_token


def restore_surface(
    state: ThreadSurfaceState,
    *,
    instance_id: str,
    undo_token: str,
    now: datetime | None = None,
    now_epoch: float | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord]:
    """Restore a user-dismissed Canvas tile within the short undo window (always to Canvas)."""
    epoch = time.time() if now_epoch is None else now_epoch
    entry = state.undo_entries.get(undo_token)
    if entry is None or entry.instance_id != instance_id or entry.expires_at_epoch <= epoch:
        raise CanvasError("undo_expired", "Undo window expired or token is invalid.")
    cur = state.surfaces.get(instance_id)
    if cur is None or cur.placement != "removed":
        raise CanvasError("not_found", f"Surface {instance_id!r} cannot be restored.")
    if len(state.layout.order) >= MAX_CANVAS_TILES:
        raise CanvasError(
            "tile_limit_reached",
            f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
        )

    nxt = state.model_copy(deep=True)
    nxt.undo_entries.pop(undo_token, None)
    nxt._prune_expired_undos(epoch)
    rec = nxt.surfaces[instance_id]
    ts = now or datetime.now(UTC)
    rec.placement = "canvas"
    rec.size = entry.previous_size
    rec.removed_at = None
    rec.updated_at = ts
    if rec.surface_id in nxt.active_by_name and nxt.active_by_name[rec.surface_id] != instance_id:
        raise CanvasError(
            "name_occupied",
            f"Cannot restore {rec.surface_id!r}: a newer surface already uses that name.",
        )
    nxt.active_by_name[rec.surface_id] = instance_id
    restore_page = nxt.layout.get_page(entry.previous_page_id) or nxt.layout.default_page()
    rec.page_id = restore_page.id
    insert_at = min(entry.previous_index, len(restore_page.order))
    restore_page.order.insert(insert_at, instance_id)
    nxt.layout.sync_order()
    nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="restore",
        actor="user",
        reveal_hint="user",
        reveal_page_id=restore_page.id,
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, rec


def record_interaction(
    state: ThreadSurfaceState,
    *,
    instance_id: str,
    action_id: str,
    label: str = "",
    status: Literal["pending", "sent", "queued", "completed", "failed", "expired"] = "sent",
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
    """Attach user interaction status outside frozen surface payload (never bumps `content_rev`)."""
    cur = state.surfaces.get(instance_id)
    if cur is None or cur.placement == "removed":
        return state, None
    nxt = state.model_copy(deep=True)
    rec = nxt.surfaces[instance_id]
    ts = now or datetime.now(UTC)
    rec.last_interaction = SurfaceInteraction(
        action_id=action_id,
        label=label,
        status=status,
        at=ts,
    )
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="interaction",
        actor="user",
        reveal_hint="none",
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit


def reconcile_reload(
    state: ThreadSurfaceState,
    *,
    active_ext_uids: set[str],
    new_generation_id: int,
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
    """Re-stamp live reused extension surfaces and mark retired ones stale."""
    nxt = state.model_copy(deep=True)
    ts = now or datetime.now(UTC)
    changed_surfaces: list[SurfaceRecord] = []
    changed_any = False
    for rec in nxt.surfaces.values():
        if rec.placement == "removed" or rec.owner_kind != "extension":
            continue
        binding = rec.extension_binding
        if rec.stale:
            continue
        if binding is not None and binding.ext_instance_uid in active_ext_uids:
            if binding.generation_id != new_generation_id:
                binding.generation_id = new_generation_id
                changed_any = True
        else:
            rec.stale = True
            rec.updated_at = ts
            changed_surfaces.append(rec.model_copy(deep=True))
            changed_any = True
    if not changed_any:
        return state, None
    if not changed_surfaces:
        return nxt, None
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="stale",
        actor="system",
        reveal_hint="none",
        surfaces=changed_surfaces,
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit


def mark_foreign_extensions_stale(state: ThreadSurfaceState, current_runtime_id: str) -> ThreadSurfaceState:
    """Mark persisted extension surfaces from another runtime boot as stale on load."""
    nxt = state.model_copy(deep=True)
    for rec in nxt.surfaces.values():
        if (
            rec.owner_kind == "extension"
            and rec.placement != "removed"
            and (rec.extension_binding is None or rec.extension_binding.runtime_id != current_runtime_id)
        ):
            rec.stale = True
    nxt.undo_entries.clear()
    return nxt


def record_turn_checkpoint(state: ThreadSurfaceState, turn_index: int) -> ThreadSurfaceState:
    """Record a compact checkpoint of active surface placements & content revisions at turn end."""
    nxt = state.model_copy(deep=True)
    snap_states: dict[str, tuple[SurfacePlacement, TileSize, int]] = {}
    for iid, rec in list(nxt.surfaces.items()):
        if rec.placement == "removed" and rec.anchor is None:
            continue
        snap_states[iid] = (rec.placement, rec.size, rec.content_rev)
        bucket = nxt.revision_archive.setdefault(iid, {})
        bucket[str(rec.content_rev)] = rec.payload.model_copy(deep=True)
    cp = TurnSurfaceCheckpoint(
        turn_index=turn_index,
        layout=nxt.layout.model_copy(deep=True),
        surface_states=snap_states,
    )
    # Replace existing checkpoint for same turn_index if re-saved
    nxt.turn_checkpoints = [c for c in nxt.turn_checkpoints if c.turn_index != turn_index]
    nxt.turn_checkpoints.append(cp)
    nxt.turn_checkpoints.sort(key=lambda c: c.turn_index)
    if len(nxt.turn_checkpoints) > MAX_TURN_CHECKPOINTS:
        nxt.turn_checkpoints = nxt.turn_checkpoints[-MAX_TURN_CHECKPOINTS:]
        nxt.checkpoint_floor_turn = nxt.turn_checkpoints[0].turn_index
    nxt._prune_archive()
    return nxt


def clear_turn_checkpoints(state: ThreadSurfaceState, *, rebase_turn_index: int | None = None) -> ThreadSurfaceState:
    """Reset turn checkpoints after compaction so post-compaction turn indices stay aligned."""
    nxt = state.model_copy(deep=True)
    nxt.turn_checkpoints.clear()
    nxt.checkpoint_floor_turn = rebase_turn_index
    if rebase_turn_index is not None:
        nxt = nxt.record_turn_checkpoint(rebase_turn_index)
    else:
        nxt._prune_archive()
    return nxt


def fork_for_thread(
    state: ThreadSurfaceState,
    new_thread_id: str,
    *,
    turn_index: int | None = None,
) -> ThreadSurfaceState:
    """Create an independent copy of surface state for a whole-thread or turn-N fork."""
    if turn_index is None:
        forked = state.model_copy(deep=True)
        forked.thread_id = new_thread_id
        forked.op_ids.clear()
        forked.undo_entries.clear()
        for rec in forked.surfaces.values():
            if rec.owner_kind == "extension":
                rec.stale = True
                rec.extension_binding = None
        return forked

    matching = [cp for cp in state.turn_checkpoints if cp.turn_index <= turn_index]
    if not matching:
        if state.checkpoint_floor_turn is None or not state.turn_checkpoints:
            return type(state)(thread_id=new_thread_id)
        matching = state.turn_checkpoints[:1]
    cp = matching[-1]

    reconstructed_surfaces: dict[str, SurfaceRecord] = {}
    active_by_name: dict[str, str] = {}
    new_archive: dict[str, dict[str, SurfacePayload]] = {}
    latest_states: dict[str, tuple[SurfacePlacement, TileSize, int]] = {}
    for checkpoint in matching:
        latest_states.update(checkpoint.surface_states)
        for iid, (_, _, rev) in checkpoint.surface_states.items():
            orig = state.surfaces.get(iid)
            if orig is None:
                continue
            bucket = new_archive.setdefault(iid, {})
            if str(rev) in bucket:
                continue
            payload = state.revision_archive.get(iid, {}).get(str(rev))
            if payload is None and orig.content_rev == rev:
                payload = orig.payload
            if payload is not None:
                bucket[str(rev)] = payload.model_copy(deep=True)

    for iid, (placement, size, rev) in latest_states.items():
        orig = state.surfaces.get(iid)
        payload = new_archive.get(iid, {}).get(str(rev))
        if orig is None or payload is None:
            continue
        rec = orig.model_copy(deep=True)
        rec.placement = placement if iid in cp.surface_states else "removed"
        rec.size = size
        rec.content_rev = rev
        rec.payload = payload.model_copy(deep=True)
        rec.last_interaction = None
        if rec.placement != "removed":
            rec.removed_at = None
            active_by_name[rec.surface_id] = iid
        if rec.owner_kind == "extension":
            rec.stale = True
            rec.extension_binding = None
        reconstructed_surfaces[iid] = rec

    reconstructed_pages: list[CanvasPage] = []
    placed_ids: set[str] = set()
    for cp_page in cp.layout.pages:
        valid_page_order = [
            iid
            for iid in cp_page.order
            if iid in reconstructed_surfaces and reconstructed_surfaces[iid].placement == "canvas"
        ]
        for iid in valid_page_order:
            reconstructed_surfaces[iid].page_id = cp_page.id
            placed_ids.add(iid)
        reconstructed_pages.append(
            CanvasPage(id=cp_page.id, title=cp_page.title, order=valid_page_order)
        )
    if not reconstructed_pages:
        reconstructed_pages = [CanvasPage()]
    for iid in cp.layout.order:
        if (
            iid not in placed_ids
            and iid in reconstructed_surfaces
            and reconstructed_surfaces[iid].placement == "canvas"
        ):
            reconstructed_surfaces[iid].page_id = reconstructed_pages[0].id
            reconstructed_pages[0].order.append(iid)
            placed_ids.add(iid)
    valid_order = [iid for p in reconstructed_pages for iid in p.order]
    return type(state)(
        thread_id=new_thread_id,
        canvas_rev=state.canvas_rev,
        surfaces=reconstructed_surfaces,
        active_by_name=active_by_name,
        layout=CanvasLayout(
            order=valid_order,
            pages=reconstructed_pages,
            layout_rev=cp.layout.layout_rev,
            user_arranged=cp.layout.user_arranged,
        ),
        turn_checkpoints=[c.model_copy(deep=True) for c in matching],
        checkpoint_floor_turn=state.checkpoint_floor_turn,
        revision_archive=new_archive,
        recipes={k: v.model_copy(deep=True) for k, v in state.recipes.items()},
    )


def format_agent_manifest(state: ThreadSurfaceState) -> str:
    """Render bounded 1-line-per-tile manifest for dynamic model instructions."""
    canvas_tiles = state.active_canvas_records()
    inline_cards = state.active_inline_records()[-5:]
    has_custom_pages = len(state.layout.pages) > 1 or (
        len(state.layout.pages) == 1
        and (state.layout.pages[0].id != DEFAULT_PAGE_ID or state.layout.pages[0].title != DEFAULT_PAGE_TITLE)
    )
    if not canvas_tiles and not inline_cards and not has_custom_pages and not state.recipes:
        return ""

    lines: list[str] = []
    if canvas_tiles or has_custom_pages:
        owner_tag = "user_positioned" if state.layout.user_arranged else "agent"
        pages_bit = ""
        if has_custom_pages:
            p_list = ", ".join(
                f"{manifest_token(p.id, 48)}:{manifest_token(p.title, 40)!r}({len(p.order)})"
                for p in state.layout.pages
            )
            pages_bit = f" pages=[{p_list}]"
        lines.append(
            f"[Canvas layout_rev={state.layout.layout_rev} arrangement={owner_tag} count={len(canvas_tiles)}/{MAX_CANVAS_TILES}{pages_bit}]"
        )
        for idx, rec in enumerate(canvas_tiles[:MAX_CANVAS_TILES]):
            title = manifest_token(rec.payload.title or rec.surface_id, 80)
            flags: list[str] = [
                f"{rec.owner_kind}:readonly" if rec.owner_kind in ("extension", "module") else "model",
                f"rev={rec.content_rev}",
                f"size={rec.size}",
            ]
            if has_custom_pages:
                flags.append(f"page={manifest_token(rec.page_id, 48)}")
            if rec.stale:
                flags.append("stale")
            if isinstance(rec.payload, A2UIPayload) and rec.payload.handler_code:
                flags.append("handlers")
            if isinstance(rec.payload, A2UIPayload) and rec.payload.tool_bindings:
                bound = ",".join(
                    manifest_token(b.tool, 32)
                    for b in list(rec.payload.tool_bindings.values())[:4]
                )
                flags.append(f"tools=[{bound}]")
            if isinstance(rec.payload, A2UIPayload) and rec.payload.recipe_binding is not None:
                flags.append(f"recipe={manifest_token(rec.payload.recipe_binding.recipe, 32)}")
            comp_summary = ""
            if isinstance(rec.payload, A2UIPayload) and rec.payload.components:
                preview = [
                    f"{manifest_token(c.get('id', '?'), 32)}:{manifest_token(c.get('component', '?'), 32)}"
                    for c in rec.payload.components[:8]
                ]
                if len(rec.payload.components) > 8:
                    preview.append(f"+{len(rec.payload.components) - 8}")
                dm_keys = (
                    f" dataModel={[manifest_token(key, 32) for key in list(rec.payload.data_model)[:6]]}"
                    if rec.payload.data_model
                    else ""
                )
                comp_summary = f" [{', '.join(preview)}]{dm_keys}"
            lines.append(
                f"- canvas[{idx}] id={manifest_token(rec.surface_id, 161)} ({', '.join(flags)}) {title!r}{comp_summary}"
            )

    if inline_cards:
        lines.append("[Recent inline cards (frozen; call promote_surface to edit on Canvas)]")
        for rec in inline_cards:
            title = manifest_token(rec.payload.title or rec.surface_id, 80)
            owner = "extension:readonly" if rec.owner_kind == "extension" else "model"
            lines.append(f"- inline id={manifest_token(rec.surface_id, 161)} ({owner}) {title!r}")

    if state.recipes:
        recipe_names = ", ".join(manifest_token(name, 40) for name in sorted(state.recipes)[:12])
        lines.append(f"[Canvas query recipes: {recipe_names}]")

    lines.append("Call read_canvas(surface_id) for full component details.")
    return "\n".join(lines)
