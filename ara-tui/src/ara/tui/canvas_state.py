"""Canvas surface layout, page selection, hydration, and commit reducer helpers."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal

from ara.core import build_create_surface
from ara.core.protocol import BASIC_CATALOG_ID
from ara.tui.models import (
    A2UISurfaceItem,
    AppendItemAction,
    CanvasUpdatedAction,
    NoticeItem,
    RemoveItemAction,
    ToolCallItem,
    TranscriptItem,
    UIAction,
    UserPromptItem,
)


def try_surface_record_to_item(rec: dict[str, Any]) -> A2UISurfaceItem | None:
    """Convert a wire surface record dict into an `A2UISurfaceItem`, returning `None` if malformed."""
    try:
        return _surface_record_to_item(rec)
    except (TypeError, ValueError, KeyError):
        return None


def _surface_record_to_item(rec: dict[str, Any]) -> A2UISurfaceItem:
    raw_payload = rec.get("payload")
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
    components = [c for c in (payload.get("components") or []) if isinstance(c, dict)]
    raw_data_model = payload.get("dataModel")
    raw_data = payload.get("data")
    data_model = (
        raw_data_model
        if isinstance(raw_data_model, dict)
        else (raw_data if isinstance(raw_data, dict) else {})
    )
    catalog_id = str(payload.get("catalogId") or BASIC_CATALOG_ID)
    send_data_model = bool(payload.get("sendDataModel"))
    title = payload.get("title")
    raw_placement = str(rec.get("placement") or "inline")
    placement: Literal["inline", "canvas", "removed"] = (
        raw_placement if raw_placement in ("inline", "canvas", "removed") else "inline"
    )
    raw_size = str(rec.get("size") or "normal")
    size: Literal["compact", "normal", "wide"] = (
        raw_size if raw_size in ("compact", "normal", "wide") else "normal"
    )
    instance_id = str(rec.get("instanceId") or "") or None
    surface_id = str(rec.get("surfaceId") or "") or None
    effective_sid = surface_id or instance_id or "surface"
    operations: list[dict[str, Any]] = []
    if components:
        operations.append(
            build_create_surface(
                effective_sid,
                catalog_id=catalog_id,
                components=deepcopy(components),
                data_model=deepcopy(data_model) if data_model else None,
                send_data_model=send_data_model,
                validate=False,
            )
        )
    rev_raw = rec.get("contentRev")
    revision = int(rev_raw) if isinstance(rev_raw, int) and rev_raw > 0 else 1
    raw_last = rec.get("lastInteraction")
    return A2UISurfaceItem(
        id=instance_id or effective_sid,
        catalog_id=catalog_id,
        operations=operations,
        revision=revision,
        surface_id=effective_sid,
        instance_id=instance_id,
        placement=placement,
        size=size,
        stale=bool(rec.get("stale")),
        title=str(title) if title is not None else None,
        last_interaction=raw_last if isinstance(raw_last, dict) else None,
    )


class CanvasStateMixin:
    """Canvas surface and page-layout state mixed into `TranscriptState`."""

    items: list[TranscriptItem]
    _by_id: dict[str, TranscriptItem]
    active_thread_id: str | None
    canvas_needs_resync: bool
    canvas_rev: int
    canvas_layout_rev: int
    canvas_order: list[str]
    canvas_pages: list[dict[str, Any]]
    active_canvas_page_id: str
    canvas_user_arranged: bool
    surfaces_by_id: dict[str, dict[str, Any]]

    def _init_canvas_state(self) -> None:
        self.active_thread_id = None
        self.canvas_needs_resync = False
        self.canvas_rev = 0
        self.canvas_layout_rev = 0
        self.canvas_order = []
        self.canvas_pages = [{"id": "main", "title": "Main", "order": []}]
        self.active_canvas_page_id = "main"
        self.canvas_user_arranged = False
        self.surfaces_by_id = {}

    def _upsert_item(self, item: TranscriptItem, *, replace: bool) -> list[UIAction]:  # pragma: no cover
        raise NotImplementedError

    def canvas_tile_count(self) -> int:
        return sum(self.surfaces_by_id.get(iid, {}).get("placement") == "canvas" for iid in self.canvas_order)

    def canvas_tiles(self) -> list[A2UISurfaceItem]:
        """Return ordered live Canvas tiles across all pages as A2UI items."""
        tiles = []
        for iid in self.canvas_order:
            rec = self.surfaces_by_id.get(iid)
            if rec and rec.get("placement") == "canvas":
                item = try_surface_record_to_item(rec)
                if item is not None:
                    tiles.append(item)
        return tiles

    def resolved_active_page_id(self) -> str:
        ids = [p["id"] for p in self.canvas_pages if isinstance(p.get("id"), str)]
        if self.active_canvas_page_id in ids:
            return self.active_canvas_page_id
        return ids[0] if ids else "main"

    def select_canvas_page(self, page_id: str) -> bool:
        target = page_id.strip().lower()
        for p in self.canvas_pages:
            if p.get("id") == target:
                self.active_canvas_page_id = target
                return True
        return False

    def canvas_page_for(self, instance_id: str) -> str | None:
        record = self.surfaces_by_id.get(instance_id)
        if record is None or record.get("placement") != "canvas":
            return None
        stored_page = record.get("pageId")
        if isinstance(stored_page, str) and any(page["id"] == stored_page for page in self.canvas_pages):
            return stored_page
        return next((page["id"] for page in self.canvas_pages if instance_id in page["order"]), None)

    def active_page_canvas_tiles(self) -> list[A2UISurfaceItem]:
        """Return ordered live Canvas tiles for the currently selected page."""
        pid = self.resolved_active_page_id()
        page = next((p for p in self.canvas_pages if p.get("id") == pid), None)
        if page is None:
            return self.canvas_tiles()
        tiles = []
        for iid in page.get("order") or []:
            rec = self.surfaces_by_id.get(iid)
            if rec and rec.get("placement") == "canvas":
                item = try_surface_record_to_item(rec)
                if item is not None:
                    tiles.append(item)
        return tiles

    def _sync_pages_from_layout(self, layout: dict[str, Any]) -> None:
        raw_pages = layout.get("pages")
        if isinstance(raw_pages, list) and raw_pages:
            pages = [
                {
                    "id": str(p.get("id") or "main"),
                    "title": str(p.get("title") or p.get("id") or "Main"),
                    "order": [str(x) for x in (p.get("order") or []) if isinstance(x, str)],
                }
                for p in raw_pages
                if isinstance(p, dict) and p.get("id")
            ]
            self.canvas_pages = pages or [{"id": "main", "title": "Main", "order": list(self.canvas_order)}]
        else:
            self.canvas_pages = [{"id": "main", "title": "Main", "order": list(self.canvas_order)}]
        self.active_canvas_page_id = self.resolved_active_page_id()

    def _insert_anchored_surface(self, item: A2UISurfaceItem, rec: dict[str, Any]) -> UIAction:
        anchor = rec.get("anchor")
        index = len(self.items)
        if isinstance(anchor, dict):
            tool_id = anchor.get("toolCallId")
            turn = anchor.get("turnIndex")
            if tool_id:
                for i, existing in enumerate(self.items):
                    if existing.id == tool_id and isinstance(existing, ToolCallItem):
                        index = i + 1
                        while index < len(self.items) and isinstance(self.items[index], A2UISurfaceItem):
                            index += 1
                        break
            elif isinstance(turn, int) and turn >= 0:
                boundaries = [
                    i
                    for i, existing in enumerate(self.items)
                    if isinstance(existing, UserPromptItem)
                    or (isinstance(existing, NoticeItem) and existing.starts_turn)
                ]
                if turn < len(boundaries):
                    index = boundaries[turn]
        before = self.items[index].id if index < len(self.items) else None
        self.items.insert(index, item)
        self._by_id[item.id] = item
        return AppendItemAction(item=item, before_item_id=before)

    def cached_surface_projection(self) -> dict[str, Any]:
        return {
            "canvasRev": self.canvas_rev,
            "layout": {
                "order": self.canvas_order,
                "pages": deepcopy(self.canvas_pages),
                "layoutRev": self.canvas_layout_rev,
                "userArranged": self.canvas_user_arranged,
            },
            "surfaces": list(self.surfaces_by_id.values()),
        }

    def hydrate_surfaces(self, proj: dict[str, Any] | None, *, authoritative: bool = True) -> list[UIAction]:
        """Hydrate Canvas and inline surfaces from a server snapshot projection."""
        if proj is not None:
            rev = proj.get("canvasRev", 0)
            tid = proj.get("threadId")
            if tid is not None and self.active_thread_id is not None and tid != self.active_thread_id:
                return []
            if not isinstance(rev, int) or rev < self.canvas_rev:
                return []
        else:
            rev = 0
        self.canvas_rev = rev
        if authoritative:
            self.canvas_needs_resync = False
        layout = (proj or {}).get("layout")
        if not isinstance(layout, dict):
            layout = {}
        self.canvas_order = [x for x in (layout.get("order") or []) if isinstance(x, str)]
        self.canvas_layout_rev = int(layout.get("layoutRev") or 0)
        self.canvas_user_arranged = bool(layout.get("userArranged"))
        self._sync_pages_from_layout(layout)

        raw_surfaces = (proj or {}).get("surfaces")
        self.surfaces_by_id = (
            {
                rec["instanceId"]: deepcopy(rec)
                for rec in raw_surfaces
                if isinstance(rec, dict) and isinstance(rec.get("instanceId"), str)
            }
            if isinstance(raw_surfaces, list)
            else {}
        )

        inline_items = {}
        for iid, rec in self.surfaces_by_id.items():
            if rec.get("placement") == "inline" or rec.get("anchor"):
                item = try_surface_record_to_item(rec)
                if item is not None:
                    item.promoted = item.placement != "inline"
                    inline_items[iid] = item
        actions: list[UIAction] = []
        for existing in list(self.items):
            if (
                isinstance(existing, A2UISurfaceItem)
                and existing.instance_id is not None
                and existing.id not in inline_items
            ):
                self.items.remove(existing)
                self._by_id.pop(existing.id, None)
                actions.append(RemoveItemAction(item_id=existing.id))
        for iid, item in inline_items.items():
            if iid in self._by_id:
                actions.extend(self._upsert_item(item, replace=True))
            else:
                actions.append(self._insert_anchored_surface(item, self.surfaces_by_id[iid]))

        actions.append(CanvasUpdatedAction(tile_count=self.canvas_tile_count(), reveal_hint="none"))
        return actions

    def _apply_canvas_commit(self, value: dict[str, Any]) -> list[UIAction]:
        commit_tid = value.get("threadId")
        if commit_tid is not None and commit_tid != self.active_thread_id:
            return []
        rev = value.get("canvasRev")
        if not isinstance(rev, int) or rev <= self.canvas_rev:
            return []
        self.canvas_needs_resync |= rev > self.canvas_rev + 1
        self.canvas_rev = rev

        layout = value.get("layout")
        if isinstance(layout, dict):
            self.canvas_order = [str(x) for x in (layout.get("order") or []) if isinstance(x, str)]
            self.canvas_layout_rev = int(layout.get("layoutRev") or 0)
            self.canvas_user_arranged = bool(layout.get("userArranged"))
            self._sync_pages_from_layout(layout)

        reveal_page_id = value.get("revealPageId")
        page_id = reveal_page_id if isinstance(reveal_page_id, str) and reveal_page_id else None

        changed: list[dict[str, Any]] = []
        if isinstance(value.get("surface"), dict):
            changed.append(value["surface"])
        if isinstance(value.get("surfaces"), list):
            for rec in value["surfaces"]:
                if isinstance(rec, dict):
                    changed.append(rec)

        actions: list[UIAction] = []
        instance_id = None
        op = str(value.get("op") or "")
        for rec in changed:
            iid = str(rec.get("instanceId") or "")
            if not iid:
                continue
            self.surfaces_by_id[iid] = deepcopy(rec)
            placement = str(rec.get("placement") or "")
            if placement == "canvas" and instance_id is None:
                tile_page = self.canvas_page_for(iid)
                if tile_page is not None and (page_id is None or page_id == tile_page):
                    page_id, instance_id = tile_page, iid
            if placement == "inline":
                item = try_surface_record_to_item(rec)
                if item is not None:
                    actions.extend(self._upsert_item(item, replace=True))
            elif op == "promote" or (rec.get("anchor") and placement in ("canvas", "removed")):
                item = try_surface_record_to_item(rec)
                if item is not None:
                    item.promoted = True
                    if item.id in self._by_id:
                        actions.extend(self._upsert_item(item, replace=True))
            elif placement == "removed" and iid in self._by_id:
                self.items.remove(self._by_id.pop(iid))
                actions.append(RemoveItemAction(item_id=iid))

        reveal_hint = str(value.get("revealHint") or "none")
        actions.append(
            CanvasUpdatedAction(
                tile_count=self.canvas_tile_count(),
                reveal_hint=reveal_hint,
                needs_resync=self.canvas_needs_resync,
                actor=str(value.get("actor") or ""),
                page_id=page_id,
                instance_id=instance_id,
            )
        )
        return actions
