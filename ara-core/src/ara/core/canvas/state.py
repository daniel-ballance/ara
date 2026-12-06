"""`ThreadSurfaceState`: authoritative per-thread surface & Canvas state.

Holds the Pydantic state plus small lookup/bookkeeping helpers; every transition is a
pure module function (`surfaces`, `layout`, `templates_apply`, `lifecycle`) bound here
as a method so `state.render_surface(...)` and `surfaces.render_surface(state, ...)` are
the same callable.
"""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from ara.core.canvas.layout import (
    arrange_canvas,
    create_page,
    move_tile_to_page,
    promote_surface,
    remove_page,
    rename_page,
    reorder_pages,
    reset_layout,
)
from ara.core.canvas.lifecycle import (
    clear_turn_checkpoints,
    fork_for_thread,
    format_agent_manifest,
    mark_foreign_extensions_stale,
    reconcile_reload,
    record_interaction,
    record_turn_checkpoint,
    remove_surface,
    restore_surface,
)
from ara.core.canvas.models import (
    DEFAULT_PAGE_ID,
    DEFAULT_PAGE_TITLE,
    MAX_CANVAS_PAGES,
    MAX_OP_IDS,
    CanvasError,
    CanvasLayout,
    CanvasPage,
    SurfacePayload,
    SurfaceRecord,
    TurnSurfaceCheckpoint,
    UndoEntry,
    layout_to_wire,
    surface_to_wire,
    default_page_title,
    normalize_page_id,
    slugify_page_title,
)
from ara.core.canvas.surfaces import patch_surface_data, render_surface, update_surface
from ara.core.canvas.templates_apply import apply_template
from ara.core.recipes.spec import QueryRecipe, normalize_recipe_name


class ThreadSurfaceState(BaseModel):
    """Authoritative per-thread state for all inline and Canvas surfaces."""

    schema_version: Literal[1] = 1
    thread_id: str
    canvas_rev: int = 0
    surfaces: dict[str, SurfaceRecord] = Field(default_factory=dict)
    active_by_name: dict[str, str] = Field(default_factory=dict)
    layout: CanvasLayout = Field(default_factory=CanvasLayout)
    turn_checkpoints: list[TurnSurfaceCheckpoint] = Field(default_factory=list)
    checkpoint_floor_turn: int | None = None
    # instance_id -> {str(content_rev): SurfacePayload} for turn-N fork reconstruction
    revision_archive: dict[str, dict[str, SurfacePayload]] = Field(default_factory=dict)
    # Bounded op_id -> instance_id cache for idempotent render retries
    op_ids: dict[str, str] = Field(default_factory=dict)
    # Short-lived undo tokens for user-dismissed Canvas tiles
    undo_entries: dict[str, UndoEntry] = Field(default_factory=dict)
    # Thread-registered versioned read-only Query Recipes (`name -> QueryRecipe`)
    recipes: dict[str, QueryRecipe] = Field(default_factory=dict)

    def register_recipe(self, name: str, recipe: QueryRecipe) -> ThreadSurfaceState:
        """Return a cloned state with `recipe` registered under its normalized name."""
        norm = normalize_recipe_name(name)
        nxt = self.model_copy(deep=True)
        nxt.recipes[norm] = recipe.model_copy(deep=True)
        return nxt

    # ── Lookups ──────────────────────────────────────────────────────────────

    def resolve_instance_id(self, ref: str) -> str | None:
        """Resolve either an immutable `instance_id` or an active logical `surface_id`."""
        cleaned = ref.strip()
        if not cleaned:
            return None
        if cleaned in self.surfaces:
            return cleaned
        return self.active_by_name.get(cleaned)

    def get_active(self, ref: str) -> SurfaceRecord | None:
        iid = self.resolve_instance_id(ref)
        if iid is None:
            return None
        rec = self.surfaces.get(iid)
        if rec is None or rec.placement == "removed":
            return None
        return rec

    def active_canvas_records(self) -> list[SurfaceRecord]:
        out: list[SurfaceRecord] = []
        for iid in self.layout.order:
            rec = self.surfaces.get(iid)
            if rec is not None and rec.placement == "canvas":
                out.append(rec)
        return out

    def active_inline_records(self) -> list[SurfaceRecord]:
        recs = [r for r in self.surfaces.values() if r.placement == "inline"]
        recs.sort(key=lambda r: (r.anchor.turn_index if r.anchor else 0, r.created_at, r.anchor.ordinal if r.anchor else 0))
        return recs

    def _archive_payload(self, instance_id: str, content_rev: int, payload: SurfacePayload) -> None:
        bucket = self.revision_archive.setdefault(instance_id, {})
        bucket[str(content_rev)] = payload.model_copy(deep=True)
        self._prune_archive()

    def _prune_archive(self) -> None:
        """Keep only revisions referenced by `turn_checkpoints` plus each active surface's current rev,
        and purge unanchored removed records that are no longer referenced by checkpoints or undos."""
        needed: dict[str, set[str]] = {}
        for cp in self.turn_checkpoints:
            for iid, (_pl, _sz, rev) in cp.surface_states.items():
                needed.setdefault(iid, set()).add(str(rev))
        for iid, rec in self.surfaces.items():
            if rec.placement != "removed":
                needed.setdefault(iid, set()).add(str(rec.content_rev))
        for iid in list(self.revision_archive):
            keep = needed.get(iid)
            if not keep:
                self.revision_archive.pop(iid, None)
                continue
            bucket = self.revision_archive[iid]
            for rev_key in list(bucket):
                if rev_key not in keep:
                    bucket.pop(rev_key, None)
            if not bucket:
                self.revision_archive.pop(iid, None)

        undo_ids = {u.instance_id for u in self.undo_entries.values()}
        for iid in list(self.surfaces):
            rec = self.surfaces[iid]
            if (
                rec.placement == "removed"
                and rec.anchor is None
                and iid not in needed
                and iid not in undo_ids
            ):
                self.surfaces.pop(iid, None)

    def _record_op_id(self, op_id: str, instance_id: str) -> None:
        self.op_ids[op_id] = instance_id
        if len(self.op_ids) > MAX_OP_IDS:
            oldest = next(iter(self.op_ids))
            self.op_ids.pop(oldest, None)

    def _prune_expired_undos(self, now_epoch: float | None = None) -> None:
        now = time.time() if now_epoch is None else now_epoch
        expired = [tok for tok, entry in self.undo_entries.items() if entry.expires_at_epoch <= now]
        for tok in expired:
            self.undo_entries.pop(tok, None)

    def _ensure_page(
        self,
        page_id: str | None,
        *,
        page_title: str | None = None,
    ) -> CanvasPage:
        """Return existing target page (or auto-create it within `MAX_CANVAS_PAGES`)."""
        if not page_id or not page_id.strip():
            page = self.layout.default_page()
            if page_title and page_title.strip() and page.title == DEFAULT_PAGE_TITLE and page.id == DEFAULT_PAGE_ID:
                page.title = page_title.strip()[:64]
            return page
        norm = normalize_page_id(page_id)
        existing = self.layout.get_page(norm)
        if existing is not None:
            if page_title and page_title.strip():
                existing.title = page_title.strip()[:64]
            return existing
        if len(self.layout.pages) >= MAX_CANVAS_PAGES:
            raise CanvasError(
                "page_limit_reached",
                f"Canvas already has {MAX_CANVAS_PAGES} pages.",
                hint="Reuse an existing page or remove an unused page first.",
            )
        title = (page_title or "").strip()[:64] or default_page_title(norm)
        created = CanvasPage(id=norm, title=title, order=[])
        self.layout.pages.append(created)
        return created

    def _pick_unique_page_id(self, base_slug: str) -> str:
        existing_ids = {p.id for p in self.layout.pages}
        base = slugify_page_title(base_slug)
        if base not in existing_ids:
            return base
        idx = 2
        while True:
            suffix = f"-{idx}"
            cand = f"{base[: 48 - len(suffix)]}{suffix}"
            if cand not in existing_ids:
                return cand
            idx += 1

    # ── Projections ──────────────────────────────────────────────────────────

    def to_client_projection(self) -> dict[str, Any]:
        """Serialize compact client-facing surface projection (for snapshots & resync)."""
        visible = [
            surface_to_wire(rec)
            for rec in self.surfaces.values()
            if rec.placement != "removed" or rec.anchor is not None
        ]
        return {
            "schemaVersion": self.schema_version,
            "threadId": self.thread_id,
            "canvasRev": self.canvas_rev,
            "layout": layout_to_wire(self.layout),
            "surfaces": visible,
        }

    # ── Pure transitions, bound from module functions ────────────────────────
    # Each returns `(cloned_state, CanvasCommit)` (or a cloned state) and never mutates `self`.

    # `ara.core.canvas.surfaces`
    render_surface = render_surface
    update_surface = update_surface
    patch_surface_data = patch_surface_data

    # `ara.core.canvas.templates_apply`
    apply_template = apply_template

    # `ara.core.canvas.layout`
    promote_surface = promote_surface
    arrange_canvas = arrange_canvas
    create_page = create_page
    rename_page = rename_page
    reorder_pages = reorder_pages
    remove_page = remove_page
    move_tile_to_page = move_tile_to_page
    reset_layout = reset_layout

    # `ara.core.canvas.lifecycle`
    remove_surface = remove_surface
    restore_surface = restore_surface
    record_interaction = record_interaction
    reconcile_reload = reconcile_reload
    mark_foreign_extensions_stale = mark_foreign_extensions_stale
    record_turn_checkpoint = record_turn_checkpoint
    clear_turn_checkpoints = clear_turn_checkpoints
    fork_for_thread = fork_for_thread
    format_agent_manifest = format_agent_manifest
